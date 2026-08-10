from __future__ import annotations

import argparse
import json
import sqlite3

from backend.config.settings import Settings
from backend.services.document_parser import DocumentParser


def main() -> int:
    parser = argparse.ArgumentParser(
        description="从已解析 PDF 首页作者区补全缺失或不完整的作者。",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际写入；默认只输出候选变更。",
    )
    parser.add_argument(
        "--document-id",
        help="Only audit or repair one document id.",
    )
    args = parser.parse_args()
    settings = Settings.from_env()
    connection = sqlite3.connect(settings.database_path, timeout=30)
    connection.row_factory = sqlite3.Row
    query = """
        SELECT d.id, d.title, d.authors_json, d.metadata_sources_json,
               p.text AS first_page
        FROM documents d
        JOIN document_pages p
          ON p.document_id = d.id AND p.page_number = 1
        WHERE d.status = 'parsed' AND d.duplicate_of_id IS NULL
    """
    parameters: tuple[str, ...] = ()
    if args.document_id:
        query += " AND d.id = ?"
        parameters = (args.document_id,)
    query += " ORDER BY d.title"
    rows = connection.execute(query, parameters).fetchall()
    changes: list[dict[str, object]] = []
    for row in rows:
        current = json.loads(row["authors_json"] or "[]")
        extracted = DocumentParser._extract_first_page_authors(
            row["first_page"] or "",
            row["title"] or "",
        )
        if len(extracted) <= len(current):
            continue
        changes.append(
            {
                "document_id": row["id"],
                "title": row["title"],
                "before": current,
                "after": extracted,
            }
        )
        if args.apply:
            sources = json.loads(row["metadata_sources_json"] or "{}")
            sources["authors"] = "first_page_author_block"
            connection.execute(
                """
                UPDATE documents
                SET authors_json = ?, metadata_sources_json = ?
                WHERE id = ?
                """,
                (
                    json.dumps(extracted, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
                    row["id"],
                ),
            )
    if args.apply:
        connection.commit()
    print(
        json.dumps(
            {
                "mode": "apply" if args.apply else "dry_run",
                "change_count": len(changes),
                "changes": changes,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
