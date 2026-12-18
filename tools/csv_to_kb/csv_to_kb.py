"""通用 CSV → 键值档案 txt（AgentFlow 知识库 .txt 灌入格式）。

一行记录 → 一个 {名称}.txt，内容为"键：值"行（列名即键，值非空才写入），
与 AgentFlow app/rag/formats.py 的 parse_kv_doc 解析契约一致。

列名通过参数指定（默认 id / name）：
- 标识列（--key-col）：必填、全局唯一
- 名称列（--name-col）：必填、全局唯一，用作输出文件名
- 其余所有列自动成为键值元数据（列名即键）

校验（不通过则整表拒绝，不写任何文件）：
- 表头必须含标识列与名称列
- 标识列全局唯一、名称列全局唯一（名称会生成文件名，不能含路径分隔符）

用法：
    python csv_to_kb.py                              # 模板 → outputs/
    python csv_to_kb.py --csv my.csv --out <dir> --key-col id --name-col name
"""
import argparse
import csv
import sys
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parent / "outputs"
_BAD_FILENAME_CHARS = set('/\\:*?"<>|')


def _read_rows(csv_path: Path) -> tuple[list[str], list[dict]]:
    """读 CSV（跳过 # 注释行，容忍 UTF-8 BOM）。返回 (列名, 行列表)；
    每行带 __line__ = 物理行号（用户可对着文件直接定位）。"""
    text = csv_path.read_text(encoding="utf-8-sig")
    kept = [(n, line) for n, line in enumerate(text.splitlines(), 1)
            if not line.lstrip().startswith("#")]
    if len(kept) < 2:
        raise ValueError(f"{csv_path}: 没有数据行（# 开头为注释）")
    reader = csv.DictReader([line for _, line in kept])
    cols = [c.strip() for c in (reader.fieldnames or [])]
    rows = []
    for i, row in enumerate(reader):
        clean = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        if not any(clean.values()):
            continue  # 跳过空行
        clean["__line__"] = kept[i + 1][0]
        rows.append(clean)
    return cols, rows


def convert(csv_path: Path, out_dir: Path,
            key_col: str = "id", name_col: str = "name") -> list[Path]:
    """整表校验通过后逐行生成键值 txt。返回产物路径列表。"""
    cols, rows = _read_rows(csv_path)

    missing = [c for c in (key_col, name_col) if c not in cols]
    if missing:
        raise ValueError(f"表头缺必填列: {missing}（当前列: {cols}）")
    if not rows:
        raise ValueError("没有有效数据行")

    errors = []
    seen_keys: dict[str, int] = {}
    seen_names: dict[str, int] = {}
    for row in rows:
        line = row["__line__"]
        for col in (key_col, name_col):
            if not row.get(col):
                errors.append(f"第 {line} 行: 必填列「{col}」为空")
        key, name = row.get(key_col, ""), row.get(name_col, "")
        if any(ch in _BAD_FILENAME_CHARS for ch in name):
            errors.append(f"第 {line} 行: 名称含非法文件名字符: {name!r}")
        if key:
            if key in seen_keys:
                errors.append(f"第 {line} 行: 标识列重复（首次出现在数据第 {seen_keys[key]} 行）: {key}")
            else:
                seen_keys[key] = line
        if name:
            if name in seen_names:
                errors.append(f"第 {line} 行: 名称列重复（将生成同名文件 {name}.txt）: {name}")
            else:
                seen_names[name] = line
    if errors:
        raise ValueError("校验失败，未生成任何文件：\n  " + "\n  ".join(errors))

    out_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for row in rows:
        lines = [f"{col}：{row[col]}" for col in cols if row.get(col)]
        out = out_dir / f"{row[name_col]}.txt"
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        outputs.append(out)
    return outputs


def main() -> int:
    base = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="CSV → 键值档案 txt（AgentFlow 知识库 .txt 格式）")
    ap.add_argument("--csv", default=str(base / "template.csv"),
                    help="输入 CSV（默认: 本目录 template.csv）")
    ap.add_argument("--out", default=str(DEFAULT_OUT),
                    help=f"产物输出目录（默认: {DEFAULT_OUT}；确认后拷入 seed/kb/<库名>/）")
    ap.add_argument("--key-col", default="id", help="唯一标识列名（默认 id）")
    ap.add_argument("--name-col", default="name", help="唯一名称列名，用作文件名（默认 name）")
    args = ap.parse_args()

    try:
        outputs = convert(Path(args.csv), Path(args.out), args.key_col, args.name_col)
    except Exception as e:
        print(f"[失败] {e}", file=sys.stderr)
        return 1
    print(f"完成：{len(outputs)} 条记录 → {args.out}")
    for p in outputs:
        print(f"  {p.name}")
    print("下一步：确认产物后拷入 AgentFlow 仓库 seed/kb/<库名>/，重新执行灌库命令")
    return 0


if __name__ == "__main__":
    sys.exit(main())