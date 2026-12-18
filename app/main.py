"""应用入口。"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

import app.nodes  # noqa: F401  导入即注册节点类型
from app.api import chat, files, kb, workflows
from app.db.pool import close_pool, init_pool
from app.storage.minio import get_minio

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await init_pool()          # 含幂等建表
    await get_minio().ensure_bucket()
    # 崩溃恢复：重启会杀掉进行中的后台处理任务，ingesting 状态卡死不可重入
    # （reprocess 对 ingesting 返回 409）。启动时统一重置回 pending，由 reprocess/seeder 重跑。
    reset = await app.state.pool.execute(
        "UPDATE kb_documents SET status='pending' WHERE status='ingesting'")
    if reset and reset.startswith("UPDATE"):
        n = int(reset.split()[-1])
        if n:
            logger.warning("启动清扫：%d 篇 ingesting 文档重置为 pending（重启中断，需 reprocess/重灌）", n)
    yield
    await close_pool()


app = FastAPI(title="AgentFlow", version="0.1.0", lifespan=lifespan)

app.include_router(chat.router)
app.include_router(workflows.router)
app.include_router(kb.router)
app.include_router(files.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
