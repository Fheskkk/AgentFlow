"""通用综合工作流端到端离线测试（不依赖数据库/LLM/外部服务）：

    python tests/unit/test_support_flow.py

使用 seed/workflows/support_assistant.json 覆盖：
1. 知识库问答分支：决策路由 → 检索 → 流式 token / sentence 事件 / answer_type
2. 结构化动作分支：非流式 JSON + output_schema 校验 + 自愈重试 + 字段定序
3. 直接对话分支
4. ASR 文本透传 / 音频转写（mock）
5. 静态 reply 节点
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.nodes.asr as m_asr           # noqa: E402
import app.nodes.decision as m_decision  # noqa: E402
import app.nodes.llm_answer as m_answer  # noqa: E402
import app.rag.retrieve as m_retrieve    # noqa: E402
from app.core.context import RunContext  # noqa: E402
from app.core.orchestrator import Workflow  # noqa: E402
from app.nodes.reply import reply        # noqa: E402
import app.nodes  # noqa: E402, F401  注册节点

ROOT = Path(__file__).resolve().parents[2]
SPEC = json.loads((ROOT / "seed/workflows/support_assistant.json").read_text(encoding="utf-8"))

# 模拟 spec 存进 PG jsonb 后的键序：properties 的书写顺序不可信，
# 输出字段顺序只认 required 数组。
_action_cfg = next(n for n in SPEC["nodes"] if n["id"] == "answer_action")["config"]
_action_cfg["output_schema"]["properties"] = {
    k: _action_cfg["output_schema"]["properties"][k]
    for k in ("result", "target", "action")}

SEARCH_CALLS: list[dict] = []


class FakeGateway:
    def __init__(self, intent="knowledge_qa", urgent=0.0,
                 stream_text=None, action_outputs=None):
        self.intent = intent
        self.urgent = urgent
        self._stream_text = stream_text or "退换货期限**为7天**。签收后0.5%手续费。"
        self._action_outputs = list(action_outputs or [])
        self.json_calls = []      # [(kind, messages, schema)]
        self.stream_calls = []

    async def chat_json(self, model, messages, temperature=0.0,
                        enable_thinking=None, schema=None):
        system = messages[0]["content"] if messages else ""
        if "结构化决策器" in system:
            self.json_calls.append(("decision", messages, schema))
            return {"answers": {
                "intent": {"choice": self.intent, "confidence": 0.9},
                "urgent": {"noul": self.urgent},
            }}
        if "结构化操作规划器" in system:
            self.json_calls.append(("action", messages, schema))
            return self._action_outputs.pop(0)
        raise AssertionError(f"意外的 chat_json 调用: {system[:40]}")

    async def chat_stream(self, model, messages, temperature=0.7, enable_thinking=None):
        self.stream_calls.append(messages)
        for m in messages:
            assert "{{" not in str(m.get("content", "")), "system prompt 变量未解析"
        for tok in self._stream_text:
            yield tok


async def fake_search_multi(queries, **kwargs):
    SEARCH_CALLS.append({"queries": queries, **kwargs})
    kb = kwargs.get("kb")
    return ([{"id": 1, "content": f"[{kb}] 检索内容：{queries[0]}",
              "score": 0.9, "score_type": "rerank", "meta": {},
              "query": queries[0]}],
            {"queries": queries, "degraded": []})


async def fake_expand(query, prompt=None, max_intents=None):
    return []   # 问题拆解走真实 LLM，离线测试不依赖


async def run(intent, urgent=0.0, variables=None, action_outputs=None,
              stream_text=None):
    gw = FakeGateway(intent=intent, urgent=urgent,
                     action_outputs=action_outputs, stream_text=stream_text)
    m_answer.get_gateway = lambda: gw
    m_decision.get_gateway = lambda: gw
    m_retrieve.search_multi = fake_search_multi
    m_retrieve.expand_query = fake_expand
    events = [e async for e in Workflow(SPEC).run(
        {"query": "文本兜底", "history": [], "variables": variables or {}})]
    return gw, events


async def main():
    SEARCH_CALLS.clear()

    # ---- 1. 知识库问答：决策路由 → 检索 → 流式回答 + sentence ----
    gw, events = await run("knowledge_qa")
    seq = [(e.type, e.node_id) for e in events]
    assert ("node_start", "kb_1") in seq, seq
    assert ("node_start", "answer_kb") in seq, seq
    assert ("node_start", "answer_action") not in seq
    assert ("node_start", "answer_chat") not in seq
    assert ("node_start", "reply_fallback") not in seq
    asr_end = next(e for e in events if e.type == "node_end" and e.node_id == "asr_1")
    assert asr_end.data["text"] == "文本兜底", asr_end.data
    decision_call = next(c for c in gw.json_calls if c[0] == "decision")
    assert "文本兜底" in decision_call[1][1]["content"]
    assert SEARCH_CALLS and SEARCH_CALLS[0]["kb"] == "support"
    assert SEARCH_CALLS[0]["queries"][0] == "文本兜底"
    start = next(e for e in events
                 if e.type == "node_start" and e.node_id == "answer_kb")
    assert start.data == {"type": "chat"}, start.data
    tokens = [e.data for e in events if e.type == "token"]
    assert "".join(tokens) == gw._stream_text
    sents = [e.data for e in events if e.type == "sentence"]
    assert sents == ["退换货期限为7天。", "签收后0.5%手续费。"], sents
    answer_end = next(e for e in events
                      if e.type == "node_end" and e.node_id == "answer_kb")
    assert answer_end.data["text"] == gw._stream_text
    assert [e for e in events if e.type == "workflow_end"][-1].data["status"] == "ok"
    print("[PASS] 知识库分支：决策路由 / 检索 / token+sentence / answer_type")

    # ---- 2. 结构化动作：非流式 JSON + 校验重试 + 字段顺序 ----
    gw, events = await run(
        "structured_action",
        action_outputs=[
            {"action": "create", "target": "登录异常"},  # 缺 result → 重试
            {"result": "已登记", "action": "create", "target": "登录异常"},
        ])
    seq = [(e.type, e.node_id) for e in events]
    assert ("node_end", "answer_action") in seq
    assert not [e for e in events if e.type in ("token", "sentence")]
    assert not any(e.node_id == "kb_1" and e.type == "node_start" for e in events)
    act_start = next(e for e in events
                     if e.type == "node_start" and e.node_id == "answer_action")
    assert act_start.data == {"type": "action"}, act_start.data
    act_end = next(e for e in events
                   if e.type == "node_end" and e.node_id == "answer_action")
    assert act_end.data == {"action": "create", "target": "登录异常", "result": "已登记"}
    assert list(act_end.data) == ["action", "target", "result"], "字段顺序应按 required 归一"
    action_calls = [c for c in gw.json_calls if c[0] == "action"]
    assert len(action_calls) == 2, "自愈重试应恰好发生一次"
    assert "缺少字段" in action_calls[1][1][-1]["content"]
    assert action_calls[0][2] is None, "默认使用 json_object，不强制模型侧 JSON Schema"
    print("[PASS] 结构化动作分支：非流式 JSON / 自愈重试 / answer_type=action")

    # 2b. json_schema=true 时把 output_schema 转为 JSON Schema 传给模型
    gw_schema = FakeGateway(action_outputs=[{"name": "示例", "count": 2}])
    m_answer.get_gateway = lambda: gw_schema
    ctx_schema = RunContext("rs", {"query": "生成结构化结果"})
    async for _ in m_answer.llm_answer({
        "id": "out", "type": "llm_answer",
        "config": {"stream": False, "json_schema": True,
                   "system": "结构化操作规划器",
                   "output_schema": {"name": "string", "count": "integer"},
                   "user": "{{input.query}}"}}, ctx_schema):
        pass
    assert ctx_schema.outputs["out"] == {"name": "示例", "count": 2}
    assert gw_schema.json_calls[0][2] == {
        "type": "object",
        "properties": {"name": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["name", "count"],
        "additionalProperties": False,
    }
    print("[PASS] json_schema=true：output_schema 转模型侧 JSON Schema")

    # ---- 3. 直接对话分支：不触发检索 ----
    SEARCH_CALLS.clear()
    gw, events = await run("chitchat")
    seq = [(e.type, e.node_id) for e in events]
    assert ("node_start", "answer_chat") in seq
    assert not SEARCH_CALLS, "闲聊分支不应触发检索"
    chat_start = next(e for e in events
                      if e.type == "node_start" and e.node_id == "answer_chat")
    assert chat_start.data == {"type": "chat"}
    assert "".join(e.data for e in events if e.type == "token") == gw._stream_text
    print("[PASS] 直接对话分支：跳过检索 / 流式回答")

    # ---- 4. ASR：有音频 URL 时转写，转写结果进入决策与检索 ----
    old_id, old_key = m_asr.settings.tencent_secret_id, m_asr.settings.tencent_secret_key
    old_llm_key = m_asr.settings.llm_api_key
    m_asr.settings.tencent_secret_id = ""
    m_asr.settings.tencent_secret_key = ""
    m_asr.settings.llm_api_key = "test-key"

    async def fake_openai_transcribe(url, fmt, model=None):
        assert url == "https://example.com/a.mp3"
        return {"text": "我要查询退换货政策"}

    m_asr._openai_transcribe = fake_openai_transcribe
    try:
        SEARCH_CALLS.clear()
        gw, events = await run(
            "knowledge_qa", variables={"audio_url": "https://example.com/a.mp3"})
        asr_end = next(e for e in events if e.type == "node_end" and e.node_id == "asr_1")
        assert asr_end.data["text"] == "我要查询退换货政策", asr_end.data
        decision_call = next(c for c in gw.json_calls if c[0] == "decision")
        assert "我要查询退换货政策" in decision_call[1][1]["content"]
        assert SEARCH_CALLS[0]["queries"][0] == "我要查询退换货政策"
    finally:
        m_asr.settings.tencent_secret_id, m_asr.settings.tencent_secret_key = old_id, old_key
        m_asr.settings.llm_api_key = old_llm_key
    print("[PASS] ASR 分支：音频转写 → 决策与检索使用转写文本")

    # ---- 5. 静态 reply 节点（模板解析 + 非对象保护）----
    ctx = RunContext("r1", {"query": "你好"})
    await reply({"id": "r1", "config": {"output": {"message": "收到：{{input.query}}"}}}, ctx)
    assert ctx.outputs["r1"] == {"message": "收到：你好"}
    ctx2 = RunContext("r2", {"query": "q"})
    await reply({"id": "r2", "config": {"output": "纯文本"}}, ctx2)
    assert ctx2.outputs["r2"] == {"value": "纯文本"}
    print("[PASS] 静态 reply 节点：模板解析 / 兜底包装")

    print("\n[PASS] 通用综合工作流离线测试全部通过")


if __name__ == "__main__":
    asyncio.run(main())