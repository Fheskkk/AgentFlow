"""流式压测：N 并发打 /api/chat，统计首 token 延迟与总耗时（P50 / P95）。

用法:
    python scripts/load_test.py --url http://localhost:8000/api/chat \
        --workflow knowledge_qa --query "退换货政策是什么？" -n 50
"""
import argparse
import asyncio
import time

import httpx


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(int(len(s) * p), len(s) - 1)]


async def one(client: httpx.AsyncClient, url: str, payload: dict,
              results: list[dict]) -> None:
    t0 = time.perf_counter()
    ttfb = None
    tokens = 0
    try:
        async with client.stream("POST", url, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.startswith("data: ") and '"type":"token"' in line:
                    if ttfb is None:
                        ttfb = time.perf_counter() - t0
                    tokens += 1
        results.append({"ttfb": ttfb or -1, "total": time.perf_counter() - t0,
                        "tokens": tokens, "error": None})
    except Exception as exc:
        results.append({"ttfb": ttfb or -1, "total": time.perf_counter() - t0,
                        "tokens": tokens, "error": str(exc)})


async def run(args) -> None:
    payload = {"workflow": args.workflow, "query": args.query}
    results: list[dict] = []
    async with httpx.AsyncClient(timeout=args.timeout) as client:
        await asyncio.gather(*[one(client, args.url, payload, results)
                               for _ in range(args.n)])

    ok = [r for r in results if not r["error"]]
    fail = [r for r in results if r["error"]]
    print(f"并发: {args.n}   成功: {len(ok)}   失败: {len(fail)}")
    for r in fail[:3]:
        print("  失败示例:", r["error"])
    ttfbs = [r["ttfb"] for r in ok if r["ttfb"] > 0]
    totals = [r["total"] for r in ok]
    if ttfbs:
        print(f"首 token 延迟   P50={pct(ttfbs, .5):.2f}s   P95={pct(ttfbs, .95):.2f}s")
    if totals:
        print(f"总耗时          P50={pct(totals, .5):.2f}s   "
              f"P95={pct(totals, .95):.2f}s   max={max(totals):.2f}s")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000/api/chat")
    p.add_argument("--workflow", default="knowledge_qa")
    p.add_argument("--query", default="退换货政策是什么？")
    p.add_argument("-n", type=int, default=50)
    p.add_argument("--timeout", type=float, default=120.0)
    asyncio.run(run(p.parse_args()))