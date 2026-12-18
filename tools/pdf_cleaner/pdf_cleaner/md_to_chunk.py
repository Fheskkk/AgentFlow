"""Step 2: Markdown → 清洗后的 chunk 文本

按 Markdown 1-3 级标题分节，逐节调用 LLM 清洗为 JSON 块；
系统提示词来自可编辑的 prompt.txt（可按自己的领域与 meta 字段定制）。
"""
import re
from pathlib import Path

from . import activate_env
from . import config
from . import fs as utils
from .llm import call_llm

USER_PROMPT_TEMPLATE = """请清洗以下文本，提取有价值的内容并整理为结构化 JSON 块：

---
{content}
---"""


def load_system_prompt() -> str:
    path = config.PROMPT_FILE
    if not path.exists():
        raise FileNotFoundError(f"提示词文件不存在: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"提示词文件为空: {path}")
    return text


def _postprocess(text: str) -> str:
    """通用后处理：去除残留 HTML 标签、content 开头的章节编号。"""
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r'("content"\s*:\s*")(\d+\.)+\d*\s+', r"\1", text)
    return text


_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
# PDF 转换偶尔丢失 #：`- 1.2 小节标题` / `2.5 小节` 也是小节标题。
# 只认带小数点的编号，避免把列表项当标题。
_PSEUDO_HEADING_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(\d+(?:\.\d+)+)[.、．]?\s+(\S.*?)\s*$")


def _heading_title(line: str) -> str | None:
    m = _HEADING_RE.match(line)
    if m:
        return m.group(2).strip()
    m = _PSEUDO_HEADING_RE.match(line)
    if m:
        return m.group(2).strip()
    return None


def _split_sections(md: str, max_chars: int) -> list[tuple[str, str]]:
    """按 Markdown 1-3 级标题（含丢 # 的数字伪标题）分节。

    超长节按空行段落再切；极短节（<120 字）并入上一节，但不并把内容节并入“全文”前言；
    小的“全文”前言（刊头/摘要，<1000 字）并入第一节。
    max_chars <= 0 表示不限制单节长度（仍按标题分节）。
    """
    lines = md.splitlines()
    raw: list[tuple[str, list[str]]] = []
    title, buf = "全文", []
    for line in lines:
        h = _heading_title(line)
        if h:
            if buf:
                raw.append((title, buf))
            title, buf = h, [line]
        else:
            buf.append(line)
    if buf:
        raw.append((title, buf))

    sections: list[tuple[str, str]] = []
    for title, ls in raw:
        text = "\n".join(ls).strip()
        if not text:
            continue
        if max_chars > 0 and len(text) > max_chars:
            cur: list[str] = []
            for para in re.split(r"\n\s*\n", text):
                if cur and len("\n\n".join(cur + [para])) > max_chars:
                    sections.append((title, "\n\n".join(cur)))
                    cur = [para]
                else:
                    cur.append(para)
            if cur:
                sections.append((title, "\n\n".join(cur)))
        else:
            sections.append((title, text))

    merged: list[tuple[str, str]] = []
    for title, text in sections:
        if (merged and len(text) < 120 and merged[-1][0] != "全文"
                and (max_chars <= 0 or len(merged[-1][1]) + len(text) <= max_chars)):
            merged[-1] = (merged[-1][0], merged[-1][1] + "\n\n" + text)
        else:
            merged.append((title, text))

    if (len(merged) > 1 and merged[0][0] == "全文" and len(merged[0][1]) < 1000
            and (max_chars <= 0 or len(merged[0][1]) + len(merged[1][1]) <= max_chars)):
        merged[1] = ("全文 / " + merged[1][0], merged[0][1] + "\n\n" + merged[1][1])
        merged.pop(0)
    return merged


def md_to_chunk(md_path: Path, input_base: Path = None) -> Path:
    """将单个 Markdown 文件清洗为 chunk 文档。"""
    input_base = input_base or config.MARKDOWN_DIR
    output_path = utils.relative_output_path(md_path, input_base,
                                             config.CHUNK_DIR, ".txt")

    if output_path.exists():
        print(f"  跳过（已存在）: {output_path.name}")
        return output_path

    md_content = utils.read_file(md_path)
    if not md_content.strip():
        print(f"  跳过（空文件）: {md_path.name}")
        return output_path

    max_chars = config.LLM_MAX_INPUT_CHARS
    if max_chars and len(md_content) > max_chars:
        md_content = md_content[:max_chars] + "\n\n[...内容过长已截断...]"

    system_prompt = load_system_prompt()
    sections = _split_sections(md_content, config.LLM_SECTION_MAX_CHARS)
    print(f"  分节: {len(sections)} 节，长度={[len(t) for _, t in sections]}")

    parts: list[str] = []
    for idx, (title, text) in enumerate(sections, 1):
        prompt = USER_PROMPT_TEMPLATE.format(content=text)
        prompt += (f"\n\n（来源文档：{md_path.stem}；当前章节：{title}。"
                   "只处理当前章节，不要跨章节总结；章节标题可作为 meta.title 的参考。）")
        part = call_llm(prompt, system_prompt,
                        model=config.LLM_MODEL,
                        max_tokens=config.LLM_MAX_TOKENS,
                        interval=config.LLM_REQUEST_INTERVAL)
        part = _postprocess(part).strip()
        if part:
            parts.append(part)
        print(f"    第 {idx}/{len(sections)} 节完成: {title[:30]}")

    if not parts:
        raise RuntimeError(f"{md_path.name}: 所有章节均未产出 chunk")

    cleaned = f"\n\n{config.CHUNK_SEP}\n\n".join(parts)
    utils.write_file(output_path, cleaned)
    print(f"  完成: {output_path.name}")
    return output_path


def run(input_dir: Path = None):
    """批量清洗所有 Markdown 文件。"""
    input_dir = input_dir or config.MARKDOWN_DIR
    md_files = sorted(input_dir.rglob("*.md"))
    print("\n=== Step 2: Markdown → Chunk ===")
    print(f"找到 {len(md_files)} 个 Markdown 文件")

    success, failed = 0, 0
    for i, md in enumerate(md_files, 1):
        print(f"[{i}/{len(md_files)}] {md.name}")
        try:
            md_to_chunk(md, input_dir)
            success += 1
        except Exception as e:
            print(f"  失败: {e}")
            failed += 1

    print(f"\n完成: 成功={success}, 失败={failed}")
    return failed == 0


if __name__ == "__main__":
    activate_env()
    run()