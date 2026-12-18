"""Step 1: PDF → Markdown

三级策略：
  1. pymupdf4llm（保留结构，质量最佳）
  2. PyMuPDF 直接提取（pymupdf4llm 崩溃时兜底）
  3. 视觉模型 OCR（扫描件、无文字 PDF；需要配置 DashScope 视觉模型）
"""
import base64
from pathlib import Path

import fitz  # PyMuPDF
import pymupdf4llm

from . import activate_env
from . import config
from . import fs as utils
from .llm import call_vlm


def _extract_pymupdf4llm(pdf_path: Path) -> str:
    return pymupdf4llm.to_markdown(str(pdf_path))


def _extract_fitz(pdf_path: Path) -> str:
    doc = fitz.open(str(pdf_path))
    pages = []
    for page in doc:
        try:
            pages.append(page.get_text())
        except Exception:
            pass
    doc.close()
    return "\n".join(pages)


def _extract_ocr(pdf_path: Path) -> str:
    doc = fitz.open(str(pdf_path))
    pages = []
    for i, page in enumerate(doc):
        print(f"    OCR 第 {i + 1}/{doc.page_count} 页...")
        pix = page.get_pixmap(dpi=200)
        img_b64 = base64.b64encode(pix.tobytes("png")).decode()
        text = call_vlm(
            img_b64,
            "请将这页文档中的所有文字内容完整提取出来，保持原文的段落结构，不要添加任何额外内容。",
            model=config.VLM_MODEL,
        )
        if text:
            pages.append(text)
    doc.close()
    return "\n\n".join(pages)


def pdf_to_markdown(pdf_path: Path, input_base: Path = None) -> Path:
    """将单个 PDF 转为 Markdown，返回输出路径。依次尝试三种策略。"""
    input_base = input_base or config.INPUT_DIR
    output_path = utils.relative_output_path(pdf_path, input_base,
                                             config.MARKDOWN_DIR, ".md")

    # 增量处理：跳过已存在且非空的文件
    if output_path.exists() and output_path.stat().st_size > 0:
        print(f"  跳过（已存在）: {output_path.name}")
        return output_path

    md_text = ""
    strategy_used = ""

    try:
        md_text = _extract_pymupdf4llm(pdf_path)
        strategy_used = "pymupdf4llm"
    except Exception as e:
        print(f"  pymupdf4llm 失败: {e}")

    if not md_text or not md_text.strip():
        try:
            md_text = _extract_fitz(pdf_path)
            strategy_used = "PyMuPDF"
        except Exception as e:
            print(f"  PyMuPDF 失败: {e}")

    if not md_text or not md_text.strip():
        print("  检测到扫描件，启用 OCR...")
        activate_env()
        md_text = _extract_ocr(pdf_path)
        strategy_used = "VLM OCR"

    utils.write_file(output_path, md_text)
    print(f"  完成: {output_path.name} ({len(md_text)} 字符) [{strategy_used}]")
    return output_path


def run(input_dir: Path = None):
    """批量转换所有 PDF。"""
    input_dir = input_dir or config.INPUT_DIR
    pdfs = utils.list_pdfs(input_dir)
    print("\n=== Step 1: PDF → Markdown ===")
    print(f"找到 {len(pdfs)} 个 PDF 文件")

    success, skipped, failed = 0, 0, 0
    for i, pdf in enumerate(pdfs, 1):
        print(f"[{i}/{len(pdfs)}] {pdf.name}")
        try:
            result = pdf_to_markdown(pdf, input_dir)
            if result:
                success += 1
            else:
                skipped += 1
        except Exception as e:
            print(f"  失败: {e}")
            failed += 1

    print(f"\n完成: 成功={success}, 跳过={skipped}, 失败={failed}")
    return failed == 0


if __name__ == "__main__":
    run()