"""混合检索：pgvector 向量召回 + BM25 / pg_trgm 词面召回 → 加权 RRF → rerank。

rerank 失败自动退化为 RRF 排序，不阻断主流程；降级原因带错误码写回
kb_search 输出（落 run_events，对外不下发）。
两路权重（vector_weight / text_weight）与引用上限（top_k）由 settings 给全局默认，
search()/search_multi()/kb_search 节点参数逐次覆盖；默认 1.0/1.0 = 各路等权。

两条检索路径：
- search()：单查询（可选 extra_queries 变体）统一 RRF，只用原问题 rerank 一次；
- search_multi()：问题 + 拆解出的独立检索意图，每个意图各自混合召回、各自 rerank、
  各取前 N，最后按块 id 去重汇总（kb_search 节点的默认路径）。

query 拆解（expand_query）把口语问题拆成若干独立检索意图，每个意图走一路检索，
解决单一改写变体覆盖不到复合问题多个维度的问题；拆解失败静默降级为原问题。
"""
import asyncio
import json
import logging
import math
import re
from collections import Counter
from typing import Any

import httpx

from app.config import settings
from app.db.pool import get_pool
from app.llm.gateway import get_gateway

logger = logging.getLogger(__name__)

VECTOR_CANDIDATES = 20
TEXT_CANDIDATES = 20
RRF_K = 60
RERANK_INPUT_MAX = 25   # 每路融合后送入 rerank 的候选上限（防输入膨胀拖慢延迟）
QUERY_EMBED_BATCH = max(1, int(settings.embedding_batch_size))  # 单次 embedding 请求条数上限；原问题 + 意图总路数受此约束

# rerank 降级错误码：写进 kb_search 输出 → node_end → run_events，对外 SSE 不下发
RERANK_TIMEOUT = "RERANK_TIMEOUT"
RERANK_NETWORK = "RERANK_NETWORK"
RERANK_HTTP_4XX = "RERANK_HTTP_4XX"
RERANK_HTTP_5XX = "RERANK_HTTP_5XX"
RERANK_BAD_RESPONSE = "RERANK_BAD_RESPONSE"

_READY_FILTER = "document_id IN (SELECT id FROM kb_documents WHERE status = 'ready')"

_KB_NAME_RE = re.compile(r"^[\w-]{1,64}$")  # kb 名白名单（防注入，支持字母/中文/数字/下划线/连字符）

_EXPAND_PROMPT = (
    "你是检索意图拆解器。把用户问题拆成若干条相互独立的检索意图，"
    "每条对应问题的一个不同维度（如对象、条件、步骤、原因、约束等），"
    "用常见书面术语改写成适合向量检索的短语；不要只是同义改写，"
    "不要重复，不要改变原意，不要编造具体信息。\n"
    "问题：{query}\n"
    "最多输出 {max_intents} 条；能拆几条就拆几条，不要凑数。\n"
    '只输出 JSON：{"variants": ["意图1", "意图2"]}'
)


def _classify_rerank_error(exc: Exception) -> str:
    """把 rerank 异常归类为稳定错误码，供 run_events 排查与告警。"""
    if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
        return RERANK_TIMEOUT
    if isinstance(exc, httpx.HTTPStatusError):
        return (RERANK_HTTP_4XX if 400 <= exc.response.status_code < 500
                else RERANK_HTTP_5XX)
    if isinstance(exc, httpx.RequestError):
        return RERANK_NETWORK
    return RERANK_BAD_RESPONSE


