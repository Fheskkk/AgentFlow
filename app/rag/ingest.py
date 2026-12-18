"""知识库灌库：归档（MinIO + PG 登记）与处理（取件 → 解析 → embedding → pgvector）分离。

数据流（上传 API 与 seeder 共用同一套函数，两条入口行为一致）：
  archive_document: 校验 → sha256 → MinIO 归档 → PG 登记 status='pending'
  process_document: MinIO 取件 → 二次 hash 校验 → 解析（.json 块数组 / .txt 键值档案）
                    → 可选标题行参与 embedding → embed → 写 kb_chunks → status='ready'

标题行：块自带 title 字段时直接使用；否则若配置了 KB_TITLE_TEMPLATE
（例如 "【{category}】{topic}"），按块 meta 渲染后拼在 content 前参与 embedding。

幂等：kb + filename + content_hash。完全重复（同 hash）直接跳过；
同名不同内容 = 更新（删旧文档行——chunks 级联删——MinIO 换件）后重灌。

失败纪律：process_document 任何路径异常都落 status='failed' + error（截 500 字），
绝不只打日志；恢复手段是 POST /api/kb/documents/{id}/reprocess 重跑。
"""
import hashlib
import json
import logging
import uuid

from app.config import settings
from app.db.pool import get_pool
from app.llm.gateway import get_gateway
from app.rag.formats import parse_json_doc, parse_kv_doc
from app.storage.minio import MinioError, get_minio

logger = logging.getLogger(__name__)

ALLOWED_EXTS = (".json", ".txt")


class _EmptyDict(dict):
    def __missing__(self, key):
        return ""


def render_title(meta: dict, template: str | None = None) -> str:
    """按模板渲染标题行；未配置模板或渲染失败返回空串。"""
    tpl = (settings.kb_title_template if template is None else template) or ""
    tpl = tpl.strip()
    if not tpl:
        return ""
    values = _EmptyDict({str(k): ("" if v is None else str(v)) for k, v in meta.items()})
    try:
        return tpl.format_map(values).strip()
    except (ValueError, KeyError, IndexError):
        return ""


def _parse_document(data: bytes, filename: str) -> list[dict]:
    """按扩展名分流（白名单在 archive_document 校验过）：.json 块数组 / .txt 键值档案。"""
    if filename.lower().endswith(".json"):
        return parse_json_doc(data, filename)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{filename}: 不是 UTF-8 编码") from e
    title, meta = parse_kv_doc(text)
    if not meta:
        raise ValueError(f"{filename}: 不是有效的键值档案（需要 形如 键：值 的行）")
    chunk = {"content": text.strip(), "meta": meta}
    if title:
        chunk["title"] = title
    return [chunk]


async def archive_document(kb: str, filename: str, data: bytes,
                           source: str = "upload") -> dict:
    """归档源文件并登记。返回 {document_id, skipped, replaced, status}。

    - 校验失败（类型/空文件/解析不通过）抛 ValueError —— 调用方转 400
    - MinIO 不可用具 MinioError —— 调用方转 503
    - 完全重复（同 kb + 内容 sha256，不看文件名）返回 skipped=True，不动现有记录
    - 同名不同内容：删旧（PG 行级联删 chunks + MinIO 删旧件）后登记新件，replaced=True
    """
    if not filename.lower().endswith(ALLOWED_EXTS):
        raise ValueError(
            f"不支持的文件类型: {filename}（允许: {', '.join(ALLOWED_EXTS)}；"
            "其他格式请先转换为块数组 .json 或键值 .txt）")
    if not data.strip():
        raise ValueError("空文件")
    _parse_document(data, filename)  # 先解析校验，坏文件不进 MinIO

    content_hash = hashlib.sha256(data).hexdigest()
    doc_id = uuid.uuid4()
    minio_key = f"kb/{kb}/{doc_id}/{filename}"
    pool = await get_pool()

    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id, status, filename FROM kb_documents "
            "WHERE kb=$1 AND content_hash=$2",
            kb, content_hash)
        if existing:
            return {"document_id": str(existing["id"]), "skipped": True,
                    "replaced": False, "status": existing["status"],
                    "existing_filename": existing["filename"]}
        # 同名不同内容 → 更新：先取旧件 key，删旧行（kb_chunks 外键级联删）
        old = await conn.fetchrow(
            "DELETE FROM kb_documents WHERE kb=$1 AND filename=$2 RETURNING minio_key",
            kb, filename)

    # 新件先进 MinIO（此时旧行已删、旧件还在），失败则旧数据已删但新件未存——
    # 由调用方重传，不伪造成功
    await get_minio().put(minio_key, data)

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO kb_documents (id, kb, filename, content_hash, status, "
            "meta, minio_key) VALUES ($1,$2,$3,$4,'pending',$5::jsonb,$6)",
            doc_id, kb, filename, content_hash,
            json.dumps({"source": source}, ensure_ascii=False), minio_key)

    if old and old["minio_key"]:
        try:
            await get_minio().remove(old["minio_key"])
        except MinioError:
            logger.warning("旧 MinIO 对象删除失败（残留无害）: %s", old["minio_key"])

    return {"document_id": str(doc_id), "skipped": False,
            "replaced": old is not None, "status": "pending"}


