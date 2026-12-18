"""LLM 统一网关：OpenAI 兼容接口 + 并发闸门 + 429/超时重试。

所有节点只经由此模块访问模型；更换模型服务商只需修改配置里的 LLM_BASE_URL / 模型名。
- Semaphore 限制同时在途调用（含流式全程），保护上游配额，防 429 雪崩
- 流式调用只在拿到首个 token 前重试（避免重复输出）
- rerank 可选：未配置时调用会抛错，由检索层自动降级为 RRF 排序
- 决策模型可选：支持普通 LLM 与 TypeSafe System One 两种后端（节点层选择）
"""
import asyncio
import json
import logging
import random
from typing import AsyncIterator

import httpx
from openai import (APIConnectionError, APITimeoutError, AsyncOpenAI,
                    InternalServerError, RateLimitError)

from app.config import settings

logger = logging.getLogger(__name__)

_RETRYABLE = (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)


class LLMGateway:
    def __init__(self, settings_obj=None):
        self._s = settings_obj or settings
        if not self._s.effective_llm_api_key:
            logger.warning("LLM_API_KEY 未配置，LLM 调用将会失败")
        self._client = AsyncOpenAI(
            api_key=self._s.effective_llm_api_key or "unset",
            base_url=self._s.llm_base_url,
            timeout=self._s.llm_timeout,
            max_retries=0,  # 重试策略自己控制
        )
        self._embed_client = AsyncOpenAI(
            api_key=self._s.effective_embedding_api_key or "unset",
            base_url=self._s.effective_embedding_base_url,
            timeout=self._s.llm_timeout,
            max_retries=0,
        )
        self._sem = asyncio.Semaphore(self._s.llm_max_concurrency)
        # rerank 独立闸门：多意图检索会并发多次 rerank，不能挤占流式回答的槽位
        self._rerank_sem = asyncio.Semaphore(self._s.llm_rerank_concurrency)

    # ---------------- chat ----------------

    async def chat_stream(self, model: str | None, messages: list[dict],
                          temperature: float = 0.7,
                          enable_thinking: bool | None = None) -> AsyncIterator[str]:
        """流式对话。注意：拿到首个 token 后不再重试。

        enable_thinking：可选的模型思考模式开关（部分模型支持）。
        None = 不传，沿用模型默认；False = 关闭思考；True = 开启思考。
        """
        model = model or self._s.llm_answer_model
        extra = ({"extra_body": {"enable_thinking": enable_thinking}}
                 if enable_thinking is not None else {})
        async with self._sem:  # 信号量持有整个流期间（流本身占上游并发额度）
            stream = await self._with_retry(lambda: self._client.chat.completions.create(
                model=model, messages=messages, stream=True, temperature=temperature,
                **extra))
            async for chunk in stream:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content

    async def chat_json(self, model: str | None, messages: list[dict],
                        temperature: float = 0.0,
                        enable_thinking: bool | None = None,
                        schema: dict | None = None) -> dict:
        """非流式结构化输出（分类、抽取、决策等短输出节点用）。

        schema：可选 JSON Schema。传入时走 response_format=json_schema（严格约束
        字段与类型，需模型支持）；不传则用 json_object（只保证是合法 JSON 对象）。
        """
        model = model or self._s.llm_intent_model
        extra = ({"extra_body": {"enable_thinking": enable_thinking}}
                 if enable_thinking is not None else {})
        if schema:
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": "output", "strict": True, "schema": schema},
            }
        else:
            response_format = {"type": "json_object"}

        async def _call() -> dict:
            async with self._sem:
                resp = await self._client.chat.completions.create(
                    model=model, messages=messages, temperature=temperature,
                    response_format=response_format, **extra)
            return json.loads(resp.choices[0].message.content or "{}")

        return await self._with_retry(_call)

    # ---------------- embedding / rerank ----------------

    async def embed(self, texts: list[str]) -> list[list[float]]:
        kwargs: dict = {"model": self._s.embedding_model, "input": texts}
        if self._s.embedding_send_dimensions:
            kwargs["dimensions"] = self._s.embedding_dimensions

        async def _call():
            async with self._sem:
                resp = await self._embed_client.embeddings.create(**kwargs)
            return [d.embedding for d in resp.data]
        return await self._with_retry(_call)

    def _rerank_payload(self, query: str, documents: list[str], top_n: int) -> dict:
        protocol = (self._s.rerank_protocol or "standard").lower()
        if protocol == "dashscope":
            return {
                "model": self._s.rerank_model,
                "input": {"query": query, "documents": documents},
                "parameters": {"return_documents": False, "top_n": top_n},
            }
        return {"model": self._s.rerank_model, "query": query,
                "documents": documents, "top_n": top_n}

    async def rerank(self, query: str, documents: list[str],
                     top_n: int) -> list[tuple[int, float | None]]:
        """返回 [(文档下标, 相关度分数)]，按相关性降序；上游未给分数时该位为 None。

        专用短超时且**不走重试**：精排是增益项，慢或失败时由调用方降级 RRF 排序。
        支持标准 /rerank JSON 接口与 DashScope 原生 rerank 协议（见 RERANK_PROTOCOL）。
        """
        if not self._s.rerank_enabled:
            raise RuntimeError("未启用 rerank（需配置 RERANK_API_URL 与 RERANK_MODEL）")
        payload = self._rerank_payload(query, documents, top_n)
        headers = {"Authorization": f"Bearer {self._s.effective_rerank_api_key}"}

        async with self._rerank_sem:
            async with httpx.AsyncClient(timeout=self._s.llm_rerank_timeout) as client:
                resp = await client.post(self._s.rerank_api_url,
                                         json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()

        results = None
        if isinstance(data, dict):
            out = data.get("output")
            if isinstance(out, dict) and isinstance(out.get("results"), list):
                results = out["results"]
            elif isinstance(data.get("results"), list):
                results = data["results"]
            elif isinstance(data.get("data"), list):
                results = data["data"]
        if not isinstance(results, list):
            raise ValueError(f"rerank 响应缺少 results: {str(data)[:200]}")
        parsed: list[tuple[int, float | None]] = []
        for item in results:
            if not isinstance(item, dict) or item.get("index") is None:
                continue
            raw_score = item.get("relevance_score", item.get("score"))
            parsed.append((int(item["index"]),
                           float(raw_score) if raw_score is not None else None))
        return parsed

    # ---------------- 决策模型（TypeSafe System One 可选后端）----------------

    async def decision(self, state, questions: dict,
                       model: str | None = None) -> dict:
        """调用 TypeSafe System One 兼容决策模型，返回结构化判定。

        这不是 OpenAI 聊天接口，需在配置中提供完整的 DECISION_API_URL
        （形如 https://<workspace>.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/systemone）。
        仅同步调用，不支持流式。
        """
        url = self._s.decision_api_url
        if not url:
            raise RuntimeError("DECISION_API_URL 未配置（使用 decision 节点 systemone 后端时需要）")
        if not isinstance(questions, dict) or not questions:
            raise ValueError("决策模型需要非空的 questions 对象（按问题 ID 组织）")

        payload = {"model": model or self._s.decision_model,
                   "state": state, "questions": questions}
        headers = {"Authorization": f"Bearer {self._s.effective_decision_api_key}"}

        async def _call() -> dict:
            async with self._sem:
                async with httpx.AsyncClient(timeout=self._s.decision_timeout) as client:
                    resp = await client.post(url, json=payload, headers=headers)
                    resp.raise_for_status()
                    return resp.json()

        return await self._with_retry(_call)

    # ---------------- 重试 ----------------

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        if isinstance(exc, _RETRYABLE):
            return True
        if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in (429, 500, 502, 503, 504)
        return False

    async def _with_retry(self, fn):
        last_exc: Exception | None = None
        for attempt in range(self._s.llm_max_retries + 1):
            try:
                return await fn()
            except Exception as exc:
                if not self._is_retryable(exc):
                    raise
                last_exc = exc
                if attempt == self._s.llm_max_retries:
                    break
                delay = min(2 ** attempt, 8) + random.random()
                logger.warning("LLM 调用失败(第 %d 次): %s，%.1fs 后重试",
                               attempt + 1, exc, delay)
                await asyncio.sleep(delay)
        raise last_exc


_gateway: LLMGateway | None = None


def get_gateway() -> LLMGateway:
    global _gateway
    if _gateway is None:
        _gateway = LLMGateway()
    return _gateway