"""冒烟测试：用 inputs_smoke/ 下的少量文档跑通全流程。"""
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from . import activate_env
from . import config
from . import pdf_to_markdown
from . import md_to_chunk
from . import chunk_to_json


def smoke_test():
    print("=== 冒烟测试 ===\n")
    start = time.time()

    smoke_dir = config.SMOKE_INPUT_DIR
    if not smoke_dir.exists():
        print(f"冒烟测试目录不存在: {smoke_dir}（把测试 PDF 放入后重试）")
        return False

    smoke_pdfs = list(smoke_dir.glob("*.pdf"))
    print(f"测试文档: {len(smoke_pdfs)} 个")
    for pdf in smoke_pdfs:
        print(f"  - {pdf.name}")
    if not smoke_pdfs:
        print("没有可测试的 PDF 文件")
        return False
    print()

    results = {}

    print("[Step 1] PDF → Markdown")
    for pdf in smoke_pdfs:
        try:
            md_path = pdf_to_markdown.pdf_to_markdown(pdf, smoke_dir)
            exists = md_path.exists() if md_path else False
            results[pdf.name] = {"step1": exists, "md_path": md_path}
            print(f"  {'[OK]' if exists else '[FAIL]'} {pdf.name}")
        except Exception as e:
            results[pdf.name] = {"step1": False, "error": str(e)}
            print(f"  [FAIL] {pdf.name}: {e}")

    print("\n[Step 2] Markdown → Chunk")
    activate_env()
    for pdf in smoke_pdfs:
        r = results.get(pdf.name, {})
        md_path = r.get("md_path")
        if not md_path or not md_path.exists():
            print(f"  - 跳过 {pdf.name}（无 Markdown 输出）")
            r["step2"] = False
            continue
        try:
            chunk_path = md_to_chunk.md_to_chunk(md_path, config.MARKDOWN_DIR)
            r["step2"] = chunk_path.exists()
            r["chunk_path"] = chunk_path
            print(f"  {'[OK]' if r['step2'] else '[FAIL]'} {pdf.name}")
        except Exception as e:
            r["step2"] = False
            print(f"  [FAIL] {pdf.name}: {e}")

    print("\n[Step 3] Chunk → JSON")
    for pdf in smoke_pdfs:
        r = results.get(pdf.name, {})
        chunk_path = r.get("chunk_path")
        if not chunk_path or not chunk_path.exists():
            print(f"  - 跳过 {pdf.name}（无 Chunk 输出）")
            r["step3"] = False
            continue
        try:
            json_path = chunk_to_json.chunk_to_json(chunk_path, config.CHUNK_DIR)
            r["step3"] = json_path.exists()
            r["json_path"] = json_path
            count = 0
            if r["step3"]:
                import json
                count = len(json.loads(json_path.read_text(encoding="utf-8")))
            print(f"  {'[OK]' if r['step3'] else '[FAIL]'} {pdf.name} ({count} chunks)")
        except Exception as e:
            r["step3"] = False
            print(f"  [FAIL] {pdf.name}: {e}")

    elapsed = time.time() - start
    print(f"\n{'=' * 40}\n冒烟测试报告\n{'=' * 40}")
    print(f"耗时: {elapsed:.1f}s\n")

    all_pass = True
    for name, r in results.items():
        steps = [r.get("step1", False), r.get("step2", False), r.get("step3", False)]
        passed = all(steps)
        if not passed:
            all_pass = False
        print(f"  {' -> '.join('[OK]' if s else '[FAIL]' for s in steps)}  {name}")
    print(f"\n结论: {'全部通过' if all_pass else '存在失败'}")
    return all_pass


if __name__ == "__main__":
    smoke_test()