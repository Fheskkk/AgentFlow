"""灌入工作流与知识库（幂等，可重复执行；更新工作流也走这里）。

数据源目录默认是项目内的 seed/，可用环境变量 SEED_DIR 或 --seed-dir 指定：
- <seed_dir>/workflows/*.json：工作流定义，按 name 幂等 upsert（校验不通过会报错退出）
- <seed_dir>/kb/<库名>/...：知识库数据，一级目录名即 kb 参数（直接放在 kb/ 下的文件归 default）
  * .json：块数组，每块 {content, meta, title?}
  * .txt： 键值档案，每行 键：值

与上传 API 同一套 archive/process 管线（app/rag/ingest.py），两条入口行为一致；
seeder 同步等待每篇处理完成，存在失败时以非零退出码结束。
"""
import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import app.nodes  # noqa: F401  注册节点类型（工作流校验需要）
from app.config import settings
from app.core.orchestrator import Workflow
from app.db.pool import close_pool, init_pool
from app.rag.ingest import ALLOWED_EXTS, archive_document, process_document

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("seeder")

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_seed_dir(arg: str | None = None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    raw = os.environ.get("SEED_DIR") or settings.seed_dir
    if not raw:
        return PROJECT_ROOT / "seed"
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


async def seed_workflows(pool, seed_dir: Path) -> tuple[int, int]:
    """返回 (成功数, 失败数)。单个工作流非法不影响其他工作流，但会计入失败。"""
    ok, failed = 0, 0
    wf_dir = seed_dir / "workflows"
    if not wf_dir.is_dir():
        logger.warning("未找到工作流目录: %s", wf_dir)
        return ok, failed
    for path in sorted(wf_dir.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(spec, dict):
                raise ValueError("顶层必须是 JSON 对象")
            name = spec.get("name") or path.stem
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name 必须是非空字符串")
            spec["name"] = name
            Workflow(spec)  # 校验通过才灌入
            await pool.execute(
                """INSERT INTO workflows (name, spec) VALUES ($1, $2::jsonb)
                   ON CONFLICT (name) DO UPDATE
                   SET spec = $2::jsonb, updated_at = now()""",
                name, json.dumps(spec, ensure_ascii=False))
            logger.info("工作流已灌入: %s（%d 节点）", name, len(spec["nodes"]))
            ok += 1
        except Exception as e:
            failed += 1
            logger.error("工作流非法，已跳过 %s: %s", path.name, e)
    return ok, failed


async def seed_kb(seed_dir: Path) -> tuple[int, int]:
    """返回 (文档数, 失败数)。失败不中断整轮灌入。"""
    docs, failed = 0, 0
    kb_root = seed_dir / "kb"
    if not kb_root.is_dir():
        logger.warning("未找到知识库目录: %s", kb_root)
        return docs, failed
    for path in sorted(kb_root.rglob("*")):
        if path.name.startswith(".") or not path.is_file():
            continue
        if not path.name.lower().endswith(ALLOWED_EXTS):
            logger.warning("跳过非知识库文件: %s", path.relative_to(kb_root))
            continue
        # kb 取相对 kb_root 的第一级目录（seed/kb/<库名>/...，支持库内再分子目录）；
        # 直接在 seed/kb/ 下的文件归 default
        rel = path.relative_to(kb_root)
        kb = rel.parts[0] if len(rel.parts) > 1 else "default"
        data = path.read_bytes()
        try:
            result = await archive_document(kb, path.name, data, source="seed")
            if result["skipped"] and result["status"] == "ready":
                logger.info("已存在（hash 一致），跳过: %s/%s", kb, path.name)
            elif result["skipped"]:
                # 同内容但上次处理失败/未完成：原件已在对象存储，原地重跑
                proc = await process_document(result["document_id"])
                dups = proc.get("duplicates_skipped", 0)
                logger.info("重处理: %s/%s（%d 块%s）", kb, path.name, proc["chunks"],
                            f"，跳过重复块 {dups}" if dups else "")
            else:
                if result["replaced"]:
                    logger.info("内容更新，重灌: %s/%s", kb, path.name)
                proc = await process_document(result["document_id"])
                dups = proc.get("duplicates_skipped", 0)
                logger.info("灌入: %s/%s（%d 块%s）", kb, path.name, proc["chunks"],
                            f"，跳过重复块 {dups}" if dups else "")
            docs += 1
        except Exception as e:
            failed += 1
            logger.error("灌入失败: %s/%s: %s", kb, path.name, e)
    return docs, failed


async def main_async(seed_dir: Path) -> int:
    pool = await init_pool()  # 含幂等建表
    try:
        n_wf, n_wf_failed = await seed_workflows(pool, seed_dir)
        n_doc, n_doc_failed = await seed_kb(seed_dir)
        logger.info("Seed 完成：%d 个工作流（失败 %d），%d 篇知识库文档（失败 %d）",
                    n_wf, n_wf_failed, n_doc, n_doc_failed)
        return 1 if (n_wf_failed or n_doc_failed) else 0
    finally:
        await close_pool()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="灌入 seed 工作流与知识库（幂等）")
    ap.add_argument("--seed-dir", default=None, help="种子数据目录（默认 seed/ 或环境变量 SEED_DIR）")
    args = ap.parse_args(argv)
    seed_dir = resolve_seed_dir(args.seed_dir)
    logger.info("种子数据目录: %s", seed_dir)
    return asyncio.run(main_async(seed_dir))


if __name__ == "__main__":
    sys.exit(main())