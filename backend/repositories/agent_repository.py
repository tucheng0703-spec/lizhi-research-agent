from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any, Iterator
from uuid import uuid4

from backend.schemas.agent import (
    AgentRunTrace,
    AnswerPresentation,
    AgentCitation,
    AgentIndexStats,
    AgentMode,
    AgentPlan,
    AgentRun,
    AgentRunStatus,
    AgentSessionDetail,
    AgentSessionArchiveResult,
    AgentSessionSummary,
    AgentStep,
    AgentEvent,
    DocumentCandidate,
    EvidenceItem,
    IntentTransition,
    ResearchMemory,
    ResearchIntent,
    PendingTask,
    PendingTaskStatus,
)
from backend.agents.intent import SessionContext


def utc_now() -> datetime:
    return datetime.now(UTC)


class RepositoryBusyError(RuntimeError):
    """The bounded SQLite pool could not provide a connection in time."""


class AgentRepository:
    def __init__(
        self,
        database_path: Path,
        *,
        max_connections: int = 3,
        acquire_timeout_seconds: float = 5.0,
        busy_timeout_ms: int = 5000,
    ) -> None:
        self.database_path = database_path
        self.max_connections = max(1, max_connections)
        self.acquire_timeout_seconds = max(0.1, acquire_timeout_seconds)
        self.busy_timeout_ms = max(100, busy_timeout_ms)
        self._connection_slots = BoundedSemaphore(self.max_connections)
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        acquired = self._connection_slots.acquire(
            timeout=self.acquire_timeout_seconds
        )
        if not acquired:
            raise RepositoryBusyError(
                "SQLite 连接并发已达上限，请稍后重试"
            )
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self.database_path,
                timeout=self.busy_timeout_ms / 1000,
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            yield connection
            connection.commit()
        except Exception:
            if connection is not None:
                connection.rollback()
            raise
        finally:
            if connection is not None:
                connection.close()
            self._connection_slots.release()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    char_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(document_id, page_number, chunk_index),
                    FOREIGN KEY (document_id) REFERENCES documents(id)
                        ON DELETE CASCADE
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    document_id UNINDEXED,
                    page_number UNINDEXED,
                    chunk_index UNINDEXED,
                    title,
                    content,
                    tokenize='trigram'
                );

                CREATE TABLE IF NOT EXISTS agent_index_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    page_count INTEGER NOT NULL,
                    text_characters INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    refreshed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_runs (
                    id TEXT PRIMARY KEY,
                    session_id TEXT,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    space_id TEXT,
                    intent TEXT NOT NULL DEFAULT 'evidence_lookup',
                    intent_confidence REAL NOT NULL DEFAULT 0,
                    previous_intent TEXT,
                    intent_transition TEXT NOT NULL DEFAULT 'start',
                    switch_reason TEXT NOT NULL DEFAULT '',
                    slots_json TEXT NOT NULL DEFAULT '{}',
                    missing_slots_json TEXT NOT NULL DEFAULT '[]',
                    plan_json TEXT NOT NULL DEFAULT '{}',
                    answer TEXT NOT NULL DEFAULT '',
                    stop_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    space_id TEXT,
                    active_intent TEXT,
                    slots_json TEXT NOT NULL DEFAULT '{}',
                    memory_json TEXT NOT NULL DEFAULT '{}',
                    archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                        ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS research_memories (
                    space_id TEXT PRIMARY KEY,
                    memory_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (space_id) REFERENCES research_spaces(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS agent_steps (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    step_type TEXT NOT NULL,
                    tool_name TEXT,
                    status TEXT NOT NULL,
                    input_json TEXT NOT NULL DEFAULT '{}',
                    output_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, sequence),
                    FOREIGN KEY (run_id) REFERENCES agent_runs(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS agent_pending_tasks (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    source_run_id TEXT NOT NULL,
                    original_question TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    slots_json TEXT NOT NULL DEFAULT '{}',
                    missing_slots_json TEXT NOT NULL DEFAULT '[]',
                    space_id TEXT,
                    max_evidence INTEGER NOT NULL DEFAULT 8,
                    status TEXT NOT NULL DEFAULT 'awaiting_input',
                    resumed_by_run_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES agent_sessions(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (source_run_id) REFERENCES agent_runs(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS agent_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sequence INTEGER,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES agent_runs(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS agent_citations (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    marker INTEGER NOT NULL,
                    document_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    authors_json TEXT NOT NULL DEFAULT '[]',
                    year INTEGER,
                    doi TEXT,
                    page_number INTEGER NOT NULL,
                    quote TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(run_id, marker),
                    FOREIGN KEY (run_id) REFERENCES agent_runs(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (document_id) REFERENCES documents(id)
                );

                CREATE INDEX IF NOT EXISTS idx_rag_chunks_document
                    ON rag_chunks(document_id, page_number);
                CREATE INDEX IF NOT EXISTS idx_agent_steps_run
                    ON agent_steps(run_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_agent_runs_created
                    ON agent_runs(created_at DESC);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_task_active
                    ON agent_pending_tasks(session_id)
                    WHERE status = 'awaiting_input';
                CREATE INDEX IF NOT EXISTS idx_agent_events_run
                    ON agent_events(run_id, id);
                """
            )
            self._ensure_column(connection, "agent_runs", "session_id", "TEXT")
            self._ensure_column(connection, "agent_sessions", "space_id", "TEXT")
            self._ensure_column(
                connection,
                "agent_sessions",
                "memory_json",
                "TEXT NOT NULL DEFAULT '{}'",
            )
            self._ensure_column(
                connection,
                "agent_sessions",
                "archived",
                "INTEGER NOT NULL DEFAULT 0",
            )
            self._ensure_column(
                connection, "agent_steps", "tool_version", "TEXT"
            )
            self._ensure_column(
                connection,
                "agent_sessions",
                "evaluation_participant_id",
                "TEXT",
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_sessions_participant
                ON agent_sessions(evaluation_participant_id, updated_at DESC)
                """
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "intent",
                "TEXT NOT NULL DEFAULT 'evidence_lookup'",
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "intent_confidence",
                "REAL NOT NULL DEFAULT 0",
            )
            self._ensure_column(
                connection, "agent_runs", "previous_intent", "TEXT"
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "intent_transition",
                "TEXT NOT NULL DEFAULT 'start'",
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "switch_reason",
                "TEXT NOT NULL DEFAULT ''",
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "slots_json",
                "TEXT NOT NULL DEFAULT '{}'",
            )
            self._ensure_column(
                connection,
                "agent_runs",
                "missing_slots_json",
                "TEXT NOT NULL DEFAULT '[]'",
            )
            trace_columns = {
                "presentation_json": "TEXT NOT NULL DEFAULT '{}'",
                "trace_json": "TEXT NOT NULL DEFAULT '{}'",
                "prompt_id": "TEXT NOT NULL DEFAULT ''",
                "prompt_version": "TEXT NOT NULL DEFAULT ''",
                "intent_prompt_id": "TEXT NOT NULL DEFAULT ''",
                "prompt_hash": "TEXT NOT NULL DEFAULT ''",
                "model_name": "TEXT NOT NULL DEFAULT ''",
                "model_temperature": "REAL NOT NULL DEFAULT 0.2",
                "prompt_tokens": "INTEGER NOT NULL DEFAULT 0",
                "completion_tokens": "INTEGER NOT NULL DEFAULT 0",
                "structured_output_valid": "INTEGER NOT NULL DEFAULT 0",
                "claim_count": "INTEGER NOT NULL DEFAULT 0",
                "uncited_claim_count": "INTEGER NOT NULL DEFAULT 0",
                "repair_attempted": "INTEGER NOT NULL DEFAULT 0",
                "fallback_reason": "TEXT NOT NULL DEFAULT ''",
                "orchestrator_version": "TEXT NOT NULL DEFAULT '2.0.0'",
                "budget_json": "TEXT NOT NULL DEFAULT '{}'",
            }
            for column, definition in trace_columns.items():
                self._ensure_column(
                    connection, "agent_runs", column, definition
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_agent_runs_session
                ON agent_runs(session_id, created_at)
                """
            )
            connection.execute(
                """
                UPDATE agent_sessions
                SET space_id = (
                    SELECT r.space_id
                    FROM agent_runs r
                    WHERE r.session_id = agent_sessions.id
                      AND r.space_id IS NOT NULL
                    ORDER BY r.created_at DESC
                    LIMIT 1
                )
                WHERE space_id IS NULL
                """
            )
            self._backfill_session_memory(connection)

    @staticmethod
    def _ensure_column(
        connection: sqlite3.Connection,
        table: str,
        column: str,
        definition: str,
    ) -> None:
        columns = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if column not in columns:
            connection.execute(
                f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
            )

    @staticmethod
    def _backfill_session_memory(
        connection: sqlite3.Connection,
    ) -> None:
        rows = connection.execute(
            """
            SELECT id, slots_json, memory_json
            FROM agent_sessions
            WHERE memory_json IS NULL OR memory_json IN ('', '{}')
            """
        ).fetchall()
        for row in rows:
            slots = json.loads(row["slots_json"] or "{}")
            questions = [
                item["question"]
                for item in connection.execute(
                    """
                    SELECT question
                    FROM agent_runs
                    WHERE session_id = ?
                    ORDER BY created_at DESC
                    LIMIT 6
                    """,
                    (row["id"],),
                ).fetchall()
            ]
            questions.reverse()
            memory = ResearchMemory(
                current_topic=slots.get("topic", ""),
                research_goal=questions[0] if questions else "",
                entities=[
                    value
                    for key, value in slots.items()
                    if key != "topic" and value
                ][:20],
                recent_questions=questions,
            )
            connection.execute(
                """
                UPDATE agent_sessions
                SET memory_json = ?
                WHERE id = ?
                """,
                (memory.model_dump_json(), row["id"]),
            )

    def recover_interrupted_runs(self) -> int:
        """Close runs left non-terminal by a previous server process."""
        now = utc_now().isoformat()
        terminal_statuses = (
            AgentRunStatus.COMPLETED.value,
            AgentRunStatus.NEEDS_CLARIFICATION.value,
            AgentRunStatus.INSUFFICIENT_EVIDENCE.value,
            AgentRunStatus.RECOVERABLE_ERROR.value,
            AgentRunStatus.FAILED.value,
        )
        placeholders = ", ".join("?" for _ in terminal_statuses)
        with self._connect() as connection:
            cursor = connection.execute(
                f"""
                UPDATE agent_runs
                SET status = ?,
                    stop_reason = 'interrupted_by_restart',
                    answer = CASE
                        WHEN answer = '' THEN
                            '上一次执行因服务重启而中断，请重新发送该问题。'
                        ELSE answer
                    END,
                    completed_at = ?,
                    updated_at = ?
                WHERE completed_at IS NULL
                  AND status NOT IN ({placeholders})
                """,
                (
                    AgentRunStatus.RECOVERABLE_ERROR.value,
                    now,
                    now,
                    *terminal_statuses,
                ),
            )
            return cursor.rowcount

    def ensure_index(self) -> AgentIndexStats:
        with self._connect() as connection:
            source = connection.execute(
                """
                SELECT COUNT(*) AS pages,
                       COALESCE(SUM(char_count), 0) AS text_characters
                FROM document_pages
                """
            ).fetchone()
            state = connection.execute(
                "SELECT * FROM agent_index_state WHERE id = 1"
            ).fetchone()
        if (
            state
            and state["page_count"] == source["pages"]
            and state["text_characters"] == source["text_characters"]
        ):
            return AgentIndexStats(
                pages=state["page_count"],
                chunks=state["chunk_count"],
                text_characters=state["text_characters"],
                refreshed=False,
            )
        return self.rebuild_index()

    def rebuild_index(self) -> AgentIndexStats:
        now = utc_now().isoformat()
        with self._connect() as connection:
            pages = connection.execute(
                """
                SELECT p.document_id, p.page_number, p.text, d.title
                FROM document_pages p
                JOIN documents d ON d.id = p.document_id
                WHERE d.status = 'parsed'
                  AND d.duplicate_of_id IS NULL
                  AND LENGTH(TRIM(p.text)) > 0
                ORDER BY p.document_id, p.page_number
                """
            ).fetchall()
            connection.execute("DELETE FROM rag_chunks")
            connection.execute("DELETE FROM rag_chunks_fts")
            chunk_rows: list[tuple[Any, ...]] = []
            fts_rows: list[tuple[Any, ...]] = []
            for page in pages:
                for chunk_index, content in enumerate(
                    self._split_page(page["text"])
                ):
                    raw_id = (
                        f"{page['document_id']}:{page['page_number']}:{chunk_index}"
                    )
                    chunk_id = hashlib.sha1(
                        raw_id.encode("utf-8")
                    ).hexdigest()
                    chunk_rows.append(
                        (
                            chunk_id,
                            page["document_id"],
                            page["page_number"],
                            chunk_index,
                            content,
                            len(content),
                            now,
                        )
                    )
                    fts_rows.append(
                        (
                            chunk_id,
                            page["document_id"],
                            page["page_number"],
                            chunk_index,
                            page["title"],
                            content,
                        )
                    )
            connection.executemany(
                """
                INSERT INTO rag_chunks
                (id, document_id, page_number, chunk_index, content,
                 char_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                chunk_rows,
            )
            connection.executemany(
                """
                INSERT INTO rag_chunks_fts
                (chunk_id, document_id, page_number, chunk_index, title, content)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                fts_rows,
            )
            text_characters = sum(len(page["text"]) for page in pages)
            connection.execute(
                """
                INSERT INTO agent_index_state
                (id, page_count, text_characters, chunk_count, refreshed_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    page_count = excluded.page_count,
                    text_characters = excluded.text_characters,
                    chunk_count = excluded.chunk_count,
                    refreshed_at = excluded.refreshed_at
                """,
                (len(pages), text_characters, len(chunk_rows), now),
            )
        return AgentIndexStats(
            pages=len(pages),
            chunks=len(chunk_rows),
            text_characters=text_characters,
            refreshed=True,
        )

    def search(
        self,
        query: str,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[EvidenceItem]:
        match_query = self._build_match_query(query)
        if not match_query:
            return []
        space_join = ""
        space_clause = ""
        params: list[Any] = [match_query]
        if space_id:
            space_join = (
                "JOIN document_spaces ds ON ds.document_id = d.id"
            )
            space_clause = "AND ds.space_id = ?"
            params.append(space_id)
        # Keep a deliberately wider first-stage pool. Cross-lingual queries
        # often produce many high-BM25 Chinese fragments before an English
        # paper with the best matching title appears. Document-level reranking
        # below needs to see those candidates.
        params.append(max(limit * 12, 100))
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT f.chunk_id, f.document_id,
                       CAST(f.page_number AS INTEGER) AS page_number,
                       f.content, d.title, d.authors_json, d.year, d.doi,
                       bm25(rag_chunks_fts, 0.0, 0.0, 0.0, 0.0, 3.0, 1.0)
                           AS rank_score,
                       COALESCE((
                           SELECT relative_path
                           FROM document_sources s
                           WHERE s.document_id = d.id
                           ORDER BY first_seen_at LIMIT 1
                       ), '') AS relative_path
                FROM rag_chunks_fts f
                JOIN documents d ON d.id = f.document_id
                {space_join}
                WHERE rag_chunks_fts MATCH ?
                  AND d.status = 'parsed'
                  AND d.duplicate_of_id IS NULL
                  {space_clause}
                ORDER BY rank_score
                LIMIT ?
                """,
                params,
            ).fetchall()
        # FTS retrieves passages.  A literature-finding request also needs
        # document-level relevance: Chinese concepts such as “医生团队的作用”
        # should rank an English title containing “physicians' medical team”
        # and “affect ... performance” above a loosely related passage.
        rows = sorted(
            rows,
            key=lambda row: (
                self._title_concept_score(row["title"], query),
                float(-row["rank_score"]),
            ),
            reverse=True,
        )
        results: list[EvidenceItem] = []
        per_document: dict[str, int] = {}
        doi_documents: dict[str, str] = {}
        for row in rows:
            doi_key = (row["doi"] or "").strip().lower()
            if (
                doi_key
                and doi_key in doi_documents
                and doi_documents[doi_key] != row["document_id"]
            ):
                continue
            count = per_document.get(row["document_id"], 0)
            if count >= 3:
                continue
            quote = self._best_quote(row["content"], query)
            if not self._is_evidence_quality(quote):
                continue
            results.append(
                EvidenceItem(
                    chunk_id=row["chunk_id"],
                    document_id=row["document_id"],
                    title=self._clean_metadata_text(row["title"]),
                    authors=json.loads(row["authors_json"]),
                    year=row["year"],
                    doi=row["doi"],
                    page_number=row["page_number"],
                    quote=quote,
                    score=round(float(-row["rank_score"]), 6),
                    relative_path=row["relative_path"],
                )
            )
            per_document[row["document_id"]] = count + 1
            if doi_key:
                doi_documents.setdefault(doi_key, row["document_id"])
            if len(results) >= limit:
                break
        return results

    def locate_documents(
        self,
        query: str,
        *,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[DocumentCandidate]:
        expanded_terms = self._expand_research_terms(query)
        clauses = [
            "d.status = 'parsed'",
            "d.duplicate_of_id IS NULL",
        ]
        params: list[Any] = []
        joins = ""
        if space_id:
            joins = "JOIN document_spaces ds ON ds.document_id = d.id"
            clauses.append("ds.space_id = ?")
            params.append(space_id)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT d.id, d.title, d.abstract, d.file_name, d.language,
                       d.authors_json, d.year, d.doi,
                       COALESCE((
                           SELECT GROUP_CONCAT(page.text, ' ')
                           FROM (
                               SELECT text
                               FROM document_pages
                               WHERE document_id = d.id
                               ORDER BY page_number
                               LIMIT 12
                           ) AS page
                       ), '') AS preview_text,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 1 THEN n.name_zh END, '||'
                       ) AS level1_zh,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 2 THEN n.name_zh END, '||'
                       ) AS level2_zh,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 3 THEN n.name_zh END, '||'
                       ) AS level3_zh,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 1 THEN n.name_en END, '||'
                       ) AS level1_en,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 2 THEN n.name_en END, '||'
                       ) AS level2_en,
                       GROUP_CONCAT(
                           CASE WHEN a.level = 3 THEN n.name_en END, '||'
                       ) AS level3_en
                FROM documents d
                {joins}
                LEFT JOIN document_taxonomy_assignments a
                  ON a.document_id = d.id
                LEFT JOIN taxonomy_versions v
                  ON v.id = a.version_id AND v.status = 'published'
                LEFT JOIN taxonomy_nodes n
                  ON n.id = a.node_id AND n.version_id = v.id
                WHERE {' AND '.join(clauses)}
                GROUP BY d.id
                """,
                params,
            ).fetchall()
        ranked: list[tuple[float, list[str], sqlite3.Row]] = []
        for row in rows:
            title = self._clean_metadata_text(
                row["title"] or row["file_name"]
            )
            taxonomy_zh = self._taxonomy_path(row, "zh")
            taxonomy_en = self._taxonomy_path(row, "en")
            title_lower = title.casefold()
            abstract_lower = (row["abstract"] or "").casefold()
            preview_lower = (row["preview_text"] or "").casefold()
            taxonomy_lower = " ".join(
                [*taxonomy_zh, *taxonomy_en]
            ).casefold()
            matched: list[str] = []
            score = self._title_concept_score(title, query) * 4.0
            for term in expanded_terms:
                normalized = term.casefold()
                term_score = 0.0
                if normalized in title_lower:
                    term_score += 4.0
                if normalized in taxonomy_lower:
                    term_score += 1.7
                if normalized in abstract_lower:
                    term_score += 0.8
                if normalized in preview_lower:
                    term_score += 0.45
                if term_score:
                    matched.append(term)
                    score += term_score
            if score > 0:
                ranked.append((score, list(dict.fromkeys(matched)), row))
        ranked.sort(key=lambda item: item[0], reverse=True)
        # When a user explicitly asks for documents containing two disease
        # concepts, both concepts are mandatory filters rather than optional
        # score boosts. This prevents a generic phrase such as “文献管理” or
        # an isolated “high risk” mention from entering the shortlist.
        normalized_query = query.casefold()
        required_groups: list[tuple[str, ...]] = []
        if "糖尿病" in normalized_query or "diabetes" in normalized_query:
            required_groups.append(
                ("糖尿病", "diabetes", "diabetes mellitus")
            )
        if (
            "高血压" in normalized_query
            or "hypertension" in normalized_query
            or "high blood pressure" in normalized_query
        ):
            required_groups.append(
                ("高血压", "hypertension", "high blood pressure")
            )
        if len(required_groups) >= 2:
            ranked = [
                item
                for item in ranked
                if all(
                    any(
                        required.casefold()
                        == matched_term.casefold()
                        for required in group
                        for matched_term in item[1]
                    )
                    for group in required_groups
                )
            ]
        return [
            DocumentCandidate(
                document_id=row["id"],
                title=self._clean_metadata_text(
                    row["title"] or row["file_name"]
                ),
                authors=json.loads(row["authors_json"] or "[]"),
                year=row["year"],
                doi=row["doi"],
                language=row["language"] or "unknown",
                taxonomy_path_zh=self._taxonomy_path(row, "zh"),
                taxonomy_path_en=self._taxonomy_path(row, "en"),
                score=round(score, 4),
                matched_terms=matched[:12],
            )
            for score, matched, row in ranked[:limit]
        ]

    def deep_read_documents(
        self,
        query: str,
        document_ids: list[str],
        *,
        limit: int = 10,
    ) -> list[EvidenceItem]:
        if not document_ids:
            return []
        expanded_query = " ".join(self._expand_research_terms(query))
        placeholders = ", ".join("?" for _ in document_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT p.document_id, p.page_number, p.text,
                       d.title, d.authors_json, d.year, d.doi,
                       COALESCE((
                           SELECT relative_path
                           FROM document_sources s
                           WHERE s.document_id = d.id
                           ORDER BY first_seen_at LIMIT 1
                       ), '') AS relative_path
                FROM document_pages p
                JOIN documents d ON d.id = p.document_id
                WHERE p.document_id IN ({placeholders})
                ORDER BY p.document_id, p.page_number
                """,
                document_ids,
            ).fetchall()
        terms = [
            term.casefold()
            for term in self._expand_research_terms(query)
            if len(term) >= 2
        ]
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            text = row["text"].casefold()
            score = sum(
                min(text.count(term), 4) * (1.0 + min(len(term), 12) / 12)
                for term in terms
            )
            if row["page_number"] <= 2:
                score += 0.35
            scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        results: list[EvidenceItem] = []
        per_document: dict[str, int] = {}
        for score, row in scored:
            count = per_document.get(row["document_id"], 0)
            if count >= 2:
                continue
            quote = self._best_quote(
                row["text"],
                expanded_query or query,
                max_chars=520,
            )
            if not self._is_evidence_quality(quote):
                continue
            results.append(
                EvidenceItem(
                    chunk_id=(
                        f"deep:{row['document_id']}:{row['page_number']}"
                    ),
                    document_id=row["document_id"],
                    title=self._clean_metadata_text(row["title"]),
                    authors=json.loads(row["authors_json"] or "[]"),
                    year=row["year"],
                    doi=row["doi"],
                    page_number=row["page_number"],
                    quote=quote,
                    score=round(score, 4),
                    relative_path=row["relative_path"],
                )
            )
            per_document[row["document_id"]] = count + 1
            if len(results) >= limit:
                break
        return results

    def document_metadata_evidence(
        self,
        document_id: str,
    ) -> EvidenceItem | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT d.id, d.title, d.authors_json, d.year, d.doi,
                       p.text,
                       COALESCE((
                           SELECT relative_path
                           FROM document_sources s
                           WHERE s.document_id = d.id
                           ORDER BY first_seen_at LIMIT 1
                       ), '') AS relative_path
                FROM documents d
                JOIN document_pages p
                  ON p.document_id = d.id AND p.page_number = 1
                WHERE d.id = ?
                """,
                (document_id,),
            ).fetchone()
        if row is None:
            return None
        quote = (row["text"] or "").strip()[:1800]
        if not quote:
            return None
        return EvidenceItem(
            chunk_id=f"metadata:{row['id']}:1",
            document_id=row["id"],
            title=self._clean_metadata_text(row["title"]),
            authors=json.loads(row["authors_json"] or "[]"),
            year=row["year"],
            doi=row["doi"],
            page_number=1,
            quote=quote,
            score=100.0,
            relative_path=row["relative_path"],
        )

    def page_contains_quote(
        self, document_id: str, page_number: int, quote: str
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT text FROM document_pages
                WHERE document_id = ? AND page_number = ?
                """,
                (document_id, page_number),
            ).fetchone()
        return bool(row and quote.strip() and quote.strip() in row["text"])

    @staticmethod
    def _taxonomy_path(row: sqlite3.Row, language: str) -> list[str]:
        return [
            value
            for level in (1, 2, 3)
            if (
                value := next(
                    (
                        item
                        for item in (
                            row[f"level{level}_{language}"] or ""
                        ).split("||")
                        if item
                    ),
                    "",
                )
            )
        ]

    @staticmethod
    def _expand_research_terms(query: str) -> list[str]:
        normalized = query.casefold()
        pairs = (
            (("医疗团队", "医生团队", "医师团队"), ("medical team", "physician team", "online medical team")),
            (("患者决策", "患者选择", "择医"), ("patient decision", "patient choice", "selecting physicians")),
            (("不同群体", "患者群体", "异质性"), ("patient subgroup", "heterogeneity", "different patients")),
            (("绩效", "表现"), ("performance", "outcome")),
            (("影响", "作用", "效果"), ("impact", "effect", "affect")),
            (("糖尿病",), ("diabetes", "diabetes mellitus")),
            (("高血压",), ("hypertension", "high blood pressure")),
            (("在线医疗", "在线健康"), ("online healthcare", "online health")),
            (("信息支持",), ("informational support",)),
            (("情绪支持",), ("emotional support",)),
        )
        terms: list[str] = []
        for chinese, english in pairs:
            if any(item.casefold() in normalized for item in (*chinese, *english)):
                terms.extend((*chinese, *english))
        terms.extend(
            re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", query)
        )
        terms.extend(re.findall(r"[\u4e00-\u9fff]{2,8}", query))
        generic = {
            "我想", "分析", "内容", "文献", "论文", "一下", "这个",
            "根据", "现有", "需要", "find", "paper", "literature",
        }
        return [
            term
            for term in dict.fromkeys(terms)
            if term.casefold() not in generic
        ][:40]

    def create_session(
        self,
        title: str,
        space_id: str | None = None,
        *,
        evaluation_participant_id: str | None = None,
        inherit_space_memory: bool = True,
    ) -> SessionContext:
        session_id = str(uuid4())
        now = utc_now().isoformat()
        memory = (
            self.get_space_memory(space_id)
            if space_id and inherit_space_memory
            else ResearchMemory()
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_sessions
                (id, title, space_id, active_intent, slots_json, memory_json,
                 evaluation_participant_id, created_at, updated_at)
                VALUES (?, ?, ?, NULL, '{}', ?, ?, ?, ?)
                """,
                (
                    session_id,
                    title[:120],
                    space_id,
                    memory.model_dump_json(),
                    evaluation_participant_id,
                    now,
                    now,
                ),
            )
        return SessionContext(session_id, None, {}, memory)

    def session_belongs_to_participant(
        self,
        session_id: str,
        participant_id: str,
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM agent_sessions
                WHERE id = ? AND evaluation_participant_id = ?
                """,
                (session_id, participant_id),
            ).fetchone()
        return row is not None

    def run_belongs_to_participant(
        self,
        run_id: str,
        participant_id: str,
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM agent_runs r
                JOIN agent_sessions s ON s.id = r.session_id
                WHERE r.id = ? AND s.evaluation_participant_id = ?
                """,
                (run_id, participant_id),
            ).fetchone()
        return row is not None

    def count_participant_runs(self, participant_id: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*)
                FROM agent_runs r
                JOIN agent_sessions s ON s.id = r.session_id
                WHERE s.evaluation_participant_id = ?
                """,
                (participant_id,),
            ).fetchone()
        return int(row[0] or 0)

    def get_session(self, session_id: str) -> SessionContext | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        return SessionContext(
            session_id=row["id"],
            active_intent=(
                ResearchIntent(row["active_intent"])
                if row["active_intent"]
                else None
            ),
            slots=json.loads(row["slots_json"] or "{}"),
            memory=ResearchMemory(
                **json.loads(row["memory_json"] or "{}")
            ),
        )

    def update_session(
        self,
        session_id: str,
        intent: ResearchIntent,
        slots: dict[str, str],
        memory: ResearchMemory | None = None,
    ) -> None:
        fields = [
            "active_intent = ?",
            "slots_json = ?",
            "updated_at = ?",
        ]
        values: list[Any] = [
            intent.value,
            json.dumps(slots, ensure_ascii=False),
            utc_now().isoformat(),
        ]
        if memory is not None:
            fields.append("memory_json = ?")
            values.append(memory.model_dump_json())
        values.append(session_id)
        with self._connect() as connection:
            connection.execute(
                f"""
                UPDATE agent_sessions
                SET {', '.join(fields)}
                WHERE id = ?
                """,
                values,
            )

    def get_space_memory(self, space_id: str | None) -> ResearchMemory:
        if not space_id:
            return ResearchMemory()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT memory_json FROM research_memories WHERE space_id = ?",
                (space_id,),
            ).fetchone()
        if row is None:
            return ResearchMemory()
        return ResearchMemory(**json.loads(row["memory_json"] or "{}"))

    def update_space_memory(
        self,
        space_id: str | None,
        memory: ResearchMemory,
    ) -> None:
        if not space_id:
            return
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO research_memories
                (space_id, memory_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(space_id) DO UPDATE SET
                    memory_json = excluded.memory_json,
                    updated_at = excluded.updated_at
                """,
                (
                    space_id,
                    memory.model_dump_json(),
                    utc_now().isoformat(),
                ),
            )

    def list_sessions(
        self,
        limit: int = 50,
        space_id: str | None = None,
        evaluation_participant_id: str | None = None,
    ) -> list[AgentSessionSummary]:
        clauses = ["s.archived = 0"]
        params: list[Any] = []
        if space_id:
            clauses.append("s.space_id = ?")
            params.append(space_id)
        if evaluation_participant_id:
            clauses.append("s.evaluation_participant_id = ?")
            params.append(evaluation_participant_id)
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT s.*,
                       COUNT(r.id) AS run_count,
                       (
                           SELECT status FROM agent_runs latest
                           WHERE latest.session_id = s.id
                           ORDER BY latest.created_at DESC LIMIT 1
                       ) AS last_status
                FROM agent_sessions s
                LEFT JOIN agent_runs r ON r.session_id = s.id
                WHERE {' AND '.join(clauses)}
                GROUP BY s.id
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._session_summary(row) for row in rows]

    def get_session_detail(
        self,
        session_id: str,
        evaluation_participant_id: str | None = None,
    ) -> AgentSessionDetail | None:
        participant_clause = (
            " AND s.evaluation_participant_id = ?"
            if evaluation_participant_id
            else ""
        )
        parameters: tuple[Any, ...] = (
            (session_id, evaluation_participant_id)
            if evaluation_participant_id
            else (session_id,)
        )
        with self._connect() as connection:
            row = connection.execute(
                f"""
                SELECT s.*,
                       COUNT(r.id) AS run_count,
                       (
                           SELECT status FROM agent_runs latest
                           WHERE latest.session_id = s.id
                           ORDER BY latest.created_at DESC LIMIT 1
                       ) AS last_status
                FROM agent_sessions s
                LEFT JOIN agent_runs r ON r.session_id = s.id
                WHERE s.id = ?{participant_clause}
                GROUP BY s.id
                """,
                parameters,
            ).fetchone()
        if row is None:
            return None
        runs = list(reversed(self.list_runs(200, session_id=session_id)))
        return AgentSessionDetail(
            session=self._session_summary(row),
            memory=ResearchMemory(
                **json.loads(row["memory_json"] or "{}")
            ),
            runs=runs,
        )

    def archive_sessions(
        self,
        session_ids: list[str],
        evaluation_participant_id: str | None = None,
    ) -> AgentSessionArchiveResult:
        unique_ids = list(dict.fromkeys(session_ids))[:50]
        terminal = (
            AgentRunStatus.COMPLETED.value,
            AgentRunStatus.NEEDS_CLARIFICATION.value,
            AgentRunStatus.INSUFFICIENT_EVIDENCE.value,
            AgentRunStatus.RECOVERABLE_ERROR.value,
            AgentRunStatus.FAILED.value,
        )
        skipped_active: list[str] = []
        archived = 0
        terminal_placeholders = ", ".join("?" for _ in terminal)
        with self._connect() as connection:
            for session_id in unique_ids:
                active = connection.execute(
                    f"""
                    SELECT 1
                    FROM agent_runs
                    WHERE session_id = ?
                      AND completed_at IS NULL
                      AND status NOT IN ({terminal_placeholders})
                    LIMIT 1
                    """,
                    (session_id, *terminal),
                ).fetchone()
                if active:
                    skipped_active.append(session_id)
                    continue
                cursor = connection.execute(
                    f"""
                    UPDATE agent_sessions
                    SET archived = 1, updated_at = ?
                    WHERE id = ? AND archived = 0
                    {
                        "AND evaluation_participant_id = ?"
                        if evaluation_participant_id
                        else ""
                    }
                    """,
                    (
                        (
                            utc_now().isoformat(),
                            session_id,
                            evaluation_participant_id,
                        )
                        if evaluation_participant_id
                        else (utc_now().isoformat(), session_id)
                    ),
                )
                archived += cursor.rowcount
        return AgentSessionArchiveResult(
            requested=len(unique_ids),
            archived=archived,
            skipped_active=skipped_active,
        )

    @staticmethod
    def _session_summary(row: sqlite3.Row) -> AgentSessionSummary:
        memory = ResearchMemory(
            **json.loads(row["memory_json"] or "{}")
        )
        return AgentSessionSummary(
            id=row["id"],
            title=row["title"],
            space_id=row["space_id"],
            current_topic=memory.current_topic,
            message_count=int(row["run_count"] or 0) * 2,
            last_status=(
                AgentRunStatus(row["last_status"])
                if row["last_status"]
                else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def create_run(
        self,
        question: str,
        mode: AgentMode,
        space_id: str | None,
        session_id: str,
    ) -> str:
        run_id = str(uuid4())
        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_runs
                (id, session_id, question, status, mode, space_id,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    session_id,
                    question,
                    AgentRunStatus.RECEIVED.value,
                    mode.value,
                    space_id,
                    now,
                    now,
                ),
            )
            self._append_event(
                connection,
                run_id=run_id,
                session_id=session_id,
                event_type="run_created",
                status=AgentRunStatus.RECEIVED.value,
                payload={"question": question, "mode": mode.value},
            )
        return run_id

    def update_run(
        self,
        run_id: str,
        status: AgentRunStatus,
        *,
        plan: AgentPlan | None = None,
        answer: str | None = None,
        stop_reason: str | None = None,
        completed: bool = False,
        mode: AgentMode | None = None,
        intent: ResearchIntent | None = None,
        intent_confidence: float | None = None,
        previous_intent: ResearchIntent | None = None,
        intent_transition: IntentTransition | None = None,
        switch_reason: str | None = None,
        slots: dict[str, str] | None = None,
        missing_slots: list[str] | None = None,
        presentation: AnswerPresentation | None = None,
        trace: AgentRunTrace | None = None,
    ) -> None:
        fields = ["status = ?", "updated_at = ?"]
        values: list[Any] = [status.value, utc_now().isoformat()]
        if plan is not None:
            fields.append("plan_json = ?")
            values.append(plan.model_dump_json())
        if answer is not None:
            fields.append("answer = ?")
            values.append(answer)
        if stop_reason is not None:
            fields.append("stop_reason = ?")
            values.append(stop_reason)
        if mode is not None:
            fields.append("mode = ?")
            values.append(mode.value)
        if intent is not None:
            fields.append("intent = ?")
            values.append(intent.value)
        if intent_confidence is not None:
            fields.append("intent_confidence = ?")
            values.append(intent_confidence)
        if previous_intent is not None:
            fields.append("previous_intent = ?")
            values.append(previous_intent.value)
        if intent_transition is not None:
            fields.append("intent_transition = ?")
            values.append(intent_transition.value)
        if switch_reason is not None:
            fields.append("switch_reason = ?")
            values.append(switch_reason)
        if slots is not None:
            fields.append("slots_json = ?")
            values.append(json.dumps(slots, ensure_ascii=False))
        if missing_slots is not None:
            fields.append("missing_slots_json = ?")
            values.append(json.dumps(missing_slots, ensure_ascii=False))
        if presentation is not None:
            fields.append("presentation_json = ?")
            values.append(presentation.model_dump_json())
        if trace is not None:
            prompt = trace.prompt
            fields.extend(
                [
                    "trace_json = ?",
                    "prompt_id = ?",
                    "prompt_version = ?",
                    "intent_prompt_id = ?",
                    "prompt_hash = ?",
                    "model_name = ?",
                    "model_temperature = ?",
                    "prompt_tokens = ?",
                    "completion_tokens = ?",
                    "structured_output_valid = ?",
                    "claim_count = ?",
                    "uncited_claim_count = ?",
                    "repair_attempted = ?",
                    "fallback_reason = ?",
                    "orchestrator_version = ?",
                    "budget_json = ?",
                ]
            )
            values.extend(
                [
                    trace.model_dump_json(),
                    prompt.prompt_id,
                    prompt.prompt_version,
                    prompt.intent_prompt_id,
                    prompt.prompt_hash,
                    prompt.model_name,
                    prompt.model_temperature,
                    prompt.prompt_tokens,
                    prompt.completion_tokens,
                    int(prompt.structured_output_valid),
                    prompt.claim_count,
                    prompt.uncited_claim_count,
                    int(prompt.repair_attempted),
                    prompt.fallback_reason,
                    trace.orchestrator_version,
                    trace.budget.model_dump_json(),
                ]
            )
        if completed:
            fields.append("completed_at = ?")
            values.append(utc_now().isoformat())
        values.append(run_id)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE agent_runs SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            session_row = connection.execute(
                "SELECT session_id FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if session_row:
                self._append_event(
                    connection,
                    run_id=run_id,
                    session_id=session_row["session_id"] or run_id,
                    event_type="run_status",
                    status=status.value,
                    payload={
                        "stop_reason": stop_reason or "",
                        "completed": completed,
                    },
                )

    def add_step(
        self,
        run_id: str,
        sequence: int,
        step_type: str,
        status: str,
        input_data: dict[str, object],
        output_data: dict[str, object],
        tool_name: str | None = None,
        tool_version: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_steps
                (id, run_id, sequence, step_type, tool_name, tool_version,
                 status, input_json, output_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    run_id,
                    sequence,
                    step_type,
                    tool_name,
                    tool_version or ("1.0.0" if tool_name else None),
                    status,
                    json.dumps(input_data, ensure_ascii=False),
                    json.dumps(output_data, ensure_ascii=False),
                    utc_now().isoformat(),
                ),
            )
            session_row = connection.execute(
                "SELECT session_id FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if session_row:
                self._append_event(
                    connection,
                    run_id=run_id,
                    session_id=session_row["session_id"] or run_id,
                    event_type="step",
                    status=status,
                    sequence=sequence,
                    payload={
                        "step_type": step_type,
                        "tool_name": tool_name or "",
                        "tool_version": tool_version or "",
                        "input": input_data,
                        "output": output_data,
                    },
                )

    @staticmethod
    def _append_event(
        connection: sqlite3.Connection,
        *,
        run_id: str,
        session_id: str,
        event_type: str,
        status: str,
        payload: dict[str, object] | None = None,
        sequence: int | None = None,
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO agent_events
            (run_id, session_id, event_type, status, sequence,
             payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                session_id,
                event_type,
                status,
                sequence,
                json.dumps(payload or {}, ensure_ascii=False),
                utc_now().isoformat(),
            ),
        )
        return int(cursor.lastrowid)

    def add_event(
        self,
        run_id: str,
        event_type: str,
        status: str,
        payload: dict[str, object] | None = None,
        *,
        sequence: int | None = None,
    ) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT session_id FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"agent run not found: {run_id}")
            return self._append_event(
                connection,
                run_id=run_id,
                session_id=row["session_id"] or run_id,
                event_type=event_type,
                status=status,
                payload=payload,
                sequence=sequence,
            )

    def list_events(
        self,
        run_id: str,
        *,
        after_id: int = 0,
        limit: int = 200,
    ) -> list[AgentEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_events
                WHERE run_id = ? AND id > ?
                ORDER BY id
                LIMIT ?
                """,
                (run_id, max(0, after_id), max(1, min(limit, 500))),
            ).fetchall()
        return [
            AgentEvent(
                id=row["id"],
                run_id=row["run_id"],
                session_id=row["session_id"],
                event_type=row["event_type"],
                status=row["status"],
                sequence=row["sequence"],
                payload=json.loads(row["payload_json"] or "{}"),
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in rows
        ]

    def create_pending_task(
        self,
        *,
        session_id: str,
        source_run_id: str,
        original_question: str,
        intent: ResearchIntent,
        slots: dict[str, str],
        missing_slots: list[str],
        space_id: str | None,
        max_evidence: int,
    ) -> PendingTask:
        task_id = str(uuid4())
        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE agent_pending_tasks
                SET status = ?, updated_at = ?
                WHERE session_id = ? AND status = ?
                """,
                (
                    PendingTaskStatus.CANCELLED.value,
                    now,
                    session_id,
                    PendingTaskStatus.AWAITING_INPUT.value,
                ),
            )
            connection.execute(
                """
                INSERT INTO agent_pending_tasks
                (id, session_id, source_run_id, original_question, intent,
                 slots_json, missing_slots_json, space_id, max_evidence,
                 status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    session_id,
                    source_run_id,
                    original_question,
                    intent.value,
                    json.dumps(slots, ensure_ascii=False),
                    json.dumps(missing_slots, ensure_ascii=False),
                    space_id,
                    max_evidence,
                    PendingTaskStatus.AWAITING_INPUT.value,
                    now,
                    now,
                ),
            )
            self._append_event(
                connection,
                run_id=source_run_id,
                session_id=session_id,
                event_type="pending_task",
                status=PendingTaskStatus.AWAITING_INPUT.value,
                payload={
                    "pending_task_id": task_id,
                    "intent": intent.value,
                    "missing_slots": missing_slots,
                },
            )
        task = self.get_active_pending_task(session_id)
        if task is None:
            raise RuntimeError("PendingTask 创建后无法读取")
        return task

    def get_active_pending_task(self, session_id: str) -> PendingTask | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM agent_pending_tasks
                WHERE session_id = ? AND status = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (session_id, PendingTaskStatus.AWAITING_INPUT.value),
            ).fetchone()
        return self._pending_task(row) if row else None

    def resume_pending_task(self, task_id: str, run_id: str) -> None:
        now = utc_now().isoformat()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM agent_pending_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"pending task not found: {task_id}")
            connection.execute(
                """
                UPDATE agent_pending_tasks
                SET status = ?, resumed_by_run_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (PendingTaskStatus.RESUMED.value, run_id, now, task_id),
            )
            self._append_event(
                connection,
                run_id=run_id,
                session_id=row["session_id"],
                event_type="pending_task",
                status=PendingTaskStatus.RESUMED.value,
                payload={
                    "pending_task_id": task_id,
                    "source_run_id": row["source_run_id"],
                    "missing_slots": json.loads(
                        row["missing_slots_json"] or "[]"
                    ),
                },
            )

    def cancel_active_pending_task(
        self, session_id: str, run_id: str
    ) -> None:
        now = utc_now().isoformat()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_pending_tasks
                WHERE session_id = ? AND status = ?
                """,
                (session_id, PendingTaskStatus.AWAITING_INPUT.value),
            ).fetchall()
            for row in rows:
                connection.execute(
                    """
                    UPDATE agent_pending_tasks
                    SET status = ?, updated_at = ? WHERE id = ?
                    """,
                    (PendingTaskStatus.CANCELLED.value, now, row["id"]),
                )
                self._append_event(
                    connection,
                    run_id=run_id,
                    session_id=session_id,
                    event_type="pending_task",
                    status=PendingTaskStatus.CANCELLED.value,
                    payload={"pending_task_id": row["id"]},
                )

    def complete_resumed_pending_task(self, run_id: str) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent_pending_tasks
                WHERE resumed_by_run_id = ? AND status = ?
                """,
                (run_id, PendingTaskStatus.RESUMED.value),
            ).fetchall()
            now = utc_now().isoformat()
            for row in rows:
                connection.execute(
                    """
                    UPDATE agent_pending_tasks
                    SET status = ?, updated_at = ? WHERE id = ?
                    """,
                    (PendingTaskStatus.COMPLETED.value, now, row["id"]),
                )
                self._append_event(
                    connection,
                    run_id=run_id,
                    session_id=row["session_id"],
                    event_type="pending_task",
                    status=PendingTaskStatus.COMPLETED.value,
                    payload={"pending_task_id": row["id"]},
                )

    @staticmethod
    def _pending_task(row: sqlite3.Row) -> PendingTask:
        return PendingTask(
            id=row["id"],
            session_id=row["session_id"],
            source_run_id=row["source_run_id"],
            original_question=row["original_question"],
            intent=ResearchIntent(row["intent"]),
            slots=json.loads(row["slots_json"] or "{}"),
            missing_slots=json.loads(row["missing_slots_json"] or "[]"),
            space_id=row["space_id"],
            max_evidence=int(row["max_evidence"] or 8),
            status=PendingTaskStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            resumed_by_run_id=row["resumed_by_run_id"],
        )

    def save_citations(
        self, run_id: str, citations: list[AgentCitation]
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM agent_citations WHERE run_id = ?", (run_id,)
            )
            connection.executemany(
                """
                INSERT INTO agent_citations
                (id, run_id, marker, document_id, title, authors_json, year,
                 doi, page_number, quote, relative_path, verified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(uuid4()),
                        run_id,
                        item.marker,
                        item.document_id,
                        item.title,
                        json.dumps(item.authors, ensure_ascii=False),
                        item.year,
                        item.doi,
                        item.page_number,
                        item.quote,
                        item.relative_path,
                        int(item.verified),
                    )
                    for item in citations
                ],
            )

    def get_run(self, run_id: str) -> AgentRun | None:
        with self._connect() as connection:
            run = connection.execute(
                "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not run:
                return None
            step_rows = connection.execute(
                """
                SELECT * FROM agent_steps
                WHERE run_id = ? ORDER BY sequence
                """,
                (run_id,),
            ).fetchall()
            citation_rows = connection.execute(
                """
                SELECT * FROM agent_citations
                WHERE run_id = ? ORDER BY marker
                """,
                (run_id,),
            ).fetchall()
        plan_data = json.loads(run["plan_json"] or "{}")
        if not plan_data:
            plan_data = {
                "goal": run["question"],
                "workflow": "evidence_lookup",
                "search_queries": [],
                "success_criteria": [],
                "stopping_rules": [],
            }
        return AgentRun(
            id=run["id"],
            session_id=run["session_id"] or run["id"],
            question=run["question"],
            status=AgentRunStatus(run["status"]),
            mode=AgentMode(run["mode"]),
            intent=ResearchIntent(run["intent"] or "evidence_lookup"),
            intent_confidence=float(run["intent_confidence"] or 0),
            previous_intent=(
                ResearchIntent(run["previous_intent"])
                if run["previous_intent"]
                else None
            ),
            intent_transition=IntentTransition(
                run["intent_transition"] or "start"
            ),
            switch_reason=run["switch_reason"] or "",
            slots=json.loads(run["slots_json"] or "{}"),
            missing_slots=json.loads(run["missing_slots_json"] or "[]"),
            plan=AgentPlan(**plan_data),
            answer=run["answer"],
            stop_reason=run["stop_reason"],
            citations=[
                AgentCitation(
                    marker=row["marker"],
                    document_id=row["document_id"],
                    title=row["title"],
                    authors=json.loads(row["authors_json"]),
                    year=row["year"],
                    doi=row["doi"],
                    page_number=row["page_number"],
                    quote=row["quote"],
                    relative_path=row["relative_path"],
                    verified=bool(row["verified"]),
                )
                for row in citation_rows
            ],
            presentation=AnswerPresentation(
                **json.loads(run["presentation_json"] or "{}")
            ),
            trace=AgentRunTrace(
                **json.loads(run["trace_json"] or "{}")
            ),
            steps=[
                AgentStep(
                    sequence=row["sequence"],
                    step_type=row["step_type"],
                    tool_name=row["tool_name"],
                    tool_version=row["tool_version"],
                    status=row["status"],
                    input=json.loads(row["input_json"]),
                    output=json.loads(row["output_json"]),
                    created_at=datetime.fromisoformat(row["created_at"]),
                )
                for row in step_rows
            ],
            created_at=datetime.fromisoformat(run["created_at"]),
            completed_at=(
                datetime.fromisoformat(run["completed_at"])
                if run["completed_at"]
                else None
            ),
        )

    def get_run_space_id(self, run_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT space_id FROM agent_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return row["space_id"] if row else None

    def list_runs(
        self,
        limit: int = 25,
        session_id: str | None = None,
        evaluation_participant_id: str | None = None,
    ) -> list[AgentRun]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if session_id:
            clauses.append("r.session_id = ?")
            parameters.append(session_id)
        if evaluation_participant_id:
            clauses.append("s.evaluation_participant_id = ?")
            parameters.append(evaluation_participant_id)
        where_clause = (
            f"WHERE {' AND '.join(clauses)}" if clauses else ""
        )
        parameters.append(limit)
        with self._connect() as connection:
            ids = [
                row["id"]
                for row in connection.execute(
                    f"""
                    SELECT r.id
                    FROM agent_runs r
                    LEFT JOIN agent_sessions s ON s.id = r.session_id
                    {where_clause}
                    ORDER BY r.created_at DESC LIMIT ?
                    """,
                    parameters,
                ).fetchall()
            ]
        return [run for run_id in ids if (run := self.get_run(run_id))]

    @staticmethod
    def _split_page(
        text: str, max_chars: int = 1400, overlap: int = 180
    ) -> list[str]:
        cleaned = re.sub(r"\n{3,}", "\n\n", text).strip()
        if not cleaned:
            return []
        chunks: list[str] = []
        start = 0
        while start < len(cleaned):
            end = min(start + max_chars, len(cleaned))
            if end < len(cleaned):
                boundary = max(
                    cleaned.rfind("\n", start + 700, end),
                    cleaned.rfind("。", start + 700, end),
                    cleaned.rfind(". ", start + 700, end),
                )
                if boundary > start:
                    end = boundary + 1
            chunk = cleaned[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if end >= len(cleaned):
                break
            start = max(end - overlap, start + 1)
        return chunks

    @staticmethod
    def _build_match_query(query: str) -> str:
        ascii_terms = [
            term.lower()
            for term in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", query)
        ]
        cjk_groups = re.findall(r"[\u4e00-\u9fff]{3,}", query)
        cjk_terms: list[str] = []
        for group in cjk_groups:
            cjk_terms.extend(
                group[index : index + 3]
                for index in range(0, len(group) - 2)
            )
        terms = list(dict.fromkeys(ascii_terms + cjk_terms))[:40]
        return " OR ".join(f'"{term.replace(chr(34), "")}"' for term in terms)

    @classmethod
    def _title_concept_score(cls, title: str, query: str) -> float:
        """Cross-lingual title boost for literature-discovery questions."""
        normalized_title = cls._clean_metadata_text(title).lower()
        normalized_query = query.lower()
        concepts = (
            (
                ("医生团队", "医疗团队", "医师团队"),
                ("physician team", "physicians' medical team", "medical team"),
            ),
            (
                ("医生", "医师"),
                ("physician", "physicians", "doctor", "doctors"),
            ),
            (
                ("作用", "影响", "效果"),
                ("affect", "effect", "impact", "influence"),
            ),
            (
                ("表现", "绩效"),
                ("performance", "outcome"),
            ),
            (
                ("加入", "参与"),
                ("join", "joining", "participation"),
            ),
            (
                ("在线医疗", "互联网医疗"),
                ("online healthcare", "online medical"),
            ),
            (
                ("风险", "疾病"),
                ("risk", "disease"),
            ),
        )
        score = 0.0
        for chinese_terms, title_terms in concepts:
            query_mentions = any(term in normalized_query for term in chinese_terms)
            query_mentions = query_mentions or any(
                term in normalized_query for term in title_terms
            )
            if query_mentions and any(
                term in normalized_title for term in (*chinese_terms, *title_terms)
            ):
                score += 1.0
        # Complete phrases are more discriminative than isolated words.
        query_mentions_team = any(
            term in normalized_query
            for term in (
                "医生团队",
                "医疗团队",
                "医师团队",
                "medical team",
                "physician team",
            )
        )
        if query_mentions_team and (
            "medical team" in normalized_title
            or "physician team" in normalized_title
            or "医生团队" in normalized_title
        ):
            score += 0.75
        if (
            ("medical team" in normalized_title or "physician team" in normalized_title)
            and any(term in normalized_title for term in ("join", "joining"))
            and any(term in normalized_title for term in ("performance", "outcome"))
            and any(term in normalized_query for term in ("作用", "影响", "效果", "performance"))
        ):
            # A factor → outcome title is a stronger match for a question
            # asking what a team “does” than a paper that merely mentions
            # teams in a patient-choice context.
            score += 1.25
        return score

    @staticmethod
    def _clean_metadata_text(value: str) -> str:
        cleaned = html.unescape(value or "")
        # Some PDF metadata contains UTF-8 bytes decoded as latin-1 before
        # being stored (for example â€™). Repair only when the marker exists.
        if "â" in cleaned or "Ã" in cleaned:
            for encoding in ("cp1252", "latin-1"):
                try:
                    cleaned = cleaned.encode(encoding).decode("utf-8")
                    break
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
        return cleaned

    @staticmethod
    def _best_quote(content: str, query: str, max_chars: int = 360) -> str:
        terms = [
            term.lower()
            for term in re.findall(
                r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{3,}",
                query,
            )
        ]
        lower = content.lower()
        candidates: list[tuple[int, int, int]] = []
        for term in terms:
            start_at = 0
            while True:
                position = lower.find(term, start_at)
                if position < 0:
                    break
                window_start = max(0, position - max_chars // 3)
                window_end = min(len(content), window_start + max_chars)
                window = lower[window_start:window_end]
                coverage = sum(1 for item in terms if item in window)
                candidates.append((coverage, len(term), position))
                start_at = position + 1
        center = (
            max(candidates, key=lambda item: (item[0], item[1]))[2]
            if candidates
            else 0
        )
        start = max(0, center - max_chars // 3)
        end = min(len(content), start + max_chars)
        left_boundary = max(
            content.rfind("。", max(0, start - 120), start),
            content.rfind(". ", max(0, start - 120), start),
            content.rfind("！", max(0, start - 120), start),
            content.rfind("？", max(0, start - 120), start),
        )
        if left_boundary >= 0:
            start = left_boundary + 1
        right_candidates = [
            boundary
            for boundary in (
                content.find("。", end),
                content.find(". ", end),
                content.find("！", end),
                content.find("？", end),
            )
            if 0 <= boundary <= end + 120
        ]
        if right_candidates:
            end = min(right_candidates) + 1
        return content[start:end].strip()

    @staticmethod
    def _is_evidence_quality(quote: str) -> bool:
        information_characters = sum(
            character.isalnum() for character in quote
        )
        if information_characters < 24:
            return False
        lower = quote.lower()
        years = len(re.findall(r"\b(?:19|20)\d{2}\b", quote))
        numbered_references = len(re.findall(r"(?:^|\n)\s*\d+\.", quote))
        if years >= 3 and (
            numbered_references >= 2
            or lower.count(" et al") >= 2
            or lower.count("doi") >= 2
        ):
            return False
        if lower.lstrip().startswith(("references", "参考文献")):
            return False
        return True
