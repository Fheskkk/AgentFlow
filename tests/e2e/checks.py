#!/usr/bin/env python3
"""共享断言层：server.py（前端触发）与 runner.py（批量执行）共用，保证同一口径。

输入是一次运行的「请求 + 带时间戳的完整事件流」，输出结构化报告。
契约依据 docs/API.md：先路由后渲染 / 流式证据 / answer 形状。
"""
from __future__ import annotations

import json


def build_report(request: dict, timed_events: list[dict], expect: dict | None) -> dict:
    """timed_events: [{"at_ms": float, "event": {"type": ..., ...}}, ...]（已按到达顺序）

    expect 为用例 JSON 的 expect 段，可空。返回 {stats, checks, passed, answer}。
    """
    expect = expect or {}
    events = [e["event"] for e in timed_events]
    types = [e.get("type") for e in events]

    end = next((e.get("data") or {} for e in events if e.get("type") == "workflow_end"), {})
    ans = end.get("answer") or {}
    tokens = [e for e in events if e.get("type") == "token"]
    tokens_timed = [e for e in timed_events if e["event"].get("type") == "token"]
    sentences = [e for e in events if e.get("type") == "sentence"]
    node_errors = [e for e in events if e.get("type") == "node_error"]

    typed_idx = [i for i, e in enumerate(events)
                 if e.get("type") == "node_start" and (e.get("data") or {}).get("type")]
    got_type = events[typed_idx[0]]["data"]["type"] if typed_idx else None
    first_token_idx = types.index("token") if "token" in types else None

    stats = {
        "answer_type": got_type,
        "tokens": len(tokens),
        "sentences": len(sentences),
        "total_ms": round(timed_events[-1]["at_ms"]) if timed_events else None,
        "first_token_ms": round(tokens_timed[0]["at_ms"]) if tokens_timed else None,
        # 逐事件到达时间轴（ms），流式证据的量化呈现
        "timeline": [{"type": e["event"].get("type"), "at_ms": round(e["at_ms"])}
                     for e in timed_events],
    }

    def _check(name: str, passed: bool, detail: str = "") -> dict:
        return {"name": name, "passed": bool(passed), "detail": detail}

    leaked_keys = [sorted(k for k in e if k not in ("type", "data", "ts"))
                   for e in events]
    leaked_keys = [k for k in leaked_keys if k]
    checks = [
        _check("对外帧仅含 type/data/ts（ID 在响应头）", not leaked_keys,
               "" if not leaked_keys else f"泄漏: {leaked_keys[:2]}"),
        _check("workflow_end 到达", bool(end),
               "" if end else "流中断：未收到 workflow_end"),
        _check("status == ok", end.get("status") == "ok",
               f"status={end.get('status')}" + (f"，error={end.get('error')}" if end.get("error") else "")),
        _check("无 node_error", not node_errors,
               "" if not node_errors else json.dumps(node_errors[0].get("data"), ensure_ascii=False)[:200]),
        _check("chatId 返回（续聊用）", bool(end.get("chatId")),
               f"chatId={end.get('chatId')}"),
    ]

    want_type = expect.get("answer_type")
    if want_type:
        checks.append(_check(f"answer_type == {want_type}", got_type == want_type,
                             f"实际 {got_type}"))
    if typed_idx and first_token_idx is not None:
        checks.append(_check("answer_type 先于内容（先路由后渲染）",
                             typed_idx[0] < first_token_idx,
                             f"node_start@{typed_idx[0]} token@{first_token_idx}"))

    if want_type == "chat":
        min_tokens = expect.get("min_tokens", 1)
        checks.append(_check(f"token 流 >= {min_tokens}（流式证据）",
                             len(tokens) >= min_tokens, f"实际 {len(tokens)} 个"))
        fields = expect.get("answer_fields", ["content"])
    elif want_type:
        if expect.get("no_tokens", True):
            checks.append(_check("无 token（非流式回答）", not tokens,
                                 f"实际 {len(tokens)} 个"))
        fields = expect.get("answer_fields", [])
    else:
        fields = expect.get("answer_fields", [])
    for f in fields:
        checks.append(_check(f"answer 含 {f}", f in ans, ""))

    return {
        "stats": stats,
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
        "answer": ans,
    }