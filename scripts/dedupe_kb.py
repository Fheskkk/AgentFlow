#!/usr/bin/env python3
"""清理重复数据：文档级（kb + 内容 sha256）与块级（kb + md5(content)）。

默认 dry-run，只打印将删除的文档/块；确认后加 --apply 才真正删除。
运行（app 容器已注入 PG_DSN / 对象存储配置）：

    docker compose run --rm --no-deps -v "$PWD:/src" -w /src app \
      python scripts/dedupe_kb.py
    docker compose run --rm --no-deps -v "$PWD:/src" -w /src app \
      python scripts/dedupe_kb.py --apply

文档级保留顺序：ready 优先 → 块多优先 → 创建早优先。
块级保留同内容最早写入的那一块（id 最小）。
"""
import argparse
import asyncio
import os
import sys
from collections import Counter
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 允许直接 python scripts/...


async def main(apply: bool = False) -> int:
    dsn = os.environ.get("PG_DSN")
    if not dsn:
        print("缺少 PG_DSN（在 app 容器里运行，或用 -e PG_DSN=... 注入）")
        return 1

    conn = await asyncpg.connect(dsn)
    try:
        docs = await conn.fetch("""
            SELECT id, kb, filename, content_hash, status, chunk_count,
                   created_at, minio_key,
                   row_number() OVER (
                     PARTITION BY kb, content_hash
                     ORDER BY (status = 'ready') DESC,
                              chunk_count DESC,
                              created_at ASC,
                              id ASC
                   ) AS rn
            FROM kb_documents
        """)
        counts = Counter((r["kb"], r["content_hash"]) for r in docs)
        dup_docs = [r for r in docs
                    if counts[(r["kb"], r["content_hash"])] > 1 and r["rn"] > 1]
        dup_groups = sum(1 for n in counts.values() if n > 1)

        blocks = await conn.fetch("""
            SELECT d.kb, md5(c.content) AS h, count(*) AS n
            FROM kb_chunks c JOIN kb_documents d ON d.id = c.document_id
            GROUP BY d.kb, md5(c.content)
            HAVING count(*) > 1
        """)
        extra_chunks = sum(r["n"] - 1 for r in blocks)

        print(f"文档级重复组: {dup_groups}，待删文档: {len(dup_docs)}")
        for r in dup_docs:
            print(f"  - {r['kb']}/{r['filename']}（{r['chunk_count']} 块）")
        print(f"块级重复组: {len(blocks)}，待删块（上限）: {extra_chunks}")

        if not apply:
            print("dry-run：未删除任何数据。确认后加 --apply。")
            return 0

        if dup_docs:
            from app.storage.minio import get_minio
            async with conn.transaction():
                for r in dup_docs:
                    await conn.execute("DELETE FROM kb_documents WHERE id=$1", r["id"])
                    if r["minio_key"]:
                        try:
                            await get_minio().remove(r["minio_key"])
                        except Exception as e:
                            print(f"  警告: MinIO 删除失败 {r['minio_key']}: {e}")

        async with conn.transaction():
            await conn.execute("""
                WITH ranked AS (
                  SELECT c.id,
                         row_number() OVER (
                           PARTITION BY d.kb, md5(c.content) ORDER BY c.id
                         ) AS rn
                  FROM kb_chunks c JOIN kb_documents d ON d.id = c.document_id
                )
                DELETE FROM kb_chunks WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
            """)
            await conn.execute("""
                UPDATE kb_documents d SET chunk_count = (
                  SELECT count(*) FROM kb_chunks c WHERE c.document_id = d.id)
            """)

        left_docs = await conn.fetchval("""
            SELECT count(*) FROM (
              SELECT kb, content_hash FROM kb_documents
              GROUP BY kb, content_hash HAVING count(*) > 1
            ) t
        """)
        left_blocks = await conn.fetchval("""
            SELECT count(*) FROM (
              SELECT d.kb, md5(c.content) FROM kb_chunks c
              JOIN kb_documents d ON d.id = c.document_id
              GROUP BY d.kb, md5(c.content) HAVING count(*) > 1
            ) t
        """)
        print(f"已清理。剩余重复：文档组 {left_docs}，块组 {left_blocks}。")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正执行删除（默认 dry-run）")
    raise SystemExit(asyncio.run(main(ap.parse_args().apply)))
