"""MinIO 封装。SDK 是同步的 → 全部 asyncio.to_thread 包一层，绝不阻塞事件循环。

网络/服务瞬时错误重试 3 次（退避 0.5s/1s/2s + 抖动），用尽抛 MinioError——
调用方决定升格（上传接口 → 503，处理任务 → status=failed），不静默。
"""
import asyncio
import io
import logging
import random
from datetime import timedelta

from minio import Minio

from app.config import settings

logger = logging.getLogger(__name__)

RETRIES = 3
_BACKOFF = (0.5, 1.0, 2.0)


class MinioError(RuntimeError):
    """MinIO 操作重试用尽后的统一异常。"""


async def _with_retry(op, desc: str):
    last: Exception | None = None
    for attempt in range(RETRIES):
        try:
            return await asyncio.to_thread(op)
        except Exception as e:
            last = e
            if attempt < RETRIES - 1:
                delay = _BACKOFF[attempt] + random.random() * 0.2
                logger.warning("MinIO %s 失败(第 %d 次): %s，%.1fs 后重试",
                               desc, attempt + 1, e, delay)
                await asyncio.sleep(delay)
    raise MinioError(f"{desc} 失败（重试 {RETRIES} 次）: {last}") from last


class MinioStorage:
    def __init__(self):
        self._client = Minio(settings.minio_endpoint,
                             access_key=settings.minio_access_key,
                             secret_key=settings.minio_secret_key,
                             secure=settings.minio_secure)
        self._bucket = settings.minio_bucket

    async def ensure_bucket(self) -> None:
        def _ensure():
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
        await _with_retry(_ensure, "建桶检查")

    async def put(self, key: str, data: bytes,
                  content_type: str = "application/octet-stream") -> None:
        await _with_retry(
            lambda: self._client.put_object(self._bucket, key,
                                            io.BytesIO(data), len(data),
                                            content_type=content_type),
            f"上传对象 {key}")

    async def get(self, key: str) -> bytes:
        def _get() -> bytes:
            resp = self._client.get_object(self._bucket, key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()
        return await _with_retry(_get, f"取对象 {key}")

    async def presigned_url(self, key: str, expires_hours: int = 1) -> str:
        return await _with_retry(
            lambda: self._client.presigned_get_object(
                self._bucket, key, timedelta(hours=expires_hours)),
            f"预签名 {key}")

    async def remove(self, key: str) -> None:
        await _with_retry(
            lambda: self._client.remove_object(self._bucket, key),
            f"删对象 {key}")


_storage: MinioStorage | None = None


def get_minio() -> MinioStorage:
    global _storage
    if _storage is None:
        _storage = MinioStorage()
    return _storage
