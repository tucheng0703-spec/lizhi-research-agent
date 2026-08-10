from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.config.settings import Settings


DEFAULT_DOCUMENT_ID = "286155c2-4ed5-4c9c-9a1f-1015fd7bde82"
TABLES = (
    "documents",
    "document_sources",
    "document_pages",
    "rag_chunks",
    "agent_sessions",
    "research_memories",
)


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _truncate(value: Any, limit: int = 600) -> Any:
    if not isinstance(value, str) or len(value) <= limit:
        return value
    return value[:limit].rstrip() + "…"


def _clean_record(
    record: dict[str, Any] | None,
    *,
    text_limit: int = 600,
) -> dict[str, Any] | None:
    if record is None:
        return None
    cleaned: dict[str, Any] = {}
    for key, value in record.items():
        if key.endswith("_json") and isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        cleaned[key] = _truncate(value, text_limit)
    return cleaned


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only inspection of representative SQLite records."
    )
    parser.add_argument(
        "--document-id",
        default=DEFAULT_DOCUMENT_ID,
        help="Document used for the metadata, source, page and chunk examples.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional UTF-8 JSON output path.",
    )
    args = parser.parse_args()

    database_path = Settings.from_env().database_path.resolve()
    connection = sqlite3.connect(
        f"{database_path.as_uri()}?mode=ro",
        uri=True,
        timeout=30,
    )
    connection.row_factory = sqlite3.Row

    schemas: dict[str, list[dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for table in TABLES:
        schemas[table] = [
            {
                "name": item["name"],
                "type": item["type"],
                "not_null": bool(item["notnull"]),
                "primary_key": bool(item["pk"]),
            }
            for item in connection.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
        ]
        counts[table] = int(
            connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
        )

    document = _clean_record(
        _row(
            connection.execute(
                "SELECT * FROM documents WHERE id = ?",
                (args.document_id,),
            ).fetchone()
        )
    )
    source = _clean_record(
        _row(
            connection.execute(
                """
                SELECT * FROM document_sources
                WHERE document_id = ?
                ORDER BY modified_at DESC
                LIMIT 1
                """,
                (args.document_id,),
            ).fetchone()
        )
    )
    page = _clean_record(
        _row(
            connection.execute(
                """
                SELECT *
                FROM document_pages
                WHERE document_id = ? AND page_number = 1
                """,
                (args.document_id,),
            ).fetchone()
        )
    )
    chunk = _clean_record(
        _row(
            connection.execute(
                """
                SELECT * FROM rag_chunks
                WHERE document_id = ?
                ORDER BY page_number, chunk_index
                LIMIT 1
                """,
                (args.document_id,),
            ).fetchone()
        )
    )
    session = _clean_record(
        _row(
            connection.execute(
                """
                SELECT id, title, space_id, memory_json, archived,
                       created_at, updated_at
                FROM agent_sessions
                WHERE archived = 0
                ORDER BY updated_at DESC
                LIMIT 1
                """
            ).fetchone()
        ),
        text_limit=1200,
    )

    payload = {
        "database_path": str(database_path),
        "table_counts": counts,
        "schemas": schemas,
        "examples": {
            "document_metadata": document,
            "document_source": source,
            "first_page_raw_text": page,
            "first_rag_chunk": chunk,
            "latest_session_memory": session,
        },
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
