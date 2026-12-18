"""知识库数据的格式解析（上传 API 与 seeder 共用，一个文档一个文件）。

两种入库格式，按扩展名明确分流，不做内容嗅探（解析失败即拒绝，边界情况无歧义）：
- .json: 预切分的块数组，每块 {"content": 正文, "meta": {...}, "title": 可选标题}；
          meta 可缺省或 {}（无元数据文档）。块级 meta 进 kb_chunks.meta，供过滤/展示/溯源。
- .txt:  键值档案，每行 "键：值"（或 "键: 值"）；整文件作为一个块，
         键值对进 meta；存在 title / 标题 键时作为块标题。
"""
import json

__all__ = ["parse_json_doc", "parse_kv_doc"]


def parse_json_doc(data: bytes, filename: str = "") -> list[dict]:
    """块数组 JSON → 块 payload 列表（[{"content", "meta", "title"?}]）。

    严格校验，坏文件整篇报错：
    - 顶层必须是块数组且非空
    - 每块必须是对象、content 为非空字符串
    - meta 缺省视为 {}，给出则必须是对象
    - title 可选，给出时必须是非空字符串（或空串，忽略）
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{filename}: 不是 UTF-8 编码的 JSON") from e
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"{filename}: 不是合法的 JSON（{e}）") from e
    if not isinstance(doc, list) or not doc:
        raise ValueError(f"{filename}: 顶层必须是块数组（JSON array）且非空")
    chunks = []
    for i, item in enumerate(doc):
        if not isinstance(item, dict):
            raise ValueError(f"{filename}: 第 {i + 1} 块不是 JSON 对象")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"{filename}: 第 {i + 1} 块缺 content 字段或为空")
        meta = item.get("meta") or {}
        if not isinstance(meta, dict):
            raise ValueError(f"{filename}: 第 {i + 1} 块 meta 必须是对象")
        title = item.get("title")
        if title is not None and not isinstance(title, str):
            raise ValueError(f"{filename}: 第 {i + 1} 块 title 必须是字符串")
        chunk = {"content": content.strip(), "meta": meta}
        if title and title.strip():
            chunk["title"] = title.strip()
        chunks.append(chunk)
    return chunks


def parse_kv_doc(text: str) -> tuple[str, dict]:
    """键值档案 → (标题行, meta)。每行一条 "键：值" 或 "键: 值"。"""
    meta: dict = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        for sep in ("：", ":"):
            if sep in line:
                key, _, val = line.partition(sep)
                key, val = key.strip(), val.strip()
                if key and val:
                    meta[key] = val
                break
    title = str(meta.get("title") or meta.get("标题") or "").strip()
    return title, meta