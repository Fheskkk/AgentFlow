"""主入口：PDF 清洗流水线（Step1 PDF→MD → Step2 MD→Chunk → Step3 Chunk→JSON）。"""
import argparse
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

from . import config
from . import activate_env
from . import pdf_to_markdown
from . import md_to_chunk
from . import chunk_to_json


def run_pipeline(input_dir=None, step=None):
    """运行处理流水线。step: None=全部, 1=PDF→MD, 2=MD→Chunk, 3=Chunk→JSON。"""
    input_dir = input_dir or config.INPUT_DIR

    if step in (None, 1):
        ok = pdf_to_markdown.run(input_dir)
        if not ok and step == 1:
            return False

    if step in (None, 2):
        activate_env()
        ok = md_to_chunk.run()
        if not ok and step == 2:
            return False

    if step in (None, 3):
        ok = chunk_to_json.run()
        if not ok and step == 3:
            return False

    return True


def run_single_file(pdf_path: str):
    """对单个 PDF 跑全流程。"""
    pdf = Path(pdf_path).resolve()
    if not pdf.exists():
        print(f"文件不存在: {pdf_path}")
        return False

    print(f"=== 处理单个文件: {pdf.name} ===\n")

    print("[Step 1] PDF → Markdown")
    md_path = pdf_to_markdown.pdf_to_markdown(pdf, pdf.parent)
    print(f"  -> {md_path}\n")

    activate_env()
    print("[Step 2] Markdown → Chunk")
    chunk_path = md_to_chunk.md_to_chunk(md_path, md_path.parent)
    print(f"  -> {chunk_path}\n")

    print("[Step 3] Chunk → JSON")
    json_path = chunk_to_json.chunk_to_json(chunk_path, chunk_path.parent)
    print(f"  -> {json_path}\n")

    print("=== 完成 ===")
    return True


def main():
    parser = argparse.ArgumentParser(description="PDF 文档清洗流水线")
    parser.add_argument("--step", type=int, choices=[1, 2, 3],
                        help="只执行指定步骤: 1=PDF->MD, 2=MD->Chunk, 3=Chunk->JSON")
    parser.add_argument("--file", type=str, help="对单个 PDF 文件跑全流程")
    parser.add_argument("--input-dir", type=str,
                        help="指定输入目录（默认: inputs/）")
    args = parser.parse_args()

    if args.file:
        success = run_single_file(args.file)
    else:
        input_dir = Path(args.input_dir) if args.input_dir else None
        success = run_pipeline(input_dir, args.step)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()