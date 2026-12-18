#!/usr/bin/env python3
"""对话接口测试台：简易前端 + /api/chat 流式代理 + 用例/运行记录 API。

    python tests/e2e/server.py --port 8001 --api http://localhost:8000

容器内（tests 不进镜像，需挂载）：

    docker compose run --rm -p 8001:8001 -v $PWD/tests/e2e:/e2e app \
        python /e2e/server.py --api http://app:8000

代理纪律与主服务一致：SSE 逐帧转发、绝不缓冲；事件旁路采集仅用于
流结束后的断言与落盘，不在转发路径上。运行记录写 runs/runs.jsonl。
"""
from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

BASE_DIR = Path(__file__).resolve().parent
CASES_DIR = BASE_DIR / "cases"
RUNS_DIR = BASE_DIR / "runs"
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="AgentFlow 对话测试台")
API_BASE = "http://localhost:8000"  # --api 覆盖
RUNS: dict[str, dict] = {}          # run_id -> 完整报告（含事件流）
RUNS_LOG = RUNS_DIR / "runs.jsonl"


def _load_cases() -> list[dict]:
    cases = []
    for p in sorted(CASES_DIR.glob("*.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        c["case"] = p.stem
        cases.append(c)
    return cases


def _append_run(report: dict) -> None:
    RUNS_DIR.mkdir(exist_ok=True)
    with RUNS_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/cases")
def list_cases() -> list[dict]:
    """用例库：前端下拉载入。"""
    return [{"case": c["case"], "name": c.get("name", ""),
             "request": c["request"], "expect": c.get("expect", {})}
            for c in _load_cases()]


@app.get("/api/runs")
def list_runs() -> list[dict]:
    """最近运行摘要（新的在前），供历史回看。"""
    rows = sorted(RUNS.values(), key=lambda r: r["started_at"], reverse=True)
    return [{"run_id": r["run_id"], "case": r.get("case"), "name": r.get("name"),
             "started_at": r["started_at"], "passed": r["passed"],
             "answer_type": r["stats"].get("answer_type"),
             "total_ms": r["stats"].get("total_ms"),
             "tokens": r["stats"].get("tokens")}
            for r in rows[:50]]


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    if run_id not in RUNS:
        raise HTTPException(404, "run 不存在（服务重启后内存记录清空，见 runs/runs.jsonl）")
    return RUNS[run_id]


@app.post("/api/chat")
async def chat_proxy(payload: dict) -> StreamingResponse:
    """流式代理到被测服务：逐帧转发给浏览器，旁路采集做断言。

    前端从响应头 X-Run-Id 拿到本次运行 id，流结束后凭它取断言报告。
    """
    from checks import build_report  # 同目录，延迟导入保证 --help 不依赖

    run_id = uuid.uuid4().hex[:12]
    upstream_body = payload.get("request") or payload
    t0 = time.monotonic()
    timed: list[dict] = []
    http_status = {"code": 200, "body": ""}

    async def gen():
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0)) as client:
                async with client.stream("POST", f"{API_BASE}/api/chat",
                                         json=upstream_body) as resp:
                    http_status["code"] = resp.status_code
                    if resp.status_code != 200:
                        http_status["body"] = (await resp.aread()).decode("utf-8", "ignore")[:500]
                        yield f"data: {json.dumps({'type': 'proxy_error', 'status': resp.status_code, 'body': http_status['body']}, ensure_ascii=False)}\n\n"
                        return
                    # 逐行转发：aiter_lines 对 data: x\n\n 产出 "data: x" 与 "" 两行，原样回灌即重建 SSE 帧
                    async for line in resp.aiter_lines():
                        if line.startswith("data:"):
                            try:
                                timed.append({"at_ms": (time.monotonic() - t0) * 1000,
                                              "event": json.loads(line[5:].strip())})
                            except json.JSONDecodeError:
                                pass
                        yield line + "\n"
        finally:
            expect = payload.get("expect") or {}
            case_meta = {k: payload.get(k) for k in ("case", "name") if payload.get(k)}
            report = {
                "run_id": run_id,
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "api_base": API_BASE,
                **case_meta,
                "request": upstream_body,
                "http_status": http_status["code"],
            }
            if timed:
                verdict = build_report(upstream_body, timed, expect)
                report.update(verdict)
                report["events"] = timed  # 完整事件流，前端回看/导出用
            elif http_status["code"] != 200:
                report.update(passed=False, checks=[], stats={},
                              answer=None, events=[],
                              error=f"HTTP {http_status['code']}: {http_status['body']}")
            RUNS[run_id] = report
            try:
                _append_run(report)
            except OSError:
                pass

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"X-Run-Id": run_id,
                                      "Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.exception_handler(404)
def _not_found(_req, exc) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=404)


def main() -> None:
    global API_BASE
    ap = argparse.ArgumentParser(description="AgentFlow 对话接口测试台")
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--api", default=API_BASE, help="被测服务地址")
    args = ap.parse_args()
    API_BASE = args.api.rstrip("/")
    print(f"测试台: http://{args.host}:{args.port}  →  被测: {API_BASE}/api/chat")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()