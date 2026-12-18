"""工作流管理 API：列表 / 查 / upsert（带校验）/ 删除。"""
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.core.orchestrator import Workflow

router = APIRouter(prefix="/api/workflows")


def _jsonb(value):
    """asyncpg 默认把 jsonb 返回为字符串，读路径统一解析。"""
    return json.loads(value) if isinstance(value, str) else value


@router.get("")
async def list_workflows(request: Request):
    rows = await request.app.state.pool.fetch(
        "SELECT name, updated_at, spec->'nodes' AS nodes "
        "FROM workflows ORDER BY name")
    return [{"name": r["name"],
             "node_count": len(_jsonb(r["nodes"]) or []),
             "updated_at": r["updated_at"]} for r in rows]


@router.get("/{name}")
async def get_workflow(name: str, request: Request):
    row = await request.app.state.pool.fetchrow(
        "SELECT spec FROM workflows WHERE name = $1", name)
    if row is None:
        raise HTTPException(404, f"工作流不存在: {name}")
    return _jsonb(row["spec"])


class WorkflowUpsert(BaseModel):
    spec: dict


@router.put("/{name}")
async def upsert_workflow(name: str, body: WorkflowUpsert, request: Request):
    spec = {**body.spec, "name": name}
    try:
        Workflow(spec)  # 校验：节点类型 / 边引用 / 无环
    except Exception as e:
        raise HTTPException(400, f"工作流定义非法: {e}")
    await request.app.state.pool.execute(
        """INSERT INTO workflows (name, spec) VALUES ($1, $2::jsonb)
           ON CONFLICT (name) DO UPDATE
           SET spec = $2::jsonb, updated_at = now()""",
        name, json.dumps(spec, ensure_ascii=False))
    return {"name": name, "status": "ok"}


@router.delete("/{name}")
async def delete_workflow(name: str, request: Request):
    await request.app.state.pool.execute("DELETE FROM workflows WHERE name = $1", name)
    return {"status": "ok"}
