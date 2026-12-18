"""search_multi 离线冒烟：多意图独立 rerank / 跨意图去重 / 低分过滤 / 降级错误码。

不依赖数据库和 LLM：fake 连接池、fake embedding/rerank、fake BM25 索引。
"""
import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.rag import retrieve as m_retrieve   # noqa: E402

# 每个查询向量对应的向量路召回（id, content）；"[0.0]" 是原问题
_DATA = {
    "[0.0]": [(1, "原问题命中A"), (2, "原问题命中B")],
    "[1.0]": [(1, "意图A命中A"), (3, "意图A命中C")],
    "[2.0]": [(4, "意图B命中D"), (5, "意图B命中E")],
}


_fetches: list[tuple[str, tuple]] = []


class FakeConn:
    async def fetch(self, sql, *args):
        _fetches.append((sql, args))
        if "ANY($1::bigint[])" in sql:  # 文本路候选的向量复核
            return [{"id": i} for i in args[0]]
        rows = _DATA.get(args[0], []) if args else []
        return [{"id": i, "content": c, "meta": "{}"} for i, c in rows]


class FakePool:
    def acquire(self):
        return _Acquire()


class _Acquire:
    async def __aenter__(self):
        return FakeConn()

    async def __aexit__(self, *exc):
        return False


class FakeGateway:
    def __init__(self):
        self.rerank_queries = []

    async def embed(self, texts):
        return [[float(i)] for i, _ in enumerate(texts)]

    async def rerank(self, query, documents, top_n):
        self.rerank_queries.append(query)
        if query == "意图B":
            raise httpx.TimeoutException("rerank 超时")
        # 文档顺序即 RRF 顺序，分数依次递减
        return [(i, 0.9 - i * 0.5) for i in range(len(documents))][:top_n]


class FakeBM25:
    def search(self, query, limit):
        return []


async def fake_bm25(conn, kb):
    return FakeBM25()


async def fake_bm25_hit(conn, kb):
    class _Hit:
        def search(self, query, limit):
            return [{"id": 2, "content": "文本命中B", "meta": "{}"}]
    return _Hit()


async def run(bm25=None, **kwargs):
    m_retrieve.get_pool = lambda: _pool()
    m_retrieve.get_gateway = lambda: _gw
    m_retrieve._bm25_index = bm25 or fake_bm25
    return await m_retrieve.search_multi(
        ["原问题", "意图A", "意图B"], per_query_top_k=2, total_top_k=10,
        kb="support", **kwargs)


async def _pool():
    return FakePool()


_gw = FakeGateway()


async def main():
    global _gw
    # ---- 1. 多意图各自 rerank / 去重 / 降级错误码 ----
    _gw = FakeGateway()
    hits, info = await run(min_score=0.0)
    ids = [h["id"] for h in hits]
    assert ids.count(1) == 1, f"跨意图同块未去重: {ids}"
    assert set(ids) == {1, 2, 3, 4, 5}, ids
    # id=1 被原问题路和意图A路同时命中，保留更高的 rerank 分
    first = next(h for h in hits if h["id"] == 1)
    assert first["score"] == 0.9 and first["score_type"] == "rerank", first
    # rerank 块在前，意图B 降级块在后
    assert [h["score_type"] for h in hits[:3]] == ["rerank"] * 3, hits
    assert any(h["score_type"] == "rrf" for h in hits), hits
    # 每路 rerank 用各自的意图查询
    assert _gw.rerank_queries == ["原问题", "意图A", "意图B"], _gw.rerank_queries
    # 意图B 超时 → 降级写进 info，不影响其他路
    assert len(info["degraded"]) == 1, info
    assert info["degraded"][0]["error_code"] == m_retrieve.RERANK_TIMEOUT, info
    assert info["degraded"][0]["query"] == "意图B", info
    print("[PASS] 多意图独立 rerank / 跨意图去重 / 降级错误码")

    # ---- 2. 低分过滤（降级路无 rerank 分，不参与过滤）----
    _gw = FakeGateway()
    hits, _ = await run(min_score=0.5)
    rerank_hits = [h for h in hits if h["score_type"] == "rerank"]
    assert rerank_hits and all(h["score"] >= 0.5 for h in rerank_hits), rerank_hits
    assert not [h for h in rerank_hits if h["id"] == 3], "低分块应被过滤"
    assert [h for h in hits if h["score_type"] == "rrf"], "降级路应保留"
    print("[PASS] rerank 低分过滤（降级路不受影响）")

    # ---- 3. 向量相似度阈值下推到召回 SQL，并复核文本路候选 ----
    _fetches.clear()
    await run(min_score=0.0, use_rerank=False, vector_min_score=0.55,
              bm25=fake_bm25_hit)
    recall = [(s, a) for s, a in _fetches if "ORDER BY embedding <=>" in s]
    assert recall and all("<= $3::float8" in s for s, _ in recall), recall
    # 阈值在 Python 侧换算成距离（1 - 0.55），且显式 float8 防 PG 推断成 integer
    assert all(abs(a[-1] - 0.45) < 1e-9 for _, a in recall), recall
    review = [(s, a) for s, a in _fetches if "ANY($1::bigint[])" in s]
    assert review and all(abs(a[-1] - 0.45) < 1e-9 for _, a in review), review
    _fetches.clear()
    await run(min_score=0.0, use_rerank=False, bm25=fake_bm25_hit)
    assert all("$3" not in s for s, _ in _fetches if "ORDER BY embedding <=>" in s), _fetches
    assert not [s for s, _ in _fetches if "ANY($1::bigint[])" in s], _fetches
    print("[PASS] vector_min_score 下推到召回 SQL，并复核文本路候选（关闭时不拼参数）")

    # ---- 4. 总路数受 embedding 批量上限约束 ----
    _gw = FakeGateway()
    m_retrieve.get_pool = lambda: _pool()
    m_retrieve.get_gateway = lambda: _gw
    m_retrieve._bm25_index = fake_bm25
    _, info = await m_retrieve.search_multi(
        [f"查询{i}" for i in range(15)], per_query_top_k=2, total_top_k=10)
    assert len(info["queries"]) == m_retrieve.QUERY_EMBED_BATCH, info
    print("[PASS] 总路数截断到 embedding 批量上限")

    print("\n[PASS] search_multi 离线冒烟全部通过")


if __name__ == "__main__":
    asyncio.run(main())
