from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from backend.schemas.evaluation_feedback import (
    EvaluationFeedbackCreate,
    EvaluationFeedbackRecord,
    EvaluationFeedbackSummary,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class FeedbackRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS evaluation_feedback (
                    id TEXT PRIMARY KEY,
                    participant_id TEXT NOT NULL,
                    participant_name TEXT NOT NULL DEFAULT '',
                    session_id TEXT,
                    run_id TEXT,
                    task_kind TEXT NOT NULL,
                    task_success TEXT NOT NULL,
                    helpfulness INTEGER NOT NULL,
                    evidence_trust INTEGER NOT NULL,
                    ease_of_use INTEGER NOT NULL,
                    would_use_again INTEGER NOT NULL,
                    comment TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_evaluation_feedback_created
                ON evaluation_feedback(created_at DESC)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_evaluation_feedback_participant
                ON evaluation_feedback(participant_id, created_at DESC)
                """
            )

    def create(
        self,
        participant_id: str,
        payload: EvaluationFeedbackCreate,
    ) -> EvaluationFeedbackRecord:
        record = EvaluationFeedbackRecord(
            id=str(uuid4()),
            participant_id=participant_id,
            created_at=utc_now(),
            **payload.model_dump(),
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO evaluation_feedback (
                    id, participant_id, participant_name, session_id, run_id,
                    task_kind, task_success, helpfulness, evidence_trust,
                    ease_of_use, would_use_again, comment, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.participant_id,
                    record.participant_name,
                    record.session_id,
                    record.run_id,
                    record.task_kind,
                    record.task_success,
                    record.helpfulness,
                    record.evidence_trust,
                    record.ease_of_use,
                    int(record.would_use_again),
                    record.comment,
                    record.created_at.isoformat(),
                ),
            )
        return record

    def summary(self, limit: int = 30) -> EvaluationFeedbackSummary:
        with self._connect() as connection:
            totals = connection.execute(
                """
                SELECT
                    COUNT(*) AS response_count,
                    SUM(task_success = 'yes') AS full_success_count,
                    SUM(task_success = 'partial') AS partial_success_count,
                    SUM(task_success = 'no') AS failed_count,
                    AVG(helpfulness) AS average_helpfulness,
                    AVG(evidence_trust) AS average_evidence_trust,
                    AVG(ease_of_use) AS average_ease_of_use,
                    AVG(would_use_again) AS would_use_again_rate
                FROM evaluation_feedback
                """
            ).fetchone()
            rows = connection.execute(
                """
                SELECT * FROM evaluation_feedback
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return EvaluationFeedbackSummary(
            response_count=int(totals["response_count"] or 0),
            full_success_count=int(totals["full_success_count"] or 0),
            partial_success_count=int(totals["partial_success_count"] or 0),
            failed_count=int(totals["failed_count"] or 0),
            average_helpfulness=self._optional_float(
                totals["average_helpfulness"]
            ),
            average_evidence_trust=self._optional_float(
                totals["average_evidence_trust"]
            ),
            average_ease_of_use=self._optional_float(
                totals["average_ease_of_use"]
            ),
            would_use_again_rate=self._optional_float(
                totals["would_use_again_rate"]
            ),
            recent=[self._record(row) for row in rows],
        )

    @staticmethod
    def _optional_float(value: object) -> float | None:
        return round(float(value), 2) if value is not None else None

    @staticmethod
    def _record(row: sqlite3.Row) -> EvaluationFeedbackRecord:
        return EvaluationFeedbackRecord(
            id=row["id"],
            participant_id=row["participant_id"],
            participant_name=row["participant_name"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            task_kind=row["task_kind"],
            task_success=row["task_success"],
            helpfulness=int(row["helpfulness"]),
            evidence_trust=int(row["evidence_trust"]),
            ease_of_use=int(row["ease_of_use"]),
            would_use_again=bool(row["would_use_again"]),
            comment=row["comment"],
            created_at=row["created_at"],
        )
