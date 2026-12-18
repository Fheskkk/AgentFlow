"""Step 3: Chunk → JSON

解析 chunk 文档中的 JSON 对象，合并为 JSON 数组（AgentFlow 知识库块数组格式）：

    [{"content": "正文", "meta": {...}, "title": "可选标题"}, ...]

兼容单对象 / 数组 / ```json 围栏 / 未转义引号与 LaTeX 反斜杠等常见模型输出问题。
"""
import json
import re
from pathlib import Path

from . import config
from . import fs as utils

_PLACEHOLDER_CONTENTS = {
    "无有效内容", "无效内容", "无内容", "没有内容", "无", "该章节为参考文献",
}


def _is_placeholder(obj: dict) -> bool:
    content = str(obj.get("content") or "").strip()
    if not content:
        return True
    if content in _PLACEHOLDER_CONTENTS:
        return True
    return any(h in content for h in ("无有效内容可提取", "该章节为参考文献", "未包含可提取"))


def to_product_chunk(obj: dict) -> dict:
    """把 LLM 输出的块对象归一为 AgentFlow 产物格式。

    支持 {"content", "meta": {...}}，也兼容把元数据平铺在同级的写法；
    title 可放在顶层或 meta 中，存在时提升为顶层 title 字段。
    """
    meta = obj.get("meta")
    meta = dict(meta) if isinstance(meta, dict) else {}
    for key, value in obj.items():
        if key in ("content", "meta", "title"):
            continue
        meta.setdefault(key, value)
    out = {"content": str(obj["content"]).strip(), "meta": meta}
    title = obj.get("title") or meta.get("title") or meta.get("标题")
    if isinstance(title, str) and title.strip():
        out["title"] = title.strip()
    return out


def _repair_content_quotes(part: str) -> str:
    """修复 content 字符串值内未转义的 ASCII 双引号与裸换行。"""
    pattern = re.compile(r'("content"\s*:\s*")', re.S)
    out: list[str] = []
    pos = 0
    while True:
        m = pattern.search(part, pos)
        if not m:
            out.append(part[pos:])
            break
        out.append(part[pos:m.end()])
        i = m.end()
        buf: list[str] = []
        while i < len(part):
            ch = part[i]
            if ch == "\\" and i + 1 < len(part):
                buf.append(part[i:i + 2])
                i += 2
                continue
            if ch == '"':
                j = i + 1
                while j < len(part) and part[j] in " \t\r\n":
                    j += 1
                if j >= len(part) or part[j] in ",}":
                    break
                buf.append('\\"')
                i += 1
                continue
            if ch == "\n":
                buf.append("\\n")
                i += 1
                continue
            if ch == "\r":
                i += 1
                continue
            buf.append(ch)
            i += 1
        out.append("".join(buf))
        if i < len(part):
            out.append('"')
            i += 1
        pos = i
    return "".join(out)


# LaTeX 里 \% \times \frac 等反斜杠在 JSON 中是非法转义；补成 \\ 保留原文
_INVALID_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')


def _repair_json_escapes(part: str) -> str:
    return _INVALID_ESCAPE_RE.sub(r"\\\\", part)


def _strip_fence(part: str) -> str:
    text = re.sub(r"^\s*```(?:json)?\s*", "", part, flags=re.I)
    return re.sub(r"\s*```\s*$", "", text)


def _as_chunks(obj) -> list[dict]:
    items = obj if isinstance(obj, list) else [obj]
    return [o for o in items
            if isinstance(o, dict) and isinstance(o.get("content"), str)
            and o["content"].strip() and not _is_placeholder(o)]


def _parse_part(part: str) -> list[dict]:
    """解析单个分隔段：支持单对象、JSON 数组、```json 围栏、LaTeX 非法转义。"""
    text = _strip_fence(part.strip())
    if not text:
        return []

    candidates = [text, _repair_json_escapes(text)]
    candidates.append(_repair_content_quotes(candidates[-1]))
    for candidate in candidates:
        try:
            return _as_chunks(json.loads(candidate))
        except json.JSONDecodeError:
            continue

    # 兜底：LLM 可能在 JSON 前后加了说明文字，提取最外层对象/数组
    match = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
    if match:
        for candidate in (match.group(), _repair_json_escapes(match.group())):
            try:
                return _as_chunks(json.loads(candidate))
            except json.JSONDecodeError:
                continue
    return []


def _parse_chunk_file(content: str) -> list[dict]:
    """解析 chunk 文档（块之间用 ---CHUNK_SEP--- 分隔），返回块对象列表。"""
    pattern = r"-{3}\s*\n?\s*CHUNK_SEP-{3}|CHUNK_SEP-{3}"
    content = re.sub(pattern, config.CHUNK_SEP, content)
    chunks = []
    for part in content.split(config.CHUNK_SEP):
        if part.strip():
            chunks.extend(_parse_part(part))
    return chunks


def chunk_to_json(chunk_path: Path, input_base: Path = None) -> Path:
    """将单个 chunk 文件转为 JSON 数组。"""
    input_base = input_base or config.CHUNK_DIR
    output_path = utils.relative_output_path(chunk_path, input_base,
                                             config.JSON_DIR, ".json")
    if output_path.exists():
        output_path.unlink()

    content = utils.read_file(chunk_path)
    chunks = [to_product_chunk(c) for c in _parse_chunk_file(content)]
    utils.write_file(output_path, json.dumps(chunks, ensure_ascii=False, indent=2))
    print(f"  完成: {output_path.name} ({len(chunks)} chunks)")
    return output_path


def run(input_dir: Path = None):
    """批量转换所有 chunk 文件。"""
    input_dir = input_dir or config.CHUNK_DIR
    chunk_files = sorted(input_dir.rglob("*.txt"))
    print("\n=== Step 3: Chunk → JSON ===")
    print(f"找到 {len(chunk_files)} 个 chunk 文件")

    success, failed = 0, 0
    for i, chunk_file in enumerate(chunk_files, 1):
        print(f"[{i}/{len(chunk_files)}] {chunk_file.name}")
        try:
            chunk_to_json(chunk_file, input_dir)
            success += 1
        except Exception as e:
            print(f"  失败: {e}")
            failed += 1

    print(f"\n完成: 成功={success}, 失败={failed}")
    return failed == 0


if __name__ == "__main__":
    run()