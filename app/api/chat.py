"""对话入口：POST /api/chat → SSE 事件流（全链路不缓冲，token 即时透传）。

并发纪律：
- 历史查询/消息落库在流开始前完成（临时连接）
- 流期间不持有任何 DB 连接，trace 落库用独立短事务

对外协议（出口收敛见 _public_event + events.py docstring）：
- 响应头：X-Chat-Id（会话 ID，续聊带回）+ X-Run-Id（排查用）
- 对外帧仅 type/data/ts；事件只保留 answer_nodes 的 node_start(可含 type 路由信号) /
  token / sentence / node_error / workflow_end，内部节点事件与 node_end 不下发
- workflow_end.answer：流式回答节点拼成 {"content": ...}；非流式回答节点直接输出其
  JSON 对象（形状由工作流回答节点的输出决定）
"""
import asyncio
import json
import logging
import uuid
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.events import FlowEvent
from app.core.orchestrator import Workflow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


def _public_event(ev: FlowEvent, answer_nodes: set[str]) -> FlowEvent | None:
    """出口收敛：内部节点事件与 node_end 不下发。

    对外只保留：回答节点 node_start（带 answer_type 时作为路由信号）/ token /
    sentence / node_error / workflow_end（终稿与收尾）。内部全量事件仍落
    run_events 表，排查走 run_events。返回 None = 该帧不下发。
    """
    if ev.type == "node_end":
        return None
    if answer_nodes and ev.node_id not in answer_nodes \
            and ev.type in ("node_start", "token", "sentence"):
        return None
    return ev


class ChatRequest(BaseModel):
    workflow: str
    query: str
    chatId: UUID | None = None        # 续聊带回；不传则开新会话（响应头 X-Chat-Id）
    variables: dict = Field(default_factory=dict)


@router.post("/chat")
async def chat(req: ChatRequest, request: Request):
    pool = request.app.state.pool

    # ---- 准备阶段（流开始前，临时连接）----
    row = await pool.fetchrow("SELECT spec FROM workflows WHERE name = $1", req.workflow)
    if row is None:
        raise HTTPException(404, f"工作流不存在: {req.workflow}")
    try:
        spec = json.loads(row["spec"]) if isinstance(row["spec"], str) else row["spec"]
        wf = Workflow(spec)
    except Exception as e:
        raise HTTPException(400, f"工作流定义非法: {e}")

    if req.chatId is None:
        conv_id = await pool.fetchval(
            "INSERT INTO conversations (title) VALUES ($1) RETURNING id", req.query[:60])
    else:
        if not await pool.fetchval(
                "SELECT 1 FROM conversations WHERE id = $1", req.chatId):
            raise HTTPException(404, "会话不存在")
        conv_id = req.chatId

    history_rows = await pool.fetch(
        "SELECT role, content FROM messages WHERE conversation_id = $1 "
        "ORDER BY id DESC LIMIT 20", conv_id)
    history = [{"role": r["role"], "content": r["content"]}
               for r in reversed(history_rows)]

    await pool.execute(
        "INSERT INTO messages (conversation_id, role, content) VALUES ($1, 'user', $2)",
        conv_id, req.query)

    run_id = uuid.uuid4().hex
    await pool.execute(
        "INSERT INTO runs (id, workflow, conversation_id) VALUES ($1, $2, $3)",
        run_id, req.workflow, conv_id)

    answer_nodes = set(wf.spec.get("answer_nodes", []))

    # ---- 流式阶段 ----
    async def trace_event(ev: FlowEvent) -> None:
        """非 token 事件落 run_events（fire-and-forget，失败不影响主流程）。"""
        try:
            await pool.execute(
                "INSERT INTO run_events (run_id, node_id, type, payload) "
                "VALUES ($1, $2, $3, $4::jsonb)",
                ev.run_id, ev.node_id, ev.type,
                json.dumps(ev.data, ensure_ascii=False, default=str)
                if ev.data is not None else None)
        except Exception:
            logger.warning("trace 写入失败 run=%s", ev.run_id, exc_info=True)

    async def event_stream():
        answer_parts: list[str] = []
        answer_type: str | None = None   # 回答节点 node_start 声明的类型（协议层路由信号）
        answer_output: dict | None = None  # 非流式回答节点的完整输出
        answer: object = ""
        end_status: str | None = None
        try:
            async for ev in wf.run(
                    {"query": req.query, "history": history, "variables": req.variables},
                    run_id=run_id):
                if ev.type == "token":
                    if not answer_nodes or ev.node_id in answer_nodes:
                        answer_parts.append(ev.data)
                else:
                    asyncio.create_task(trace_event(ev))
                    if ev.type == "node_start" and isinstance(ev.data, dict) \
                            and ev.data.get("type") \
                            and (not answer_nodes or ev.node_id in answer_nodes):
                        answer_type = ev.data["type"]
                    if ev.type == "node_end" \
                            and (not answer_nodes or ev.node_id in answer_nodes) \
                            and isinstance(ev.data, dict):
                        answer_output = ev.data
                    if ev.type == "workflow_end":
                        end_status = (ev.data or {}).get("status")
                        # 终稿：流式节点拼 token；非流式节点取完整输出。
                        if answer_parts:
                            answer = {"content": "".join(answer_parts)}
                        elif answer_output is not None:
                            answer = ({"content": answer_output["text"]}
                                      if answer_type == "chat" and "text" in answer_output
                                      else dict(answer_output))
                        else:
                            answer = ""
                        ev.data = {**(ev.data or {}), "answer": answer,
                                   "chatId": str(conv_id)}
                pub = _public_event(ev, answer_nodes)
                if pub is not None:
                    yield pub.sse(public=True)
        except Exception as exc:  # 兜底：执行器异常也以事件形式收尾，SSE 不断流
            logger.exception("工作流执行异常 run=%s", run_id)
            yield FlowEvent(type="workflow_end", run_id=run_id,
                            data={"status": "error", "error": str(exc)}) \
                .sse(public=True)
        finally:
            answer_str = (answer if isinstance(answer, str)
                          else json.dumps(answer, ensure_ascii=False)
                          if isinstance(answer, dict) else "")
            try:
                if answer_str:
                    await pool.execute(
                        "INSERT INTO messages (conversation_id, run_id, role, content) "
                        "VALUES ($1, $2, 'assistant', $3)", conv_id, run_id, answer_str)
                await pool.execute(
                    "UPDATE runs SET status = $2, finished_at = now() WHERE id = $1",
                    run_id, "ok" if (end_status == "ok" and answer_str) else "error")
            except Exception:
                logger.warning("会话落库失败 run=%s", run_id, exc_info=True)

    return StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "X-Chat-Id": str(conv_id), "X-Run-Id": run_id})