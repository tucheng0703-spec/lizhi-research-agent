from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from backend.schemas.task import (
    EvaluationCaseResult,
    EvaluationMetrics,
    EvaluationRun,
    ResearchTask,
    ResearchTaskStatus,
    ResearchTaskStep,
    ResearchTaskStepStatus,
    ResearchTaskType,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class TaskRepository:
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
                CREATE TABLE IF NOT EXISTS research_tasks (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    space_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_rationale TEXT NOT NULL,
                    success_criteria_json TEXT NOT NULL,
                    stopping_rules_json TEXT NOT NULL,
                    artifact_markdown TEXT NOT NULL DEFAULT '',
                    stop_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS research_task_steps (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL,
                    agent_run_id TEXT,
                    result_summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    UNIQUE(task_id, sequence),
                    FOREIGN KEY (task_id) REFERENCES research_tasks(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (agent_run_id) REFERENCES agent_runs(id)
                        ON DELETE SET NULL
                );

                CREATE TABLE IF NOT EXISTS evaluation_runs (
                    id TEXT PRIMARY KEY,
                    dataset_name TEXT NOT NULL,
                    dataset_version TEXT NOT NULL,
                    space_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS evaluation_case_results (
                    id TEXT PRIMARY KEY,
                    evaluation_run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    case_id TEXT NOT NULL,
                    agent_run_id TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    FOREIGN KEY (evaluation_run_id)
                        REFERENCES evaluation_runs(id) ON DELETE CASCADE,
                    FOREIGN KEY (agent_run_id) REFERENCES agent_runs(id)
                        ON DELETE CASCADE
                );
                """
            )

    def create_task(
        self,
        *,
        goal: str,
        task_type: ResearchTaskType,
        space_id: str,
        plan_rationale: str,
        success_criteria: list[str],
        stopping_rules: list[str],
        steps: list[tuple[str, str]],
    ) -> str:
        task_id = str(uuid4())
        now = utc_now().isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO research_tasks
                (id, goal, task_type, space_id, status, plan_rationale,
                 success_criteria_json, stopping_rules_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    goal,
                    task_type.value,
                    space_id,
                    ResearchTaskStatus.PLANNED.value,
                    plan_rationale,
                    json.dumps(success_criteria, ensure_ascii=False),
                    json.dumps(stopping_rules, ensure_ascii=False),
                    now,
                ),
            )
            connection.executemany(
                """
                INSERT INTO research_task_steps
                (id, task_id, sequence, name, question, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(uuid4()),
                        task_id,
                        sequence,
                        name,
                        question,
                        ResearchTaskStepStatus.PENDING.value,
                        now,
                    )
                    for sequence, (name, question) in enumerate(steps, start=1)
                ],
            )
        return task_id

    def update_task(
        self,
        task_id: str,
        status: ResearchTaskStatus,
        *,
        artifact_markdown: str | None = None,
        stop_reason: str | None = None,
        completed: bool = False,
    ) -> None:
        fields = ["status = ?"]
        values: list[object] = [status.value]
        if artifact_markdown is not None:
            fields.append("artifact_markdown = ?")
            values.append(artifact_markdown)
        if stop_reason is not None:
            fields.append("stop_reason = ?")
            values.append(stop_reason)
        if completed:
            fields.append("completed_at = ?")
            values.append(utc_now().isoformat())
        values.append(task_id)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE research_tasks SET {', '.join(fields)} WHERE id = ?",
                values,
            )

    def update_step(
        self,
        step_id: str,
        status: ResearchTaskStepStatus,
        *,
        agent_run_id: str | None = None,
        result_summary: str | None = None,
        completed: bool = False,
    ) -> None:
        fields = ["status = ?"]
        values: list[object] = [status.value]
        if agent_run_id is not None:
            fields.append("agent_run_id = ?")
            values.append(agent_run_id)
        if result_summary is not None:
            fields.append("result_summary = ?")
            values.append(result_summary)
        if completed:
            fields.append("completed_at = ?")
            values.append(utc_now().isoformat())
        values.append(step_id)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE research_task_steps SET {', '.join(fields)} "
                "WHERE id = ?",
                values,
            )

    def get_task(self, task_id: str) -> ResearchTask | None:
        with self._connect() as connection:
            task = connection.execute(
                "SELECT * FROM research_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task is None:
                return None
            steps = connection.execute(
                """
                SELECT * FROM research_task_steps
                WHERE task_id = ? ORDER BY sequence
                """,
                (task_id,),
            ).fetchall()
        return ResearchTask(
            id=task["id"],
            goal=task["goal"],
            task_type=ResearchTaskType(task["task_type"]),
            space_id=task["space_id"],
            status=ResearchTaskStatus(task["status"]),
            plan_rationale=task["plan_rationale"],
            success_criteria=json.loads(task["success_criteria_json"]),
            stopping_rules=json.loads(task["stopping_rules_json"]),
            steps=[
                ResearchTaskStep(
                    id=row["id"],
                    sequence=row["sequence"],
                    name=row["name"],
                    question=row["question"],
                    status=ResearchTaskStepStatus(row["status"]),
                    agent_run_id=row["agent_run_id"],
                    result_summary=row["result_summary"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    completed_at=(
                        datetime.fromisoformat(row["completed_at"])
                        if row["completed_at"] else None
                    ),
                )
                for row in steps
            ],
            artifact_markdown=task["artifact_markdown"],
            stop_reason=task["stop_reason"],
            created_at=datetime.fromisoformat(task["created_at"]),
            completed_at=(
                datetime.fromisoformat(task["completed_at"])
                if task["completed_at"] else None
            ),
        )

    def list_tasks(self, limit: int = 25) -> list[ResearchTask]:
        with self._connect() as connection:
            ids = [
                row["id"]
                for row in connection.execute(
                    """
                    SELECT id FROM research_tasks
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            ]
        return [task for task_id in ids if (task := self.get_task(task_id))]

    def create_evaluation(
        self, dataset_name: str, dataset_version: str, space_id: str
    ) -> str:
        evaluation_id = str(uuid4())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO evaluation_runs
                (id, dataset_name, dataset_version, space_id, status,
                 created_at)
                VALUES (?, ?, ?, ?, 'running', ?)
                """,
                (
                    evaluation_id,
                    dataset_name,
                    dataset_version,
                    space_id,
                    utc_now().isoformat(),
                ),
            )
        return evaluation_id

    def complete_evaluation(
        self,
        evaluation_id: str,
        metrics: EvaluationMetrics,
        results: list[EvaluationCaseResult],
    ) -> None:
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO evaluation_case_results
                (id, evaluation_run_id, sequence, case_id, agent_run_id,
                 result_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(uuid4()),
                        evaluation_id,
                        sequence,
                        result.case_id,
                        result.agent_run_id,
                        result.model_dump_json(),
                    )
                    for sequence, result in enumerate(results, start=1)
                ],
            )
            connection.execute(
                """
                UPDATE evaluation_runs
                SET status = 'completed', metrics_json = ?, completed_at = ?
                WHERE id = ?
                """,
                (
                    metrics.model_dump_json(),
                    utc_now().isoformat(),
                    evaluation_id,
                ),
            )

    def get_evaluation(self, evaluation_id: str) -> EvaluationRun | None:
        with self._connect() as connection:
            run = connection.execute(
                "SELECT * FROM evaluation_runs WHERE id = ?",
                (evaluation_id,),
            ).fetchone()
            if run is None:
                return None
            rows = connection.execute(
                """
                SELECT result_json FROM evaluation_case_results
                WHERE evaluation_run_id = ? ORDER BY sequence
                """,
                (evaluation_id,),
            ).fetchall()
        metrics_data = json.loads(run["metrics_json"] or "{}")
        if not metrics_data:
            metrics_data = {
                "case_count": 0,
                "passed_cases": 0,
                "pass_rate": 0,
                "intent_accuracy": 0,
                "status_accuracy": 0,
                "transition_accuracy": 0,
                "citation_requirement_rate": 0,
                "citation_validity_rate": 0,
                "evidence_term_recall": 0,
                "forbidden_term_safety_rate": 0,
                "overall_score": 0,
            }
        return EvaluationRun(
            id=run["id"],
            dataset_name=run["dataset_name"],
            dataset_version=run["dataset_version"],
            space_id=run["space_id"],
            status=run["status"],
            metrics=EvaluationMetrics(**metrics_data),
            cases=[
                EvaluationCaseResult.model_validate_json(row["result_json"])
                for row in rows
            ],
            created_at=datetime.fromisoformat(run["created_at"]),
            completed_at=(
                datetime.fromisoformat(run["completed_at"])
                if run["completed_at"] else None
            ),
        )

