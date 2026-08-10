from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


def utc_now() -> datetime:
    return datetime.now(UTC)


class ClassificationRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS taxonomy_versions (
                    id TEXT PRIMARY KEY,
                    space_id TEXT NOT NULL,
                    version_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    classifier_version TEXT NOT NULL,
                    document_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    published_at TEXT,
                    UNIQUE(space_id, version_key),
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS taxonomy_nodes (
                    id TEXT PRIMARY KEY,
                    version_id TEXT NOT NULL,
                    parent_id TEXT,
                    code TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    name_zh TEXT NOT NULL,
                    name_en TEXT NOT NULL,
                    description_zh TEXT NOT NULL DEFAULT '',
                    description_en TEXT NOT NULL DEFAULT '',
                    keywords_zh_json TEXT NOT NULL DEFAULT '[]',
                    keywords_en_json TEXT NOT NULL DEFAULT '[]',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(version_id, code),
                    FOREIGN KEY (version_id) REFERENCES taxonomy_versions(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (parent_id) REFERENCES taxonomy_nodes(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS document_taxonomy_assignments (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    space_id TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    assignment_type TEXT NOT NULL DEFAULT 'primary',
                    score REAL NOT NULL,
                    confidence REAL NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    classifier_version TEXT NOT NULL,
                    reviewed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE(document_id, space_id, version_id, level),
                    FOREIGN KEY (document_id) REFERENCES documents(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (version_id) REFERENCES taxonomy_versions(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (node_id) REFERENCES taxonomy_nodes(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS classification_runs (
                    id TEXT PRIMARY KEY,
                    space_id TEXT NOT NULL,
                    version_id TEXT NOT NULL,
                    classifier_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_documents INTEGER NOT NULL,
                    classified_documents INTEGER NOT NULL,
                    low_confidence_documents INTEGER NOT NULL,
                    language_counts_json TEXT NOT NULL DEFAULT '{}',
                    leaf_counts_json TEXT NOT NULL DEFAULT '{}',
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (version_id) REFERENCES taxonomy_versions(id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_taxonomy_nodes_parent
                    ON taxonomy_nodes(version_id, parent_id, sort_order);
                CREATE INDEX IF NOT EXISTS idx_taxonomy_assignment_node
                    ON document_taxonomy_assignments(
                        version_id, node_id, document_id
                    );
                CREATE INDEX IF NOT EXISTS idx_taxonomy_assignment_document
                    ON document_taxonomy_assignments(
                        document_id, space_id, version_id
                    );
                """
            )

    def list_documents_for_space(self, space_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT d.id, d.title, d.abstract, d.language, d.file_name,
                       d.authors_json, d.year, d.doi,
                       COALESCE(
                           (
                               SELECT GROUP_CONCAT(page.text, ' ')
                               FROM (
                                   SELECT text
                                   FROM document_pages
                                   WHERE document_id = d.id
                                   ORDER BY page_number
                                   LIMIT 12
                               ) AS page
                           ),
                           ''
                       ) AS full_text
                FROM documents d
                JOIN document_spaces ds ON ds.document_id = d.id
                WHERE ds.space_id = ?
                  AND d.duplicate_of_id IS NULL
                  AND d.status != 'failed'
                ORDER BY d.imported_at, d.id
                """,
                (space_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def replace_taxonomy(
        self,
        *,
        space_id: str,
        version_key: str,
        classifier_version: str,
        nodes: list[dict[str, Any]],
        assignments: list[dict[str, Any]],
        language_counts: dict[str, int],
        leaf_counts: dict[str, int],
        low_confidence_documents: int,
    ) -> tuple[str, str, datetime]:
        now = utc_now()
        version_id = str(uuid4())
        run_id = str(uuid4())
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT id FROM taxonomy_versions
                WHERE space_id = ? AND version_key = ?
                """,
                (space_id, version_key),
            ).fetchone()
            if existing:
                connection.execute(
                    "DELETE FROM taxonomy_versions WHERE id = ?",
                    (existing["id"],),
                )
            connection.execute(
                """
                INSERT INTO taxonomy_versions
                (id, space_id, version_key, status, classifier_version,
                 document_count, created_at, published_at)
                VALUES (?, ?, ?, 'published', ?, ?, ?, ?)
                """,
                (
                    version_id,
                    space_id,
                    version_key,
                    classifier_version,
                    len({item["document_id"] for item in assignments}),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            node_ids: dict[str, str] = {}
            for node in nodes:
                node_id = str(uuid4())
                node_ids[node["code"]] = node_id
                parent_id = (
                    node_ids[node["parent_code"]]
                    if node.get("parent_code")
                    else None
                )
                connection.execute(
                    """
                    INSERT INTO taxonomy_nodes
                    (id, version_id, parent_id, code, level, name_zh, name_en,
                     description_zh, description_en, keywords_zh_json,
                     keywords_en_json, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        node_id,
                        version_id,
                        parent_id,
                        node["code"],
                        node["level"],
                        node["name_zh"],
                        node["name_en"],
                        node.get("description_zh", ""),
                        node.get("description_en", ""),
                        json.dumps(node.get("keywords_zh", []), ensure_ascii=False),
                        json.dumps(node.get("keywords_en", []), ensure_ascii=False),
                        node.get("sort_order", 0),
                    ),
                )
            for assignment in assignments:
                for level, code in enumerate(assignment["path_codes"], start=1):
                    connection.execute(
                        """
                        INSERT INTO document_taxonomy_assignments
                        (id, document_id, space_id, version_id, node_id, level,
                         assignment_type, score, confidence, evidence_json,
                         classifier_version, reviewed, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'primary', ?, ?, ?, ?, 0, ?)
                        """,
                        (
                            str(uuid4()),
                            assignment["document_id"],
                            space_id,
                            version_id,
                            node_ids[code],
                            level,
                            assignment["scores"][level - 1],
                            assignment["confidence"],
                            json.dumps(
                                assignment["evidence"], ensure_ascii=False
                            ),
                            classifier_version,
                            now.isoformat(),
                        ),
                    )
            connection.execute(
                """
                INSERT INTO classification_runs
                (id, space_id, version_id, classifier_version, status,
                 total_documents, classified_documents,
                 low_confidence_documents, language_counts_json,
                 leaf_counts_json, started_at, completed_at)
                VALUES (?, ?, ?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    space_id,
                    version_id,
                    classifier_version,
                    len({item["document_id"] for item in assignments}),
                    len({item["document_id"] for item in assignments}),
                    low_confidence_documents,
                    json.dumps(language_counts, ensure_ascii=False),
                    json.dumps(leaf_counts, ensure_ascii=False),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        return version_id, run_id, now

    def active_tree(self, space_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            version = connection.execute(
                """
                SELECT * FROM taxonomy_versions
                WHERE space_id = ? AND status = 'published'
                ORDER BY published_at DESC LIMIT 1
                """,
                (space_id,),
            ).fetchone()
            if version is None:
                return None
            nodes = connection.execute(
                """
                SELECT n.*, COUNT(DISTINCT a.document_id) AS document_count
                FROM taxonomy_nodes n
                LEFT JOIN document_taxonomy_assignments a
                  ON a.node_id = n.id AND a.version_id = n.version_id
                WHERE n.version_id = ?
                GROUP BY n.id
                ORDER BY n.level, n.sort_order, n.name_zh
                """,
                (version["id"],),
            ).fetchall()
        return {"version": dict(version), "nodes": [dict(row) for row in nodes]}

    def documents_for_node(
        self,
        space_id: str,
        node_code: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._connect() as connection:
            version = connection.execute(
                """
                SELECT id
                FROM taxonomy_versions
                WHERE space_id = ? AND status = 'published'
                ORDER BY published_at DESC LIMIT 1
                """,
                (space_id,),
            ).fetchone()
            if version is None:
                return []
            rows = connection.execute(
                """
                SELECT d.id, d.title, d.file_name, d.language,
                       d.authors_json, d.year, d.doi, a.confidence
                FROM document_taxonomy_assignments a
                JOIN taxonomy_nodes n ON n.id = a.node_id
                JOIN documents d ON d.id = a.document_id
                WHERE a.version_id = ?
                  AND a.space_id = ?
                  AND n.code = ?
                ORDER BY a.confidence DESC, d.title
                LIMIT ?
                """,
                (version["id"], space_id, node_code, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def document_classification(
        self, document_id: str, space_id: str
    ) -> dict[str, Any] | None:
        with self._connect() as connection:
            version = connection.execute(
                """
                SELECT * FROM taxonomy_versions
                WHERE space_id = ? AND status = 'published'
                ORDER BY published_at DESC LIMIT 1
                """,
                (space_id,),
            ).fetchone()
            if version is None:
                return None
            rows = connection.execute(
                """
                SELECT a.*, n.name_zh, n.name_en, n.code
                FROM document_taxonomy_assignments a
                JOIN taxonomy_nodes n ON n.id = a.node_id
                WHERE a.document_id = ? AND a.space_id = ?
                  AND a.version_id = ?
                ORDER BY a.level
                """,
                (document_id, space_id, version["id"]),
            ).fetchall()
        if not rows:
            return None
        return {
            "version": dict(version),
            "rows": [dict(row) for row in rows],
        }
