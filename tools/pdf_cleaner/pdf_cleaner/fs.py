"""文件工具。"""
from pathlib import Path
from typing import Optional


def list_pdfs(input_dir: Path) -> list[Path]:
    """遍历输入目录，返回所有 PDF 路径。"""
    return sorted(input_dir.rglob("*.pdf"))


def read_file(path: Path) -> str:
    """读取文件（UTF-8）。"""
    return path.read_text(encoding="utf-8")


def write_file(path: Path, content: str):
    """写入文件（UTF-8），自动创建父目录。"""
    ensure_dir(path.parent)
    path.write_text(content, encoding="utf-8")


def ensure_dir(path: Path):
    """确保目录存在。"""
    path.mkdir(parents=True, exist_ok=True)


def relative_output_path(input_path: Path, input_base: Path,
                         output_base: Path, new_suffix: str) -> Path:
    """根据输入路径计算输出路径，保持目录结构。

    例如: inputs/分类A/xxx.pdf -> outputs/markdown/分类A/xxx.md
    """
    rel = input_path.resolve().relative_to(input_base.resolve())
    return output_base / rel.with_suffix(new_suffix)


def first_existing_dir(candidates: list[Optional[Path]]) -> Optional[Path]:
    """返回第一个存在的目录（用于可选输入目录回退）。"""
    for c in candidates:
        if c and c.is_dir():
            return c
    return None
