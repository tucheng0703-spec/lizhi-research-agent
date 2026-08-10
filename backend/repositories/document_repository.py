from __future__ import annotations

import html
import json
import sqlite3
from difflib import SequenceMatcher
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.schemas.document import (
    BatchStatus,
    DocumentCard,
    DocumentDetail,
    DocumentSource,
    DocumentStatus,
    DocumentSummary,
    ImportBatch,
    LibraryStats,
    ResearchSpace,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class DocumentRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self._initialize()
        self.ensure_default_space()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS research_spaces (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    discipline TEXT NOT NULL DEFAULT '',
                    research_question TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL UNIQUE,
                    file_name TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    normalized_title TEXT NOT NULL,
                    authors_json TEXT NOT NULL DEFAULT '[]',
                    year INTEGER,
                    doi TEXT,
                    abstract TEXT NOT NULL DEFAULT '',
                    journal TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT 'unknown',
                    page_count INTEGER NOT NULL DEFAULT 0,
                    text_char_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    metadata_sources_json TEXT NOT NULL DEFAULT '{}',
                    parse_error TEXT,
                    duplicate_of_id TEXT,
                    duplicate_reason TEXT,
                    imported_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (duplicate_of_id) REFERENCES documents(id)
                );

                CREATE TABLE IF NOT EXISTS document_sources (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    root_path TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    modified_at TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    UNIQUE(document_id, source_path),
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS document_pages (
                    document_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    char_count INTEGER NOT NULL,
                    PRIMARY KEY (document_id, page_number),
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS document_cards (
                    document_id TEXT PRIMARY KEY,
                    research_question TEXT NOT NULL DEFAULT '',
                    methods TEXT NOT NULL DEFAULT '',
                    datasets TEXT NOT NULL DEFAULT '',
                    metrics TEXT NOT NULL DEFAULT '',
                    conclusions TEXT NOT NULL DEFAULT '',
                    limitations TEXT NOT NULL DEFAULT '',
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    read_status TEXT NOT NULL DEFAULT 'unread',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS document_spaces (
                    document_id TEXT NOT NULL,
                    space_id TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (document_id, space_id),
                    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS import_batches (
                    id TEXT PRIMARY KEY,
                    space_id TEXT NOT NULL,
                    root_path TEXT NOT NULL,
                    directory_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total INTEGER NOT NULL,
                    processed INTEGER NOT NULL DEFAULT 0,
                    imported INTEGER NOT NULL DEFAULT 0,
                    duplicates INTEGER NOT NULL DEFAULT 0,
                    failed INTEGER NOT NULL DEFAULT 0,
                    unsupported INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                );

                CREATE TABLE IF NOT EXISTS import_items (
                    id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    document_id TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (batch_id) REFERENCES import_batches(id) ON DELETE CASCADE,
                    FOREIGN KEY (document_id) REFERENCES documents(id)
                );

                CREATE INDEX IF NOT EXISTS idx_documents_doi ON documents(doi);
                CREATE INDEX IF NOT EXISTS idx_documents_title ON documents(normalized_title);
                CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
                CREATE INDEX IF NOT EXISTS idx_sources_path ON document_sources(source_path);
                """
            )

    def ensure_default_space(self) -> ResearchSpace:
        spaces = self.list_spaces()
        if spaces:
            return spaces[0]
        return self.create_space(
            "默认研究空间",
            "",
            "",
        )

    def create_space(
        self, name: str, discipline: str, research_question: str
    ) -> ResearchSpace:
        now = utc_now()
        space = ResearchSpace(
            id=str(uuid4()),
            name=name,
            discipline=discipline,
            research_question=research_question,
            created_at=now,
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO research_spaces
                (id, name, discipline, research_question, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    space.id,
                    space.name,
                    space.discipline,
                    space.research_question,
                    space.created_at.isoformat(),
                ),
            )
        return space

    def list_spaces(self) -> list[ResearchSpace]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_spaces ORDER BY created_at"
            ).fetchall()
        return [
            ResearchSpace(
                id=row["id"],
                name=row["name"],
                discipline=row["discipline"],
                research_question=row["research_question"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def space_exists(self, space_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM research_spaces WHERE id = ?", (space_id,)
            ).fetchone()
        return row is not None

    def create_batch(
        self, space_id: str, root_path: str, directory_name: str, total: int
    ) -> ImportBatch:
        batch = ImportBatch(
            id=str(uuid4()),
            space_id=space_id,
            directory_name=directory_name,
            status=BatchStatus.PENDING,
            total=total,
            processed=0,
            imported=0,
            duplicates=0,
            failed=0,
            unsupported=0,
            created_at=utc_now(),
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO import_batches
                (id, space_id, root_path, directory_name, status, total,
                 processed, imported, duplicates, failed, unsupported, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?)
                """,
                (
                    batch.id,
                    batch.space_id,
                    root_path,
                    batch.directory_name,
                    batch.status.value,
                    batch.total,
                    batch.created_at.isoformat(),
                ),
            )
        return batch

    def get_batch(self, batch_id: str) -> ImportBatch | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM import_batches WHERE id = ?", (batch_id,)
            ).fetchone()
        if row is None:
            return None
        return self._batch_from_row(row)

    def set_batch_status(self, batch_id: str, status: BatchStatus) -> None:
        completed_at = utc_now().isoformat() if status in {
            BatchStatus.COMPLETED,
            BatchStatus.FAILED,
        } else None
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE import_batches
                SET status = ?, completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (status.value, completed_at, batch_id),
            )

    def increment_batch(self, batch_id: str, outcome: str) -> None:
        columns = {
            "imported": "imported",
            "duplicate": "duplicates",
            "failed": "failed",
            "unsupported": "unsupported",
        }
        column = columns[outcome]
        with self._connect() as connection:
            connection.execute(
                f"""
                UPDATE import_batches
                SET processed = processed + 1, {column} = {column} + 1
                WHERE id = ?
                """,
                (batch_id,),
            )

    def add_import_item(
        self,
        batch_id: str,
        source_path: str,
        status: str,
        document_id: str | None,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO import_items
                (id, batch_id, source_path, status, document_id, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    batch_id,
                    source_path,
                    status,
                    document_id,
                    error,
                    utc_now().isoformat(),
                ),
            )

    def find_by_hash(self, sha256: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM documents WHERE sha256 = ?", (sha256,)
            ).fetchone()
        return row["id"] if row else None

    def get_document_status(
        self, document_id: str
    ) -> DocumentStatus | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
        return DocumentStatus(row["status"]) if row else None

    def create_identified_document(
        self,
        sha256: str,
        file_name: str,
        extension: str,
        mime_type: str,
        size_bytes: int,
        initial_title: str,
    ) -> str:
        document_id = str(uuid4())
        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO documents
                (id, sha256, file_name, extension, mime_type, size_bytes,
                 title, normalized_title, status, imported_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    sha256,
                    file_name,
                    extension,
                    mime_type,
                    size_bytes,
                    initial_title,
                    "",
                    DocumentStatus.IDENTIFIED.value,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO document_cards (document_id, updated_at)
                VALUES (?, ?)
                """,
                (document_id, now),
            )
        return document_id

    def add_source(
        self,
        document_id: str,
        root_path: str,
        source_path: str,
        relative_path: str,
        file_name: str,
        size_bytes: int,
        modified_at: datetime,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO document_sources
                (id, document_id, root_path, source_path, relative_path,
                 file_name, size_bytes, modified_at, first_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    document_id,
                    root_path,
                    source_path,
                    relative_path,
                    file_name,
                    size_bytes,
                    modified_at.isoformat(),
                    utc_now().isoformat(),
                ),
            )

    def link_space(self, document_id: str, space_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO document_spaces
                (document_id, space_id, added_at)
                VALUES (?, ?, ?)
                """,
                (document_id, space_id, utc_now().isoformat()),
            )

    def set_status(
        self,
        document_id: str,
        status: DocumentStatus,
        parse_error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE documents
                SET status = ?, parse_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (status.value, parse_error, utc_now().isoformat(), document_id),
            )

    def save_parsed(
        self,
        document_id: str,
        metadata: dict[str, Any],
        pages: list[tuple[int, str]],
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE documents SET
                    title = ?, normalized_title = ?, authors_json = ?, year = ?,
                    doi = ?, abstract = ?, journal = ?, language = ?,
                    page_count = ?, text_char_count = ?, status = ?,
                    metadata_sources_json = ?, parse_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    metadata["title"],
                    metadata["normalized_title"],
                    json.dumps(metadata["authors"], ensure_ascii=False),
                    metadata["year"],
                    metadata["doi"],
                    metadata["abstract"],
                    metadata["journal"],
                    metadata["language"],
                    len(pages),
                    sum(len(text) for _, text in pages),
                    DocumentStatus.PARSED.value,
                    json.dumps(metadata["sources"], ensure_ascii=False),
                    utc_now().isoformat(),
                    document_id,
                ),
            )
            connection.execute(
                "DELETE FROM document_pages WHERE document_id = ?", (document_id,)
            )
            connection.executemany(
                """
                INSERT INTO document_pages
                (document_id, page_number, text, char_count)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (document_id, page_number, text, len(text))
                    for page_number, text in pages
                ],
            )

    def mark_duplicate(
        self, document_id: str, duplicate_of_id: str, reason: str
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE documents
                SET duplicate_of_id = ?, duplicate_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (duplicate_of_id, reason, utc_now().isoformat(), document_id),
            )

    def find_duplicate_candidate(
        self,
        document_id: str,
        doi: str | None,
        normalized_title: str,
    ) -> tuple[str, str] | None:
        with self._connect() as connection:
            if doi:
                row = connection.execute(
                    """
                    SELECT id FROM documents
                    WHERE id != ? AND LOWER(doi) = LOWER(?) AND status != ?
                    ORDER BY imported_at LIMIT 1
                    """,
                    (document_id, doi, DocumentStatus.FAILED.value),
                ).fetchone()
                if row:
                    return row["id"], "same_doi"
            if normalized_title and len(normalized_title) >= 12:
                row = connection.execute(
                    """
                    SELECT id FROM documents
                    WHERE id != ? AND normalized_title = ? AND status != ?
                    ORDER BY imported_at LIMIT 1
                    """,
                    (
                        document_id,
                        normalized_title,
                        DocumentStatus.FAILED.value,
                    ),
                ).fetchone()
                if row:
                    return row["id"], "same_normalized_title"
                candidates = connection.execute(
                    """
                    SELECT id, normalized_title FROM documents
                    WHERE id != ? AND status != ?
                      AND LENGTH(normalized_title) >= 12
                    """,
                    (document_id, DocumentStatus.FAILED.value),
                ).fetchall()
                best_id: str | None = None
                best_score = 0.0
                for candidate in candidates:
                    score = SequenceMatcher(
                        None, normalized_title, candidate["normalized_title"]
                    ).ratio()
                    if score > best_score:
                        best_id = candidate["id"]
                        best_score = score
                if best_id and best_score >= 0.94:
                    return best_id, f"similar_title_{best_score:.2f}"
        return None

    def list_documents(
        self,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        query: str | None = None,
    ) -> list[DocumentSummary]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("d.status = ?")
            params.append(status)
        if query:
            clauses.append(
                "(LOWER(d.title) LIKE LOWER(?) OR LOWER(d.file_name) LIKE LOWER(?) OR LOWER(COALESCE(d.doi, '')) LIKE LOWER(?))"
            )
            wildcard = f"%{query}%"
            params.extend([wildcard, wildcard, wildcard])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT d.*, COUNT(s.id) AS source_count
                FROM documents d
                LEFT JOIN document_sources s ON s.document_id = d.id
                {where}
                GROUP BY d.id
                ORDER BY d.imported_at DESC
                LIMIT ? OFFSET ?
                """,
                params,
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]

    def get_document(self, document_id: str) -> DocumentDetail | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT d.*, COUNT(s.id) AS source_count
                FROM documents d
                LEFT JOIN document_sources s ON s.document_id = d.id
                WHERE d.id = ?
                GROUP BY d.id
                """,
                (document_id,),
            ).fetchone()
            if row is None:
                return None
            source_rows = connection.execute(
                """
                SELECT * FROM document_sources
                WHERE document_id = ? ORDER BY first_seen_at
                """,
                (document_id,),
            ).fetchall()
            card_row = connection.execute(
                "SELECT * FROM document_cards WHERE document_id = ?",
                (document_id,),
            ).fetchone()
        summary = self._summary_from_row(row)
        sources = [
            DocumentSource(
                id=source["id"],
                relative_path=source["relative_path"],
                file_name=source["file_name"],
                size_bytes=source["size_bytes"],
                modified_at=datetime.fromisoformat(source["modified_at"]),
            )
            for source in source_rows
        ]
        return DocumentDetail(
            **summary.model_dump(),
            abstract=row["abstract"],
            journal=row["journal"],
            metadata_sources=json.loads(row["metadata_sources_json"]),
            parse_error=row["parse_error"],
            sources=sources,
            card=self._card_from_row(card_row),
        )

    def update_card(self, document_id: str, values: dict[str, Any]) -> DocumentCard:
        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE document_cards SET
                    research_question = ?, methods = ?, datasets = ?, metrics = ?,
                    conclusions = ?, limitations = ?, keywords_json = ?,
                    notes = ?, read_status = ?, updated_at = ?
                WHERE document_id = ?
                """,
                (
                    values["research_question"],
                    values["methods"],
                    values["datasets"],
                    values["metrics"],
                    values["conclusions"],
                    values["limitations"],
                    json.dumps(values["keywords"], ensure_ascii=False),
                    values["notes"],
                    values["read_status"],
                    now,
                    document_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM document_cards WHERE document_id = ?",
                (document_id,),
            ).fetchone()
        return self._card_from_row(row)

    def clear_parsed_content(self, document_id: str) -> bool:
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            if not exists:
                return False
            connection.execute(
                "DELETE FROM document_pages WHERE document_id = ?", (document_id,)
            )
            connection.execute(
                """
                UPDATE documents
                SET status = ?, page_count = 0, text_char_count = 0,
                    parse_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    DocumentStatus.IDENTIFIED.value,
                    utc_now().isoformat(),
                    document_id,
                ),
            )
        return True

    def stats(self) -> LibraryStats:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    COUNT(*) AS documents,
                    SUM(CASE WHEN status = 'parsed' THEN 1 ELSE 0 END) AS parsed,
                    SUM(CASE WHEN duplicate_of_id IS NOT NULL THEN 1 ELSE 0 END) AS duplicates,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                    SUM(CASE WHEN status = 'unsupported' THEN 1 ELSE 0 END) AS unsupported,
                    COALESCE(SUM(page_count), 0) AS total_pages
                FROM documents
                """
            ).fetchone()
            source_row = connection.execute(
                "SELECT COUNT(*) AS sources FROM document_sources"
            ).fetchone()
        return LibraryStats(
            documents=row["documents"],
            sources=source_row["sources"],
            parsed=row["parsed"] or 0,
            duplicates=row["duplicates"] or 0,
            failed=row["failed"] or 0,
            unsupported=row["unsupported"] or 0,
            total_pages=row["total_pages"] or 0,
        )

    @staticmethod
    def _batch_from_row(row: sqlite3.Row) -> ImportBatch:
        return ImportBatch(
            id=row["id"],
            space_id=row["space_id"],
            directory_name=row["directory_name"],
            status=BatchStatus(row["status"]),
            total=row["total"],
            processed=row["processed"],
            imported=row["imported"],
            duplicates=row["duplicates"],
            failed=row["failed"],
            unsupported=row["unsupported"],
            created_at=datetime.fromisoformat(row["created_at"]),
            completed_at=(
                datetime.fromisoformat(row["completed_at"])
                if row["completed_at"]
                else None
            ),
        )

    @staticmethod
    def _summary_from_row(row: sqlite3.Row) -> DocumentSummary:
        return DocumentSummary(
            id=row["id"],
            file_name=row["file_name"],
            title=DocumentRepository._clean_metadata_text(row["title"]),
            authors=json.loads(row["authors_json"]),
            year=row["year"],
            doi=row["doi"],
            language=row["language"],
            page_count=row["page_count"],
            text_char_count=row["text_char_count"],
            status=DocumentStatus(row["status"]),
            duplicate_of_id=row["duplicate_of_id"],
            duplicate_reason=row["duplicate_reason"],
            source_count=row["source_count"],
            imported_at=datetime.fromisoformat(row["imported_at"]),
        )

    @staticmethod
    def _clean_metadata_text(value: str) -> str:
        cleaned = html.unescape(value or "")
        if "â" in cleaned or "Ã" in cleaned:
            for encoding in ("cp1252", "latin-1"):
                try:
                    cleaned = cleaned.encode(encoding).decode("utf-8")
                    break
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
        return cleaned

    @staticmethod
    def _card_from_row(row: sqlite3.Row) -> DocumentCard:
        return DocumentCard(
            document_id=row["document_id"],
            research_question=row["research_question"],
            methods=row["methods"],
            datasets=row["datasets"],
            metrics=row["metrics"],
            conclusions=row["conclusions"],
            limitations=row["limitations"],
            keywords=json.loads(row["keywords_json"]),
            notes=row["notes"],
            read_status=row["read_status"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
