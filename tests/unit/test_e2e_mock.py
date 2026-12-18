"""端到端链路测试（不依赖数据库/LLM/MinIO）：真实节点 handler + 假网关 + 假检索。

    python tests/unit/test_e2e_mock.py

验证：意图分支 → 检索节点 → 模板变量注入（{{kb_1.context}}）→ 回答节点流式透传。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import app.nodes.llm_answer as m_answer          # noqa: E402
import app.nodes.llm_intent as m_intent           # noqa: E402
import app.rag.retrieve as m_retrieve             # noqa: E402
from app.core.orchestrator import Workflow        # noqa: E402
import app.nodes  # noqa: E402, F401  注册节点


class FakeGateway:
    async def chat_stream(self, model, messages, temperature=0.7, enable_thinking=None):
        assert "{{" not in messages[0]["content"], "system prompt 里的变量未被解析"
        for tok in ["退", "货", "政", "策", "…"]:
            yield tok

    async def chat_json(self, model, messages, temperature=0.0, enable_thinking=None):
        return {"intent": "product", "reason": "询问政策"}


async def fake_search_multi(queries, per_query_top_k=None, total_top_k=None,
                            use_rerank=True, kb=None, min_score=None,
                            vector_weight=None, text_weight=None,
                            rerank_concurrency=None, vector_min_score=None):
    assert queries[0] == "退货政策是什么"
    return ([{"id": 1, "content": "7 天无理由退货。", "score": 0.9,
              "score_type": "rerank", "meta": {}, "query": queries[0]}],
            {"queries": queries, "degraded": []})


async def fake_expand(query, prompt=None, max_intents=None):
    return []   # 问题拆解走真实 LLM，离线冒烟不依赖


async def main():
    m_answer.get_gateway = lambda: FakeGateway()
    m_intent.get_gateway = lambda: FakeGateway()
    m_retrieve.search_multi = fake_search_multi
    m_retrieve.expand_query = fake_expand

    import json
    spec = json.loads(
        (Path(__file__).parent.parent.parent / "seed/workflows/customer_service.json")
        .read_text(encoding="utf-8"))

    events = [e async for e in Workflow(spec).run(
        {"query": "退货政策是什么", "history": [], "variables": {}})]
    seq = [(e.type, e.node_id) for e in events]

    # 分支：product → kb_1 → answer_rag；answer_direct 应被跳过
    assert ("node_start", "intent_1") in seq
    assert ("node_start", "kb_1") in seq
    assert ("node_start", "answer_rag") in seq
    assert ("node_start", "answer_direct") not in seq, "default 分支不应执行"

    # 检索结果通过模板注入到了回答节点的 system prompt（FakeGateway 里有断言）
    tokens = [e.data for e in events if e.type == "token"]
    assert tokens == ["退", "货", "政", "策", "…"], tokens

    end = [e for e in events if e.type == "workflow_end"][-1]
    assert end.data["status"] == "ok"

    # 节点输出摘要可从 node_end 事件拿到（下游处理中间信号的依据）
    kb_end = [e for e in events if e.type == "node_end" and e.node_id == "kb_1"][-1]
    assert "7 天无理由退货" in kb_end.data["context"]
    intent_end = [e for e in events
                  if e.type == "node_end" and e.node_id == "intent_1"][-1]
    assert intent_end.data["intent"] == "product"

    print("[PASS] 端到端链路测试通过（意图分支 / 检索注入 / 流式透传 / 跳过传播）")


asyncio.run(main())
