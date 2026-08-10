from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from backend.schemas.permission import (
    PermissionAction,
    PermissionRecord,
    PermissionStatus,
)


class PermissionRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        # Permission requests can arrive while an import or RAG run is writing
        # to the same local SQLite database.  Wait for that short writer
        # instead of failing the user-facing import flow immediately.
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS permissions (
                    id TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    target_display TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    risks TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    decided_at TEXT
                )
                """
            )

    def create(self, record: PermissionRecord, target: str) -> PermissionRecord:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO permissions (
                    id, action, target, target_display, reason, status, risks,
                    created_at, expires_at, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.action.value,
                    target,
                    record.target_display,
                    record.reason,
                    record.status.value,
                    json.dumps(record.risks, ensure_ascii=False),
                    record.created_at.isoformat(),
                    record.expires_at.isoformat(),
                    record.decided_at.isoformat() if record.decided_at else None,
                ),
            )
        return record

    def get(self, permission_id: str) -> tuple[PermissionRecord, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM permissions WHERE id = ?", (permission_id,)
            ).fetchone()
        if row is None:
            return None
        return self._to_record(row), row["target"]

    def list_recent(self, limit: int = 50) -> list[PermissionRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM permissions ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def update_status(
        self,
        permission_id: str,
        status: PermissionStatus,
        decided_at: datetime,
    ) -> PermissionRecord | None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE permissions
                SET status = ?, decided_at = ?
                WHERE id = ?
                """,
                (status.value, decided_at.isoformat(), permission_id),
            )
        result = self.get(permission_id)
        return result[0] if result else None

    @staticmethod
    def _to_record(row: sqlite3.Row) -> PermissionRecord:
        return PermissionRecord(
            id=row["id"],
            action=PermissionAction(row["action"]),
            target_display=row["target_display"],
            reason=row["reason"],
            status=PermissionStatus(row["status"]),
            risks=json.loads(row["risks"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
            decided_at=(
                datetime.fromisoformat(row["decided_at"])
                if row["decided_at"]
                else None
            ),
        )
