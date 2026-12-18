"""通用文件 API：工作流的输入/输出文件、音频等原件存储。"""
import uuid

from fastapi import APIRouter, Request, UploadFile

router = APIRouter(prefix="/api/files")


@router.post("")
async def upload_file(file: UploadFile, request: Request):
    data = await file.read()
    key = f"files/{uuid.uuid4().hex}/{file.filename}"
    await request.app.state.minio.put(
        key, data, content_type=file.content_type or "application/octet-stream")
    return {"key": key, "size": len(data),
            "download_url": await request.app.state.minio.presigned_url(key)}


@router.get("/{key_path:path}/url")
async def get_download_url(key_path: str, request: Request):
    return {"download_url": await request.app.state.minio.presigned_url(key_path)}