async def expand_query(query: str, prompt: str | None = None,
                       max_intents: int | None = None,
                       model: str | None = None) -> list[str]:
    """把问题拆成独立检索意图（一次非流式调用）。失败降级为空列表。

    prompt：节点级自定义拆解提示词（kb_search 节点 config.expand_prompt）；
    未提供时使用配置 RAG_EXPAND_PROMPT 或内置通用提示词。
    支持 {query} 与 {max_intents} 占位符；缺 {query} 时自动在末尾补一行，
    缺 {max_intents} 时自动补一句上限说明。提示词需输出 {"variants": [...]} JSON。
    """
    limit = max(1, int(max_intents if max_intents is not None
                      else settings.rag_expand_max_intents))
    tmpl = ((prompt or "").strip() or settings.rag_expand_prompt.strip()
            or _EXPAND_PROMPT)
    text = tmpl.replace("{query}", query).replace("{max_intents}", str(limit))
    if "{query}" not in tmpl:
        text += f"\n问题：{query}"
    if "{max_intents}" not in tmpl:
        text += f"\n最多输出 {limit} 条检索意图，不要凑数。"
    try:
        gateway = get_gateway()
        data = await gateway.chat_json(
            model, [{"role": "user", "content": text}])
        variants = data.get("variants")
        if not isinstance(variants, list):  # 模型偶尔返回字符串，按失败降级
            raise ValueError(f"variants 不是数组: {type(variants).__name__}")
        out = []
        for v in variants:
            v = str(v).strip()
            if v and v != query and v not in out:
                out.append(v)
            if len(out) >= limit:
                break
        return out
    except Exception:
        logger.warning("query 拆解失败，降级用原查询", exc_info=True)
        return []


def _to_vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(map(str, vec)) + "]"


async def _filter_by_vector(conn, rows: list[dict], qvec: list[float],
                            min_score: float) -> list[dict]:
    """按向量相似度复核文本路召回：BM25 容易被高频词带偏，只匹配少量字面词的块
    向量相似度低，统一用同一个阈值筛掉，让阈值对整条候选集生效。
    """
    if not rows:
        return rows
    keep_rows = await conn.fetch(
        "SELECT id FROM kb_chunks WHERE id = ANY($1::bigint[]) "
        "AND embedding <=> $2 <= $3::float8",
        [r["id"] for r in rows], _to_vector_literal(qvec), 1.0 - min_score)
    keep = {r["id"] for r in keep_rows}
    return [r for r in rows if r["id"] in keep]


# ---------------- BM25 词面路（纯 Python，无新依赖） ----------------
# 中文按字符 bigram 切，英文/数字按词切；BM25 只看字面/术语/数字，
# 语义和同义词仍由向量路负责。索引按 kb 缓存在进程内，用 (块数, max(id))
# 做版本号，灌库/删块后下次检索自动重建（seeder 在别的进程写也能感知）。
_CJK_RE = re.compile(r"[一-鿿]+")
_WORD_RE = re.compile(r"[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*")
_bm25_cache: dict[str, tuple[tuple[int, int], "_BM25Index"]] = {}
_bm25_lock = asyncio.Lock()


def _tokenize(text: str) -> list[str]:
    t = (text or "").lower()
    toks = _WORD_RE.findall(t)
    for seg in _CJK_RE.findall(t):
        if len(seg) == 1:
            toks.append(seg)
        else:
            toks.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return toks


class _BM25Index:
    """BM25Okapi；只依赖标准库，适合 1k~10w 量级的块。"""

    def __init__(self, docs: list[tuple[int, str, dict]]):
        self.ids = [d[0] for d in docs]
        self.contents = [d[1] for d in docs]
        self.metas = [d[2] for d in docs]
        self.tokens = [_tokenize(c) for c in self.contents]
        self.doc_len = [len(t) for t in self.tokens]
        self.avgdl = (sum(self.doc_len) / len(self.doc_len)) if docs else 0.0
        self.tf = [Counter(t) for t in self.tokens]
        df: Counter[str] = Counter()
        for t in self.tokens:
            df.update(set(t))
        n = len(docs)
        self.idf = {term: math.log(1 + (n - freq + 0.5) / (freq + 0.5))
                    for term, freq in df.items()}
        self.k1, self.b = 1.5, 0.75

    def search(self, query: str, limit: int) -> list[dict]:
        q = _tokenize(query)
        if not q or not self.ids:
            return []
        scored: list[tuple[float, int]] = []
        for i, tf in enumerate(self.tf):
            dl = self.doc_len[i] or 1
            score = 0.0
            for term in q:
                freq = tf.get(term)
                idf = self.idf.get(term)
                if not freq or idf is None:
                    continue
                score += idf * freq * (self.k1 + 1) / (
                    freq + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1.0)))
            if score > 0:
                scored.append((score, i))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"id": self.ids[i], "content": self.contents[i],
                 "meta": self.metas[i]} for _, i in scored[:limit]]