async def process_document(doc_id) -> dict:
    """处理已归档文档：取件 → 校验 → 解析 → embedding → 写 kb_chunks。

    返回 {"document_id", "chunks", "duplicates_skipped", "skipped"}。
    任何失败落 status='failed' + error 后抛。
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT filename, kb, content_hash, minio_key, status "
            "FROM kb_documents WHERE id=$1", doc_id)
    if row is None:
        raise ValueError(f"文档不存在: {doc_id}")

    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE kb_documents SET status='ingesting', error=NULL WHERE id=$1", doc_id)

    try:
        if not row["minio_key"]:
            raise ValueError("缺少 MinIO 归档（minio_key 为空）")
        data = await get_minio().get(row["minio_key"])
        if hashlib.sha256(data).hexdigest() != row["content_hash"]:
            raise ValueError("原件校验不一致（MinIO 文件与登记 hash 不符，归档已损坏）")

        chunks = _parse_document(data, row["filename"])
        items = []  # (chunk_index, 参与 embedding 的文本, 块级 meta, 块内容 md5)
        for i, c in enumerate(chunks):
            meta = dict(c.get("meta") or {})
            meta.setdefault("source", row["filename"])  # 溯源：块缺省带来源文档
            title = c.get("title") or render_title(meta)
            text = f"{title}\n{c['content']}" if title else c["content"]
            digest = hashlib.md5(text.encode("utf-8")).hexdigest()
            items.append((i, text, meta, digest))

        gateway = get_gateway()
        batch_size = max(1, int(settings.embedding_batch_size))
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM kb_chunks WHERE document_id=$1", doc_id)
            # 块级去重：同 kb 已有完全相同的内容（含标题行）就跳过，省 embedding 与召回名额
            existing = {r["content_hash"] for r in await conn.fetch(
                "SELECT c.content_hash FROM kb_chunks c "
                "JOIN kb_documents d ON d.id=c.document_id "
                "WHERE d.kb=$1 AND c.content_hash IS NOT NULL", row["kb"])}
            kept = []
            for item in items:
                if item[3] in existing:
                    continue
                existing.add(item[3])
                kept.append(item)
            duplicates_skipped = len(items) - len(kept)
            if duplicates_skipped:
                logger.info("跳过重复块 %d/%d: %s/%s",
                            duplicates_skipped, len(items), row["kb"], row["filename"])
            for i in range(0, len(kept), batch_size):
                batch = kept[i:i + batch_size]
                vectors = await gateway.embed([t for _, t, _, _ in batch])
                rows = [(doc_id, idx, text,
                         "[" + ",".join(map(str, v)) + "]",
                         json.dumps(meta, ensure_ascii=False), digest)
                        for (idx, text, meta, digest), v in zip(batch, vectors)]
                await conn.executemany(
                    "INSERT INTO kb_chunks (document_id, chunk_index, content, "
                    "embedding, meta, content_hash) "
                    "VALUES ($1,$2,$3,$4::vector,$5::jsonb,$6)", rows)
            await conn.execute(
                "UPDATE kb_documents SET status='ready', error=NULL, "
                "chunk_count=$2 WHERE id=$1", doc_id, len(kept))
        return {"document_id": str(doc_id), "chunks": len(kept),
                "duplicates_skipped": duplicates_skipped, "skipped": False}

    except Exception as exc:
        # 不静默：失败原因落库，轮询可见
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE kb_documents SET status='failed', error=$2 WHERE id=$1",
                doc_id, str(exc)[:500])
        raise