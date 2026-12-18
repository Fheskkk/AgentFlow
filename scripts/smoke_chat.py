#!/usr/bin/env python3
"""POST /api/chat 端到端冒烟：验证事件时序与对外契约。

在 app 容器内或已安装依赖的环境执行（依赖真实模型与知识库，不进 make test）：

    python scripts/smoke_chat.py                       # 默认跑 knowledge_qa 的 chat 流式
    python scripts/smoke_chat.py --workflow support_assistant \\
        --query "请帮我登记一个问题：登录后偶尔自动退出" \\
        --expect-type action --expect-fields action,target,result
    python scripts/smoke_chat.py --audio-url https://example.com/a.mp3  # 语音输入

断言点（对外契约）：
  1. 对外帧只含 type / data / ts 字段
  2. workflow_end 到达且 status == ok
  3. answer_type（node_start.data.type，若存在）先于任何 token 到达
  4. chat 型有 token 流且 answer.content 非空；非 chat 型无 token，answer 字段齐全
"""
import argparse
import json
import sys

import httpx


def run_case(base: str, workflow: str, query: str,
             audio_url: str | None, timeout: int):
    """发一次请求，收集全部 SSE 事件，返回 (events, http_error)。"""
    body: dict = {"workflow": workflow, "query": query}
    if audio_url:
        body["variables"] = {"audio_url": audio_url}
    events: list[dict] = []
    with httpx.Client(base_url=base, timeout=timeout) as client:
        with client.stream("POST", "/api/chat", json=body) as resp:
            if resp.status_code != 200:
                return None, f"HTTP {resp.status_code}: {resp.read().decode('utf-8', 'ignore')[:300]}"
            buf = ""
            for raw in resp.iter_raw():
                buf += raw.decode("utf-8", "ignore")
                while "\n\n" in buf:
                    frame, buf = buf.split("\n\n", 1)
                    for line in frame.splitlines():
                        if line.startswith("data:"):
                            try:
                                events.append(json.loads(line[5:].strip()))
                            except json.JSONDecodeError:
                                pass
    return events, None


def compress(types: list[str]) -> str:
    """压缩事件序列便于阅读：token token token -> token×3。"""
    out, cur, n = [], None, 0
    for t in types:
        if t == cur:
            n += 1
        else:
            if cur:
                out.append(f"{cur}×{n}" if n > 1 else cur)
            cur, n = t, 1
    if cur:
        out.append(f"{cur}×{n}" if n > 1 else cur)
    return " → ".join(out)


def verify(expect_type: str | None, fields: list[str], events: list[dict]) -> list[str]:
    fails: list[str] = []

    def check(name: str, cond: bool) -> None:
        if not cond:
            fails.append(name)

    types = [e.get("type") for e in events]
    leaked = [sorted(k for k in e if k not in ("type", "data", "ts")) for e in events]
    check("对外帧仅含 type/data/ts", not any(leaked))
    check("收到 workflow_end", "workflow_end" in types)
    end = next((e.get("data") or {} for e in events if e.get("type") == "workflow_end"), {})
    check("status == ok", end.get("status") == "ok")

    typed_idx = [i for i, e in enumerate(events)
                 if isinstance(e.get("data"), dict) and e["data"].get("type")]
    if expect_type:
        check("node_start 带 answer_type", bool(typed_idx))
        if typed_idx:
            got_type = events[typed_idx[0]]["data"]["type"]
            check(f"answer_type == {expect_type}（实际 {got_type}）", got_type == expect_type)
    if typed_idx:
        first_token = next((i for i, t in enumerate(types) if t == "token"), len(types))
        check("answer_type 先于 token", typed_idx[0] < first_token)

    ans = end.get("answer") or {}
    if expect_type == "chat":
        check("chat 有 token 流", types.count("token") > 0)
        check("answer.content 非空", bool(ans.get("content")))
    elif expect_type:
        check("非 chat 回答无 token", "token" not in types)
        for f in fields:
            check(f"answer 含 {f}", f in ans)
    else:
        check("answer 非空", bool(ans))

    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--workflow", default="knowledge_qa")
    ap.add_argument("--query", default="退换货政策是什么？")
    ap.add_argument("--expect-type", default="chat",
                    help="期望的 answer_type（node_start.data.type）；留空只做通用断言")
    ap.add_argument("--expect-fields", default="",
                    help="非 chat 时期望 answer 包含的字段（逗号分隔）")
    ap.add_argument("--audio-url", default=None,
                    help="公网可达音频 URL；传入则通过 variables.audio_url 走语音入口")
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()

    expect_type = args.expect_type.strip() or None
    fields = [f.strip() for f in args.expect_fields.split(",") if f.strip()]
    if expect_type == "chat" and not fields:
        fields = ["content"]

    events, err = run_case(args.base.rstrip("/"), args.workflow, args.query,
                           args.audio_url, args.timeout)
    if err:
        print(f"FAIL 建流失败：{err}")
        return 1
    fails = verify(expect_type, fields, events)
    types = [e.get("type", "") for e in events]
    print(f"[{'PASS' if not fails else 'FAIL'}] 事件序列: {compress(types)}")
    end = next((e.get("data") or {} for e in events if e.get("type") == "workflow_end"), {})
    if end.get("answer") is not None:
        print(f"       answer: {json.dumps(end['answer'], ensure_ascii=False)[:300]}")
    if end.get("chatId"):
        print(f"       chatId: {end['chatId']}")
    for f in fails:
        print(f"       ✗ {f}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())