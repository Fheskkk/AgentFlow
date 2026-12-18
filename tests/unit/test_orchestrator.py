"""编排器核心逻辑离线测试（不依赖数据库和 LLM，只依赖 pydantic）：

    python tests/unit/test_orchestrator.py

覆盖：条件分支跳过、default 兜底边、token 事件透传、变量解析（含原始类型）、
数值条件、工作流校验（环/未注册类型/非法条件/answer_nodes）。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.context import RunContext                     # noqa: E402
from app.core.events import FlowEvent                       # noqa: E402
from app.core.orchestrator import Workflow, WorkflowError   # noqa: E402
from app.core.registry import register                      # noqa: E402


@register("mock_intent")
async def mock_intent(node, ctx):
    ctx.set_output(node["id"], {"intent": "chat", "score": 0.8})


@register("mock_kb")
async def mock_kb(node, ctx):
    ctx.set_output(node["id"], {"context": "参考资料……", "meta": {"pages": 3}})


@register("mock_answer")
async def mock_answer(node, ctx):
    for tok in ["你", "好", "！"]:
        yield FlowEvent(type="token", node_id=node["id"], run_id=ctx.run_id, data=tok)
    ctx.set_output(node["id"], {"text": "你好！"})


SPEC = {
    "name": "test_flow",
    "answer_nodes": ["answer_rag", "answer_direct"],
    "nodes": [
        {"id": "intent_1", "type": "mock_intent"},
        {"id": "kb_1", "type": "mock_kb"},
        {"id": "answer_rag", "type": "mock_answer", "config": {}},
        {"id": "answer_direct", "type": "mock_answer", "config": {}},
    ],
    "edges": [
        {"from": "intent_1", "to": "kb_1",
         "when": {"var": "intent_1.intent", "in": ["product"]}},
        {"from": "kb_1", "to": "answer_rag"},
        {"from": "intent_1", "to": "answer_direct", "default": True},
    ],
}


async def main() -> None:
    # 1) 条件分支：intent=chat → kb 分支被跳过，走 default 兜底
    wf = Workflow(SPEC)
    events = [ev async for ev in wf.run({"query": "你好"})]
    types = [(e.type, e.node_id) for e in events]

    assert ("node_start", "intent_1") in types
    assert ("node_start", "kb_1") not in types, "未命中的条件分支应被跳过"
    assert ("node_start", "answer_rag") not in types, "被跳过节点的后继也应被跳过"
    assert ("node_start", "answer_direct") in types
    tokens = [e.data for e in events if e.type == "token"]
    assert tokens == ["你", "好", "！"], f"token 透传异常: {tokens}"
    end = [e for e in events if e.type == "workflow_end"][-1]
    assert end.data["status"] == "ok"
    answer_end = [e for e in events
                  if e.type == "node_end" and e.node_id == "answer_direct"][-1]
    assert answer_end.data["text"] == "你好！"

    # 2) 变量解析：嵌在字符串里转文本；整体为单个变量时保留原始类型；支持列表下标
    ctx = RunContext("r1", {"query": "Q"})
    ctx.set_output("n1", {"intent": "chat", "score": 0.8})
    ctx.set_output("hits", [{"content": "第一条"}])
    assert ctx.resolve("a {{input.query}} b {{n1.intent}}") == "a Q b chat"
    assert ctx.resolve({"k": "{{n1.intent}}"}) == {"k": "chat"}
    assert ctx.resolve("{{n1.score}}") == 0.8
    assert ctx.resolve("{{hits.0.content}}") == "第一条"
    assert ctx.resolve({"nested": ["x", "{{n1.intent}}"]}) == {"nested": ["x", "chat"]}

    # 3) 数值条件：gt / lte + and 组合
    spec_num = {
        "nodes": [{"id": "intent_1", "type": "mock_intent"},
                  {"id": "high", "type": "mock_answer"},
                  {"id": "low", "type": "mock_answer"}],
        "edges": [
            {"from": "intent_1", "to": "high",
             "when": {"and": [{"var": "intent_1.score", "gt": 0.5},
                               {"var": "intent_1.intent", "eq": "chat"}]}},
            {"from": "intent_1", "to": "low",
             "when": {"var": "intent_1.score", "lte": 0.5}},
        ],
    }
    evs_num = [ev async for ev in Workflow(spec_num).run({"query": "x"})]
    started = {e.node_id for e in evs_num if e.type == "node_start"}
    assert started == {"intent_1", "high"}, started

    # 4) 环检测
    try:
        Workflow({"nodes": [{"id": "a", "type": "mock_answer"},
                            {"id": "b", "type": "mock_answer"}],
                  "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]})
        raise AssertionError("应当检测到环")
    except WorkflowError as e:
        assert "环" in str(e)

    # 5) 未注册类型
    try:
        Workflow({"nodes": [{"id": "a", "type": "no_such_type"}], "edges": []})
        raise AssertionError("应当报未注册类型")
    except WorkflowError as e:
        assert "未注册" in str(e)

    # 6) 非法条件运算在构建时就被拒绝
    try:
        Workflow({"nodes": [{"id": "a", "type": "mock_answer"},
                            {"id": "b", "type": "mock_answer"}],
                  "edges": [{"from": "a", "to": "b",
                             "when": {"var": "a.text", "regex": "x"}}]})
        raise AssertionError("应当拒绝未知条件运算")
    except WorkflowError as e:
        assert "不支持的条件运算" in str(e)

    # 7) answer_nodes 引用不存在的节点
    try:
        Workflow({"nodes": [{"id": "a", "type": "mock_answer"}],
                  "answer_nodes": ["missing"], "edges": []})
        raise AssertionError("应当拒绝不存在的 answer_nodes")
    except WorkflowError as e:
        assert "answer_nodes" in str(e)

    print("[PASS] 编排器离线测试全部通过")


if __name__ == "__main__":
    asyncio.run(main())