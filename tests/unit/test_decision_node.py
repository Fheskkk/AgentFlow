"""决策节点离线测试：LLM 后端 / SystemOne 后端 / 输出校验重试 / 条件边路由。

    python tests/unit/test_decision_node.py

不依赖数据库和真实模型服务。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.nodes.decision as m_decision         # noqa: E402
from app.core.context import RunContext        # noqa: E402
from app.core.orchestrator import Workflow     # noqa: E402
from app.core.registry import register, registered_types  # noqa: E402
import app.nodes  # noqa: E402, F401  注册内置节点


class FakeSystemOneGateway:
    async def decision(self, state, questions, model=None):
        assert state == {"content": "订单支付后 25 小时未到账"}
        assert model == "decision-model-preview"
        assert set(questions) == {"department", "escalate"}
        return {
            "answers": {
                "department": {"type": "choice", "choice": "billing",
                               "confidence": 0.88},
                "escalate": {"type": "noul", "noul": 0.99},
            },
            "usage": {"input_tokens": 125, "output_tokens": 0},
            "latency_ms": 52.1,
        }


class FakeLLMGateway:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.schemas = []
        self.models = []

    async def chat_json(self, model, messages, temperature=0.0,
                        enable_thinking=None, schema=None):
        self.models.append(model)
        self.calls.append(messages)
        self.schemas.append(schema)
        return self.outputs.pop(0)


@register("test_noop")
async def _noop(node, ctx):
    ctx.set_output(node["id"], {"ok": True})


async def main():
    assert "decision" in registered_types()

    # ---- 1) systemone 后端：模板解析 + 原始响应 + 条件边 ----
    m_decision.get_gateway = lambda: FakeSystemOneGateway()
    node = {
        "id": "route_1",
        "type": "decision",
        "config": {
            "backend": "systemone",
            "model": "decision-model-preview",
            "state": {"content": "{{input.query}}"},
            "questions": {
                "department": {"type": "choice",
                               "criteria": {"billing": "支付问题",
                                            "technical": "技术问题"}},
                "escalate": {"type": "noul"},
            },
        },
    }
    ctx = RunContext("r1", {"query": "订单支付后 25 小时未到账"})
    await m_decision.decision(node, ctx)
    out = ctx.outputs["route_1"]
    assert out["answers"]["department"]["choice"] == "billing"
    assert out["answers"]["escalate"]["noul"] == 0.99

    spec = {
        "nodes": [node,
                  {"id": "escalate_path", "type": "test_noop"},
                  {"id": "normal_path", "type": "test_noop"}],
        "edges": [
            {"from": "route_1", "to": "escalate_path",
             "when": {"var": "route_1.answers.escalate.noul", "gt": 0.9}},
            {"from": "route_1", "to": "normal_path",
             "when": {"var": "route_1.answers.escalate.noul", "eq": 0.0}},
        ],
    }
    events = [e async for e in Workflow(spec).run(
        {"query": "订单支付后 25 小时未到账", "history": [], "variables": {}})]
    started = {e.node_id for e in events if e.type == "node_start"}
    assert started == {"route_1", "escalate_path"}, started
    assert [e for e in events if e.type == "workflow_end"][-1].data["status"] == "ok"

    # ---- 2) llm 后端：默认模型调用、JSON Schema、校验失败自愈重试 ----
    questions = {
        "intent": {"type": "choice", "instructions": "用户诉求",
                   "criteria": {"faq": "知识咨询", "action": "结构化操作"}},
        "urgent": {"type": "noul", "instructions": "是否紧急"},
        "priority": {"type": "score", "instructions": "优先级",
                     "criteria": ["低", "中", "高"]},
    }
    gw = FakeLLMGateway([
        # 第一次：choice 不在允许选项内 → 触发重试
        {"answers": {"intent": {"choice": "other"}, "urgent": {"noul": 0.2},
                     "priority": {"score": 0.5}}},
        # 第二次：合法输出
        {"answers": {"intent": {"choice": "faq", "confidence": 0.9, "reason": "咨询"},
                     "urgent": {"noul": 0.2},
                     "priority": {"score": 0.7, "label": "中"}}},
    ])
    m_decision.get_gateway = lambda: gw
    node_llm = {
        "id": "route_1", "type": "decision",
        "config": {"backend": "llm", "model": "demo-model", "json_schema": True,
                   "state": {"content": "{{input.query}}"}, "questions": questions},
    }
    ctx2 = RunContext("r2", {"query": "怎么申请退款？"})
    await m_decision.decision(node_llm, ctx2)
    out2 = ctx2.outputs["route_1"]
    assert out2["answers"]["intent"] == {
        "type": "choice", "choice": "faq", "confidence": 0.9, "reason": "咨询"}
    assert out2["answers"]["urgent"] == {"type": "noul", "noul": 0.2}
    assert out2["answers"]["priority"] == {"type": "score", "score": 0.7, "label": "中"}
    assert out2["backend"] == "llm" and out2["model"] == "demo-model"
    assert len(gw.calls) == 2, "非法输出应触发一次自愈重试"
    assert "不合要求" in gw.calls[1][-1]["content"]
    assert gw.models[0] == "demo-model"
    schema = gw.schemas[0]
    assert schema["required"] == ["answers"]
    assert schema["properties"]["answers"]["properties"]["intent"]["properties"]["choice"]["enum"] == ["faq", "action"]

    # ---- 3) 宽松归一：choice 直接给字符串、noul 给布尔值 ----
    gw2 = FakeLLMGateway([{"answers": {"intent": "action", "urgent": True}}])
    m_decision.get_gateway = lambda: gw2
    node_short = {
        "id": "route_1", "type": "decision",
        "config": {"backend": "llm", "state": "x",
                   "questions": {"intent": questions["intent"],
                                 "urgent": questions["urgent"]}},
    }
    ctx3 = RunContext("r3", {})
    await m_decision.decision(node_short, ctx3)
    assert ctx3.outputs["route_1"]["answers"]["intent"]["choice"] == "action"
    assert ctx3.outputs["route_1"]["answers"]["urgent"]["noul"] == 1.0
    assert gw2.schemas[0] is None, "未开启 json_schema 时不应传响应 schema"

    # ---- 4) 配置校验错误 ----
    try:
        await m_decision.decision(
            {"id": "bad", "type": "decision", "config": {"backend": "llm", "state": "x"}},
            RunContext("r4", {}))
        raise AssertionError("缺少 questions 应当报错")
    except ValueError:
        pass
    try:
        await m_decision.decision(
            {"id": "bad2", "type": "decision",
             "config": {"backend": "nope", "state": "x",
                        "questions": {"q": {"type": "noul"}}}},
            RunContext("r5", {}))
        raise AssertionError("未知后端应当报错")
    except ValueError as e:
        assert "不支持的决策后端" in str(e)

    # ---- 5) 网关重试分类：429/5xx/超时可重试，其余 4xx 不重试 ----
    import httpx
    from app.llm.gateway import LLMGateway

    req = httpx.Request("POST", "https://example.invalid")

    def status_error(code):
        return httpx.HTTPStatusError(
            "x", request=req, response=httpx.Response(code, request=req))

    assert LLMGateway._is_retryable(status_error(429))
    assert LLMGateway._is_retryable(status_error(503))
    assert not LLMGateway._is_retryable(status_error(400))
    assert LLMGateway._is_retryable(httpx.ReadTimeout("timeout"))

    print("[PASS] 决策节点离线测试通过（LLM/SystemOne 后端 / 校验重试 / 条件边路由）")


if __name__ == "__main__":
    asyncio.run(main())