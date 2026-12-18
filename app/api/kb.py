"""知识库管理 API：上传（后台处理）/ 列表 / 重试 / 删除。

上传（multipart/form-data）：file + kb 必填。按扩展名明确分流，不做内容嗅探：
- .json: 预切分的块数组（每块 {content, meta, title?}，meta/title 可缺省）
- .txt:  键值档案（每行 键：值）→ 整文件一块，键值对进 meta
源文件一律归档到对象存储（桶默认 agentflow，路径 kb/{kb}/{doc_id}/{filename}），处理时取件。

语义：完全重复（同 kb + 内容 hash）→ 200 {skipped:true}；
同名不同内容 → 更新旧文档后重灌，202 {replaced:true}。
处理异步执行，结果用 GET /api/kb/documents?kb=... 轮询：
status: pending → ingesting → ready / failed（failed 时 error 有全文）。
"""
import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.rag.ingest import archive_document, process_document
from app.storage.minio import MinioError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/kb")


@router.get("/documents")
async def list_documents(request: Request, kb: str | None = None):
    rows = await request.app.state.pool.fetch(
        "SELECT id, kb, filename, status, chunk_count, error, created_at "
        "FROM kb_documents"
        + (" WHERE kb = $1" if kb else "") + " ORDER BY created_at DESC",
        *([kb] if kb else []))
    return [dict(r) for r in rows]


async def _run_process(doc_id: str, kb: str, filename: str) -> None:
    """后台处理任务。失败原因已由 process_document 落 kb_documents.error，这里只记服务日志。"""
    try:
        result = await process_document(doc_id)
        dups = result.get("duplicates_skipped", 0)
        logger.info("知识库处理完成: %s/%s（%d 块%s）", kb, filename, result["chunks"],
                    f"，跳过重复块 {dups}" if dups else "")
    except Exception:
        logger.exception("知识库处理失败: %s/%s（错误已落 kb_documents.error）", kb, filename)


@router.post("/documents")
async def upload_document(file: UploadFile, background: BackgroundTasks,
                          request: Request, kb: str):
    """上传知识库文档：同步校验+归档。完全重复 200 skipped，受理 202，错误 400/503。"""
    if not kb:
        raise HTTPException(400, "kb 参数必填")
    data = await file.read()
    if not data:
        raise HTTPException(400, "空文件")

    try:
        result = await archive_document(kb, file.filename, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except MinioError as e:
        raise HTTPException(503, str(e))

    if result["skipped"]:
        return {"filename": file.filename, "kb": kb, "document_id": result["document_id"],
                "status": result["status"], "skipped": True}  # 200：幂等安全
    background.add_task(_run_process, result["document_id"], kb, file.filename)
    return JSONResponse(  # 202：已受理，处理异步进行
        {"filename": file.filename, "kb": kb, "document_id": result["document_id"],
         "status": "pending", "replaced": result["replaced"]}, status_code=202)


@router.post("/documents/{doc_id}/reprocess", status_code=202)
async def reprocess_document(doc_id: str, background: BackgroundTasks,
                             request: Request):
    """重新处理：failed 修复 / ready 重建（如修改标题模板后重建）。从对象存储取件重跑。"""
    try:
        doc_uuid = uuid.UUID(doc_id)
    except ValueError:
        raise HTTPException(400, "非法的文档 id")
    row = await request.app.state.pool.fetchrow(
        "SELECT kb, filename, status FROM kb_documents WHERE id=$1", doc_uuid)
    if row is None:
        raise HTTPException(404, "文档不存在")
    if row["status"] == "ingesting":
        raise HTTPException(409, "任务正在处理中，不能并发重跑")
    background.add_task(_run_process, doc_id, row["kb"], row["filename"])
    return {"document_id": doc_id, "kb": row["kb"], "status": "ingesting"}


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str, request: Request):
    try:
        doc_uuid = uuid.UUID(doc_id)
    except ValueError:
        raise HTTPException(400, "非法的文档 id")
    row = await request.app.state.pool.fetchrow(
        "DELETE FROM kb_documents WHERE id = $1 RETURNING minio_key", doc_uuid)
    if row is None:
        raise HTTPException(404, "文档不存在")
    if row["minio_key"]:
        try:
            await request.app.state.minio.remove(row["minio_key"])
        except Exception:
            logger.warning("MinIO 对象删除失败: %s", row["minio_key"], exc_info=True)
    return {"status": "ok"}