async def _bm25_index(conn, kb: str | None) -> _BM25Index:
    key = kb or "*"
    if kb is None:
        ver = await conn.fetchrow(
            f"SELECT count(*) AS n, coalesce(max(c.id),0) AS m "
            f"FROM kb_chunks c WHERE {_READY_FILTER}")
    else:
        ver = await conn.fetchrow(
            "SELECT count(*) AS n, coalesce(max(c.id),0) AS m "
            "FROM kb_chunks c JOIN kb_documents d ON d.id=c.document_id "
            "WHERE d.kb=$1 AND d.status='ready'", kb)
    version = (int(ver["n"]), int(ver["m"]))
    async with _bm25_lock:
        cached = _bm25_cache.get(key)
        if cached and cached[0] == version:
            return cached[1]
        if kb is None:
            rows = await conn.fetch(
                f"SELECT c.id, c.content, c.meta FROM kb_chunks c "
                f"WHERE {_READY_FILTER} ORDER BY c.id")
        else:
            rows = await conn.fetch(
                "SELECT c.id, c.content, c.meta FROM kb_chunks c "
                "JOIN kb_documents d ON d.id=c.document_id "
                "WHERE d.kb=$1 AND d.status='ready' ORDER BY c.id", kb)
        docs: list[tuple[int, str, dict]] = []
        for r in rows:
            meta = r["meta"]
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except json.JSONDecodeError:
                    meta = {}
            docs.append((r["id"], r["content"], meta or {}))
        index = await asyncio.to_thread(_BM25Index, docs)
        _bm25_cache[key] = (version, index)
        logger.info("BM25 索引重建: kb=%s docs=%d", key, len(docs))
        return index


