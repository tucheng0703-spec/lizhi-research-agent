from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from backend.schemas.discovery import (
    AccessRoute,
    CandidateStatus,
    DiscoveryCandidate,
    DiscoverySource,
    DownloadJob,
    DownloadStatus,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class DiscoveryRepository:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self._initialize()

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
                CREATE TABLE IF NOT EXISTS discovery_searches (
                    id TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    sources_json TEXT NOT NULL,
                    filters_json TEXT NOT NULL,
                    warnings_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS discovery_candidates (
                    id TEXT PRIMARY KEY,
                    search_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    doi TEXT,
                    title TEXT NOT NULL,
                    authors_json TEXT NOT NULL DEFAULT '[]',
                    year INTEGER,
                    venue TEXT NOT NULL DEFAULT '',
                    abstract TEXT NOT NULL DEFAULT '',
                    landing_url TEXT NOT NULL DEFAULT '',
                    pdf_url TEXT,
                    access_route TEXT NOT NULL,
                    is_open_access INTEGER NOT NULL DEFAULT 0,
                    license TEXT,
                    rights_basis TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    discovered_at TEXT NOT NULL,
                    FOREIGN KEY (search_id) REFERENCES discovery_searches(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS literature_download_jobs (
                    id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    space_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    final_url TEXT NOT NULL DEFAULT '',
                    local_path TEXT NOT NULL DEFAULT '',
                    sha256 TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    rights_basis TEXT NOT NULL,
                    license TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY (candidate_id)
                        REFERENCES discovery_candidates(id)
                );

                CREATE INDEX IF NOT EXISTS idx_discovery_candidates_search
                    ON discovery_candidates(search_id);
                CREATE INDEX IF NOT EXISTS idx_discovery_candidates_doi
                    ON discovery_candidates(doi);
                CREATE INDEX IF NOT EXISTS idx_download_jobs_candidate
                    ON literature_download_jobs(candidate_id, created_at);
                """
            )

    def create_search(
        self,
        query: str,
        sources: list[str],
        filters: dict[str, object],
    ) -> str:
        search_id = str(uuid4())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO discovery_searches
                (id, query, sources_json, filters_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    search_id,
                    query,
                    json.dumps(sources, ensure_ascii=False),
                    json.dumps(filters, ensure_ascii=False),
                    utc_now().isoformat(),
                ),
            )
        return search_id

    def update_search_warnings(
        self, search_id: str, warnings: list[str]
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE discovery_searches SET warnings_json = ? WHERE id = ?
                """,
                (json.dumps(warnings, ensure_ascii=False), search_id),
            )

    def save_candidates(
        self,
        search_id: str,
        candidates: list[dict[str, object]],
    ) -> list[DiscoveryCandidate]:
        now = utc_now()
        saved: list[DiscoveryCandidate] = []
        with self._connect() as connection:
            for values in candidates:
                candidate = DiscoveryCandidate(
                    id=str(uuid4()),
                    search_id=search_id,
                    status=CandidateStatus.DISCOVERED,
                    discovered_at=now,
                    **values,
                )
                connection.execute(
                    """
                    INSERT INTO discovery_candidates
                    (id, search_id, source, external_id, doi, title,
                     authors_json, year, venue, abstract, landing_url,
                     pdf_url, access_route, is_open_access, license,
                     rights_basis, status, discovered_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?)
                    """,
                    (
                        candidate.id,
                        candidate.search_id,
                        candidate.source.value,
                        candidate.external_id,
                        candidate.doi,
                        candidate.title,
                        json.dumps(candidate.authors, ensure_ascii=False),
                        candidate.year,
                        candidate.venue,
                        candidate.abstract,
                        candidate.landing_url,
                        candidate.pdf_url,
                        candidate.access_route.value,
                        int(candidate.is_open_access),
                        candidate.license,
                        candidate.rights_basis,
                        candidate.status.value,
                        candidate.discovered_at.isoformat(),
                    ),
                )
                saved.append(candidate)
        return saved

    def get_candidate(
        self, candidate_id: str
    ) -> DiscoveryCandidate | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM discovery_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
        return self._candidate_from_row(row) if row else None

    def list_candidates(
        self, search_id: str | None = None, limit: int = 100
    ) -> list[DiscoveryCandidate]:
        with self._connect() as connection:
            if search_id:
                rows = connection.execute(
                    """
                    SELECT * FROM discovery_candidates
                    WHERE search_id = ?
                    ORDER BY discovered_at DESC LIMIT ?
                    """,
                    (search_id, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM discovery_candidates
                    ORDER BY discovered_at DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [self._candidate_from_row(row) for row in rows]

    def update_candidate_status(
        self, candidate_id: str, status: CandidateStatus
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE discovery_candidates SET status = ? WHERE id = ?",
                (status.value, candidate_id),
            )

    def create_download_job(
        self,
        candidate: DiscoveryCandidate,
        space_id: str,
        *,
        source_url: str | None = None,
        rights_basis: str | None = None,
    ) -> DownloadJob:
        job = DownloadJob(
            id=str(uuid4()),
            candidate_id=candidate.id,
            space_id=space_id,
            status=DownloadStatus.PENDING,
            source_url=source_url or candidate.pdf_url or candidate.landing_url,
            final_url="",
            local_path="",
            sha256="",
            size_bytes=0,
            rights_basis=rights_basis or candidate.rights_basis,
            license=candidate.license,
            error="",
            created_at=utc_now(),
            completed_at=None,
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO literature_download_jobs
                (id, candidate_id, space_id, status, source_url, final_url,
                 local_path, sha256, size_bytes, rights_basis, license,
                 error, created_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.id,
                    job.candidate_id,
                    job.space_id,
                    job.status.value,
                    job.source_url,
                    job.final_url,
                    job.local_path,
                    job.sha256,
                    job.size_bytes,
                    job.rights_basis,
                    job.license,
                    job.error,
                    job.created_at.isoformat(),
                    None,
                ),
            )
        return job

    def update_download_job(
        self,
        job_id: str,
        status: DownloadStatus,
        *,
        final_url: str = "",
        local_path: str = "",
        sha256: str = "",
        size_bytes: int = 0,
        error: str = "",
        completed: bool = False,
    ) -> None:
        completed_at = utc_now().isoformat() if completed else None
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE literature_download_jobs SET
                    status = ?, final_url = ?, local_path = ?, sha256 = ?,
                    size_bytes = ?, error = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (
                    status.value,
                    final_url,
                    local_path,
                    sha256,
                    size_bytes,
                    error,
                    completed_at,
                    job_id,
                ),
            )

    def get_download_job(self, job_id: str) -> DownloadJob | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM literature_download_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return DownloadJob(
            id=row["id"],
            candidate_id=row["candidate_id"],
            space_id=row["space_id"],
            status=DownloadStatus(row["status"]),
            source_url=row["source_url"],
            final_url=row["final_url"],
            local_path=row["local_path"],
            sha256=row["sha256"],
            size_bytes=row["size_bytes"],
            rights_basis=row["rights_basis"],
            license=row["license"],
            error=row["error"],
            created_at=datetime.fromisoformat(row["created_at"]),
            completed_at=(
                datetime.fromisoformat(row["completed_at"])
                if row["completed_at"]
                else None
            ),
        )

    @staticmethod
    def _candidate_from_row(row: sqlite3.Row) -> DiscoveryCandidate:
        return DiscoveryCandidate(
            id=row["id"],
            search_id=row["search_id"],
            source=DiscoverySource(row["source"]),
            external_id=row["external_id"],
            doi=row["doi"],
            title=row["title"],
            authors=json.loads(row["authors_json"]),
            year=row["year"],
            venue=row["venue"],
            abstract=row["abstract"],
            landing_url=row["landing_url"],
            pdf_url=row["pdf_url"],
            access_route=AccessRoute(row["access_route"]),
            is_open_access=bool(row["is_open_access"]),
            license=row["license"],
            rights_basis=row["rights_basis"],
            status=CandidateStatus(row["status"]),
            discovered_at=datetime.fromisoformat(row["discovered_at"]),
        )
