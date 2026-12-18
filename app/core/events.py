"""SSE 事件协议：工作流内部执行与对外输出共用同一套事件模型，出口视图在 chat.py 收敛。

内部（全量，落 run_events 表）：type / run_id / node_id / data / ts。
对外（SSE 帧）：仅 type / data / ts；run_id 与 chatId 走响应头（X-Run-Id / X-Chat-Id），
node_id 不对外——内部节点命名是实现细节。

下游消费方按 type 过滤：
- node_start: 回答节点开始执行；若节点 config 声明了 answer_type，data = {"type": ...}
  （值由工作流定义，如 chat 或自定义类型），先于内容到达，可用于路由
- token:   LLM 增量文本（data 为字符串），收到即可立刻透传给前端
- sentence: 朗读句事件（data 为字符串）——已按句边界切分并清洗 markdown 的
  可朗读文本，可选启用（config.sentences=true），供逐句 TTS 消费
- node_error: 任意节点执行失败，data.error 为错误信息
- workflow_end: 整次执行结束（data.status: ok | error；附 answer 与 chatId）

node_end 与未列入 answer_nodes 的内部节点事件不下发——内部输出对调用方不可见。
"""
import json
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

EventType = Literal["node_start", "node_end", "node_error", "token",
                    "sentence", "workflow_end"]


class FlowEvent(BaseModel):
    type: EventType
    run_id: str
    node_id: str | None = None
    data: Any = None
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def sse(self, public: bool = False) -> str:
        """序列化为 SSE 帧。public=True 只输出 type/data/ts（对外帧不带
        run_id/node_id）；默认输出全量字段，供内部 trace 落库。"""
        if public:
            body = {"type": self.type, "data": self.data,
                    "ts": self.ts.isoformat()}
            return f"data: {json.dumps(body, ensure_ascii=False, default=str)}\n\n"
        return f"data: {self.model_dump_json()}\n\n"