"""知识库检索节点：问题拆解 → 每意图独立混合召回 + rerank → 按块去重汇总。

config 示例：
  {"kb": "support",              # 知识库名；省略则检索全部知识库
   "query": "{{input.query}}",
   "top_k": 5,                    # 最终送入回答模型的块数上限
   "query_expand": true,          # 是否先用 LLM 拆解检索意图
   "intents_max": 5,
   "per_intent_top_k": 3,
   "rerank": true,                # 省略时：配置了 RERANK_* 则启用，否则关闭
   "rerank_min_score": 0.1,
   "vector_min_score": 0.0,
   "expand_prompt": "……"}          # 可选：节点级自定义意图拆解提示词
"""
from app.config import settings
from app.core.context import RunContext
from app.core.registry import register


@register("kb_search")
async def kb_search(node: dict, ctx: RunContext):
    from app.rag.retrieve import expand_query, search_multi  # 局部导入，避免循环依赖
    cfg = node.get("config", {})
    query = str(ctx.resolve(cfg.get("query", "{{input.query}}")))

    intents: list[str] = []
    if cfg.get("query_expand", True):
        expand_kwargs = {"prompt": cfg.get("expand_prompt"),
                         "max_intents": cfg.get("intents_max")}
        if cfg.get("expand_model"):
            expand_kwargs["model"] = cfg["expand_model"]
        intents = await expand_query(query, **expand_kwargs)
    queries = [query, *intents]

    rerank = cfg.get("rerank")
    use_rerank = bool(settings.rerank_enabled if rerank is None else rerank)

    hits, info = await search_multi(
        queries,
        per_query_top_k=cfg.get("per_intent_top_k"),
        total_top_k=cfg.get("top_k"),
        use_rerank=use_rerank,
        kb=cfg.get("kb"),
        min_score=cfg.get("rerank_min_score"),
        vector_weight=cfg.get("vector_weight"),
        text_weight=cfg.get("text_weight"),
        vector_min_score=cfg.get("vector_min_score", settings.rag_vector_min_score))

    # 不编号：模型容易把 [1]/[2] 当成引用标记写进回答；用分隔线保持块边界即可
    context = "\n\n---\n\n".join(h["content"] for h in hits)
    ctx.set_output(node["id"], {
        "context": context, "hits": hits, "query_variants": queries,
        # 降级信息随 node_end 落 run_events，对外事件流已过滤，不下发调用方
        "retrieval": {"queries": info["queries"], "degraded": info["degraded"]},
    })