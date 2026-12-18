#!/usr/bin/env python3
"""批量执行用例库，输出 JSONL 报告——命令行回归/调试用。

    python tests/e2e/runner.py                          # 跑全部用例
    python tests/e2e/runner.py --case chat_qa           # 单条
    python tests/e2e/runner.py --api http://app:8000    # 指定被测服务

每行报告: {case, passed, stats, checks, rubric, answer, events}
- stats.timeline 是逐事件到达时间轴（ms）——流式证据的量化呈现
- rubric 为用例附带的可选评分说明，脚本本身不做打分
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checks import build_report  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent


def run_case(api: str, case: dict, timeout: float = 300.0) -> dict:
    body = case["request"]
    t0 = time.monotonic()
    timed: list[dict] = []
    http_status = 0
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
        with client.stream("POST", f"{api}/api/chat", json=body) as resp:
            http_status = resp.status_code
            if resp.status_code != 200:
                err = resp.read().decode("utf-8", "ignore")[:300]
                return {"case": case["case"], "passed": False, "http_status": http_status,
                        "error": err, "stats": {}, "checks": [], "answer": None,
                        "rubric": case.get("rubric"), "events": []}
            buf = ""
            for raw in resp.iter_raw():
                buf += raw.decode("utf-8", "ignore")
                while "\n\n" in buf:
                    frame, buf = buf.split("\n\n", 1)
                    for line in frame.splitlines():
                        if line.startswith("data:"):
                            try:
                                timed.append({"at_ms": (time.monotonic() - t0) * 1000,
                                              "event": json.loads(line[5:].strip())})
                            except json.JSONDecodeError:
                                pass
    report = build_report(body, timed, case.get("expect"))
    return {
        "case": case["case"],
        "name": case.get("name", ""),
        "passed": report["passed"],
        "http_status": http_status,
        "stats": report["stats"],
        "checks": report["checks"],
        "answer": report["answer"],
        "rubric": case.get("rubric"),
        "events": timed,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--case", default=None, help="只跑指定用例（文件名 stem）")
    ap.add_argument("--out", default=str(BASE_DIR / "runs" / "report.jsonl"))
    args = ap.parse_args()

    cases = [json.loads(p.read_text(encoding="utf-8")) | {"case": p.stem}
             for p in sorted((BASE_DIR / "cases").glob("*.json"))]
    if args.case:
        cases = [c for c in cases if c["case"] == args.case]
        if not cases:
            print(f"用例 {args.case} 不存在")
            return 2

    out_path = Path(args.out)
    out_path.parent.mkdir(exist_ok=True)
    all_pass = True
    with out_path.open("w", encoding="utf-8") as f:
        for case in cases:
            r = run_case(args.api.rstrip("/"), case)
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            s = r["stats"]
            line = (f"[{r['case']}] {'PASS' if r['passed'] else 'FAIL'}  "
                    f"type={s.get('answer_type')} tokens={s.get('tokens')} "
                    f"首token={s.get('first_token_ms')}ms 总耗时={s.get('total_ms')}ms")
            print(line)
            for c in r["checks"]:
                if not c["passed"]:
                    print(f"    ✗ {c['name']} {c['detail']}")
            if not r["passed"]:
                all_pass = False
    print(f"\n报告: {out_path}（{len(cases)} 条，含完整事件流）")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