async def search(query: str, top_k: int | None = None, use_rerank: bool = True,
                 kb: str | None = None, extra_queries: list[str] | None = None,
                 vector_weight: float | None = None,
                 text_weight: float | None = None,
                 vector_min_score: float | None = None) -> list[dict[str, Any]]:
    """kb=None 检索全部知识库；指定 kb 只检索该库。

    extra_queries：改写扩展的检索变体——向量路每个变体各召一轮（治语义鸿沟），
    词面路（默认 BM25，可设 settings.text_route=trgm 使用 pg_trgm）只用原问题；
    RRF 按各路排名融合，rerank 仍用原问题判相关度。

    top_k / vector_weight / text_weight：None 时取 settings 全局默认。
    加权 RRF：每条向量路贡献 vector_weight/(RRF_K+rank+1)，词面路贡献
    text_weight/(RRF_K+rank+1)；两权重相等即原等权行为（相对值，不归一）。

    vector_min_score：向量路余弦相似度下限（None/0=关）。在 SQL 召回阶段过滤，
    只作用于向量路；BM25 字面命中不受影响，仍可兜底。阈值依赖 embedding 分布，
    按知识库实测标定。
    """
    top_k = settings.rag_top_k if top_k is None else top_k
    w_vec = settings.rag_vector_weight if vector_weight is None else vector_weight
    w_txt = settings.rag_text_weight if text_weight is None else text_weight
    if vector_min_score is None:
        vector_min_score = settings.rag_vector_min_score
    pool = await get_pool()
    gateway = get_gateway()

    queries = [query] + list(extra_queries or [])
    qvecs = await gateway.embed(queries)  # 一次批量（≤10 上限，3 条足够）
    if kb is not None:
        if not _KB_NAME_RE.match(kb):
            raise ValueError(f"非法的知识库名: {kb!r}")
        kb_filter = ("AND document_id IN (SELECT id FROM kb_documents "
                     f"WHERE kb = '{kb}' AND status = 'ready')")
    else:
        kb_filter = ""

    # 向量路相似度下限：pgvector <=> 是余弦距离，阈值在 Python 侧换算。
    # 不要写成 SQL 里的 `1 - $3`：PG 会把未知类型 $3 推断成 integer，
    # asyncpg 按整型编码 0.55 得到 0，阈值静默变成 1（等于放行全部）。
    use_vec_filter = vector_min_score is not None and vector_min_score > 0
    vec_filter = ("AND embedding <=> $1 <= $3::float8"
                  if use_vec_filter else "")
    vec_extra = (1.0 - vector_min_score,) if use_vec_filter else ()
    async with pool.acquire() as conn:  # 临时取连接，用完即还
        vec_rows_list = [
            await conn.fetch(
                f"""SELECT id, content, meta FROM kb_chunks
                    WHERE embedding IS NOT NULL AND {_READY_FILTER} {kb_filter} {vec_filter}
                    ORDER BY embedding <=> $1 LIMIT $2""",
                _to_vector_literal(qvec), VECTOR_CANDIDATES, *vec_extra)
            for qvec in qvecs]
        if settings.text_route.lower() == "trgm":
            text_rows = await conn.fetch(
                f"""SELECT id, content, meta FROM kb_chunks
                    WHERE similarity(content, $1) > 0.1 AND {_READY_FILTER} {kb_filter}
                    ORDER BY similarity(content, $1) DESC LIMIT $2""",
                query, TEXT_CANDIDATES)
        else:
            index = await _bm25_index(conn, kb)
            text_rows = index.search(query, TEXT_CANDIDATES)
        if use_vec_filter:
            text_rows = await _filter_by_vector(conn, text_rows, qvecs[0],
                                                vector_min_score)

    # RRF 融合全部召回路（原问题向量路 + 各变体向量路 + 原问题词面路），按路来源加权
    scores: dict[int, float] = {}
    metas: dict[int, dict] = {}
    contents: dict[int, str] = {}
    for ranking, weight in ([(r, w_vec) for r in vec_rows_list] + [(text_rows, w_txt)]):
        for rank, row in enumerate(ranking):
            cid = row["id"]
            contents[cid] = row["content"]
            metas[cid] = (json.loads(row["meta"]) if isinstance(row["meta"], str)
                          else (row["meta"] or {}))
            scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + rank + 1)

    candidates = sorted(scores, key=scores.get, reverse=True)  # type: ignore[arg-type]
    if not candidates:
        return []

    if use_rerank:
        head = candidates[:max(RERANK_INPUT_MAX, top_k)]  # top_k 超过默认闸时需全量进精排，否则返回不足
        docs = [contents[cid] for cid in head]
        try:
            order = await gateway.rerank(query, docs, top_n=top_k)
            return [{"content": docs[i], "score": scores[candidates[i]],
                 "meta": metas[candidates[i]]} for i, _ in order]
        except Exception:
            logger.warning("rerank 失败，退化为 RRF 排序", exc_info=True)

    return [{"content": contents[cid], "score": scores[cid],
                 "meta": metas.get(cid, {})} for cid in candidates[:top_k]]


