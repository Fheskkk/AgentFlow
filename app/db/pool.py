"""asyncpg 连接池。

纪律（并发正确的关键）：
- 每次 DB 操作临时 acquire，用完即还；严禁在整条 SSE 流期间持有连接，
  否则 50 条并发流就能占满连接池，把管理面接口全部卡死。
"""
import asyncio
import logging
from pathlib import Path
from typing import Optional

import asyncpg

from app.config import settings

logger = logging.getLogger(__name__)

_pool: Optional[asyncpg.Pool] = None
_init_lock = asyncio.Lock()


async def init_pool() -> asyncpg.Pool:
    global _pool
    async with _init_lock:
        if _pool is None:
            _pool = await asyncpg.create_pool(
                dsn=settings.pg_dsn,
                min_size=settings.pg_pool_min,
                max_size=settings.pg_pool_max)
            await apply_schema(_pool)
            logger.info("PG 连接池就绪 (max=%d)", settings.pg_pool_max)
    return _pool


async def get_pool() -> asyncpg.Pool:
    return _pool if _pool is not None else await init_pool()


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def apply_schema(pool: asyncpg.Pool) -> None:
    """幂等建表。__DIM__ 替换为配置的 embedding 维度（与模型必须一致）。"""
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    sql = sql.replace("__DIM__", str(settings.embedding_dimensions))
    async with pool.acquire() as conn:
        await conn.execute(sql)