async def search_multi(queries: list[str], per_query_top_k: int | None = None,
                       total_top_k: int | None = None,
                       use_rerank: bool = True, kb: str | None = None,
                       min_score: float | None = None,
                       vector_weight: float | None = None,
                       text_weight: float | None = None,
                       rerank_concurrency: int | None = None,
                       vector_min_score: float | None = None
                       ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """多意图检索：每个查询独立混合召回 + 独立 rerank + 各取前 N，按块 id 去重汇总。

    与 search() 的区别：search() 把所有查询统一 RRF、只用原问题 rerank 一次；
    这里每个意图用自己的查询做 rerank，覆盖复合问题的多个维度。
    queries 第一个应是原问题，其余为 expand_query 拆出的意图（总路数受 embedding 批量上限约束）。

    vector_min_score：向量路余弦相似度下限（None/0=关），在 SQL 召回阶段过滤，
    只作用于向量路，BM25 字面命中不受影响；阈值依赖 embedding 分布，按库实测标定。

    返回 (hits, info)：
    - hits：[{id, content, score, score_type, meta, query}]，score 降序；
      score_type="rerank" 时 score 为 rerank 相关度，="rrf" 时为该路降级后的 RRF 分；
    - info：{"queries": [...], "degraded": [{query, error_code, error}]}。
    """
    total_top_k = settings.rag_top_k if total_top_k is None else int(total_top_k)
    min_score = (settings.rag_rerank_min_score if min_score is None
                 else float(min_score))
    w_vec = settings.rag_vector_weight if vector_weight is None else vector_weight
    w_txt = settings.rag_text_weight if text_weight is None else text_weight
    req_conc = (settings.llm_rerank_request_concurrency
                if rerank_concurrency is None else int(rerank_concurrency))
    if vector_min_score is None:
        vector_min_score = settings.rag_vector_min_score

    # 去重保序；总路数受 embedding 批量上限约束
    queries = list(dict.fromkeys(
        q.strip() for q in queries if q and q.strip()))[:QUERY_EMBED_BATCH]
    if not queries:
        return [], {"queries": [], "degraded": []}
    # 单查询（未拆解）时每路额度 = 总上限，保持单查询的 top_k 语义
    if per_query_top_k is None:
        per_query_top_k = (settings.rag_per_intent_top_k if len(queries) > 1
                           else total_top_k)
    else:
        per_query_top_k = int(per_query_top_k)

    pool = await get_pool()
    gateway = get_gateway()
    qvecs: list[list[float]] = []
    for i in range(0, len(queries), QUERY_EMBED_BATCH):
        qvecs.extend(await gateway.embed(queries[i:i + QUERY_EMBED_BATCH]))

    if kb is not None:
        if not _KB_NAME_RE.match(kb):
            raise ValueError(f"非法的知识库名: {kb!r}")
        kb_filter = ("AND document_id IN (SELECT id FROM kb_documents "
                     f"WHERE kb = '{kb}' AND status = 'ready')")
    else:
        kb_filter = ""

    # 向量路相似度下限：pgvector <=> 是余弦距离，阈值在 Python 侧换算
    # （SQL 里 `1 - $3` 会把 $3 推断成 integer，0.55 编码成 0，阈值失效）。
    use_vec_filter = vector_min_score is not None and vector_min_score > 0
    vec_filter = ("AND embedding <=> $1 <= $3::float8"
                  if use_vec_filter else "")
    vec_extra = (1.0 - vector_min_score,) if use_vec_filter else ()
    items: list[dict[str, Any]] = []
    async with pool.acquire() as conn:  # 临时取连接，用完即还；SQL 顺序执行
        bm25 = None
        if settings.text_route.lower() != "trgm":
            bm25 = await _bm25_index(conn, kb)  # 索引按 kb 缓存，循环内复用
        for query, qvec in zip(queries, qvecs):
            vec_rows = await conn.fetch(
                f"""SELECT id, content, meta FROM kb_chunks
                    WHERE embedding IS NOT NULL AND {_READY_FILTER} {kb_filter} {vec_filter}
                    ORDER BY embedding <=> $1 LIMIT $2""",
                _to_vector_literal(qvec), VECTOR_CANDIDATES, *vec_extra)
            if bm25 is not None:
                text_rows = bm25.search(query, TEXT_CANDIDATES)
            else:
                text_rows = await conn.fetch(
                    f"""SELECT id, content, meta FROM kb_chunks
                        WHERE similarity(content, $1) > 0.1 AND {_READY_FILTER} {kb_filter}
                        ORDER BY similarity(content, $1) DESC LIMIT $2""",
                    query, TEXT_CANDIDATES)
            if use_vec_filter:
                text_rows = await _filter_by_vector(conn, text_rows, qvec,
                                                    vector_min_score)
            scores: dict[int, float] = {}
            contents: dict[int, str] = {}
            metas: dict[int, dict] = {}
            for ranking, weight in ((vec_rows, w_vec), (text_rows, w_txt)):
                for rank, row in enumerate(ranking):
                    cid = row["id"]
                    contents[cid] = row["content"]
                    metas[cid] = (json.loads(row["meta"]) if isinstance(row["meta"], str)
                                  else (row["meta"] or {}))
                    scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + rank + 1)
            candidates = sorted(scores, key=scores.get, reverse=True)[:RERANK_INPUT_MAX]
            items.append({"query": query, "candidates": candidates,
                          "contents": contents, "metas": metas, "scores": scores})

    degraded: list[dict[str, str]] = []
    sem = asyncio.Semaphore(max(1, req_conc))  # 单请求内限并发，防一个请求垄断全局闸门

    async def _rank(item: dict[str, Any]) -> list[tuple[int, float, str]]:
        cands: list[int] = item["candidates"]
        if not cands:
            return []
        if not use_rerank:
            return [(cid, item["scores"][cid], "rrf")
                    for cid in cands[:per_query_top_k]]
        docs = [item["contents"][cid] for cid in cands]
        async with sem:
            try:
                ranked = await gateway.rerank(item["query"], docs, top_n=len(docs))
            except Exception as exc:
                code = _classify_rerank_error(exc)
                logger.warning("rerank 失败（%s），该路降级 RRF: query_len=%d err=%s",
                               code, len(item["query"]), exc)
                degraded.append({"query": item["query"], "error_code": code,
                                 "error": f"{type(exc).__name__}: {exc}"})
                return [(cid, item["scores"][cid], "rrf")
                        for cid in cands[:per_query_top_k]]
        if not ranked:  # 上游返回空结果，同样按降级处理
            degraded.append({"query": item["query"],
                             "error_code": RERANK_BAD_RESPONSE,
                             "error": "rerank 返回空结果"})
            return [(cid, item["scores"][cid], "rrf")
                    for cid in cands[:per_query_top_k]]
        out: list[tuple[int, float, str]] = []
        for idx, score in ranked:
            if not 0 <= idx < len(cands):
                continue
            cid = cands[idx]
            if score is not None and min_score > 0 and score < min_score:
                continue
            out.append((cid, item["scores"][cid] if score is None else score,
                        "rerank" if score is not None else "rrf"))
            if len(out) >= per_query_top_k:
                break
        return out

    per_item = await asyncio.gather(*[_rank(it) for it in items])

    merged: dict[int, dict[str, Any]] = {}
    for item, ranked in zip(items, per_item):
        for cid, score, score_type in ranked:
            hit = {"id": cid, "content": item["contents"][cid],
                   "score": score, "score_type": score_type,
                   "meta": item["metas"].get(cid, {}), "query": item["query"]}
            prev = merged.get(cid)
            if prev is None:
                merged[cid] = hit
            else:  # 多意图命中同一块：rerank 分优先，同类取高分
                better = ((score_type == "rerank" and prev["score_type"] != "rerank")
                          or (score_type == prev["score_type"] and score > prev["score"]))
                if better:
                    merged[cid] = hit

    # rerank 分与 RRF 分不可比：rerank 块排前，降级块排后
    hits = sorted(merged.values(),
                  key=lambda h: (h["score_type"] == "rerank", h["score"]),
                  reverse=True)
    if total_top_k > 0:
        hits = hits[:total_top_k]
    return hits, {"queries": queries, "degraded": degraded}
