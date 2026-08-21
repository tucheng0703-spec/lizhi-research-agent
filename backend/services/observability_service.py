from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.schemas.observability import (
    DistributionItem,
    EvaluationSnapshot,
    MetricJudgement,
    ObservabilityOverview,
    QualityMetric,
    RecentAgentRun,
    RecentResearchTask,
)
from backend.schemas.task import EvaluationCaseResult, EvaluationMetrics


class ObservabilityService:
    """Read-only product metrics over persisted agent and evaluation data."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def overview(self, window_days: int = 30) -> ObservabilityOverview:
        cutoff = (datetime.now(UTC) - timedelta(days=window_days)).isoformat()
        with self._connect() as connection:
            run_rows = connection.execute(
                """
                SELECT r.*,
                       COUNT(c.id) AS citation_count,
                       COALESCE(SUM(c.verified), 0) AS verified_count
                FROM agent_runs r
                LEFT JOIN agent_citations c ON c.run_id = r.id
                WHERE r.created_at >= ?
                GROUP BY r.id
                ORDER BY r.created_at DESC
                """,
                (cutoff,),
            ).fetchall()
            task_rows = connection.execute(
                """
                SELECT t.*,
                       COUNT(s.id) AS step_count,
                       COALESCE(SUM(CASE WHEN s.status = 'completed'
                           THEN 1 ELSE 0 END), 0) AS completed_steps
                FROM research_tasks t
                LEFT JOIN research_task_steps s ON s.task_id = t.id
                WHERE t.created_at >= ?
                GROUP BY t.id
                ORDER BY t.created_at DESC
                """,
                (cutoff,),
            ).fetchall()
            evaluation_row = connection.execute(
                """
                SELECT * FROM evaluation_runs
                WHERE created_at >= ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
            case_rows = (
                connection.execute(
                    """
                    SELECT result_json FROM evaluation_case_results
                    WHERE evaluation_run_id = ? ORDER BY sequence
                    """,
                    (evaluation_row["id"],),
                ).fetchall()
                if evaluation_row else []
            )

        terminal = [
            row for row in run_rows
            if row["status"] in {
                "completed", "needs_clarification",
                "insufficient_evidence", "recoverable_error", "failed",
            }
        ]
        completed = [row for row in terminal if row["status"] == "completed"]
        grounded = [
            row for row in completed
            if row["citation_count"] > 0
            and row["verified_count"] == row["citation_count"]
        ]
        all_citations = sum(row["citation_count"] for row in terminal)
        verified_citations = sum(row["verified_count"] for row in terminal)
        latencies = sorted(
            duration for row in terminal
            if (duration := self._duration(row)) is not None
        )
        task_terminal = [
            row for row in task_rows
            if row["status"] in {
                "completed", "partial", "needs_clarification", "failed"
            }
        ]
        task_completed = [
            row for row in task_terminal if row["status"] == "completed"
        ]
        latest_evaluation = self._evaluation_snapshot(
            evaluation_row, case_rows
        )
        evaluation_metrics = (
            latest_evaluation.metrics if latest_evaluation else None
        )

        metrics = [
            self._percentage_metric(
                "evaluation_pass_rate", "评测通过率",
                evaluation_metrics.pass_rate if evaluation_metrics else None,
                good=0.90, watch=0.75,
                target="≥ 90%",
                definition="最新黄金问题集中完全通过的题目占比。",
                how_to_read="最接近“效果好不好”的主指标。低于目标时查看失败题，不用运行完成率替代。",
            ),
            self._percentage_metric(
                "evaluation_overall_score", "评测综合分",
                evaluation_metrics.overall_score if evaluation_metrics else None,
                good=0.90, watch=0.80,
                target="≥ 90%",
                definition="意图、状态、引用、证据词和安全项的加权得分。",
                how_to_read="用于同一评测集的版本比较，不能跨不同数据集直接比较。",
            ),
            self._percentage_metric(
                "grounded_completion_rate", "有依据回答率",
                len(grounded) / len(completed) if completed else None,
                good=0.95, watch=0.85,
                target="≥ 95%",
                definition="完成回答中，至少有一条引用且全部引用已验证的比例。",
                how_to_read="下降说明回答完成了，但证据链不完整。",
            ),
            self._percentage_metric(
                "citation_validity_rate", "引用有效率",
                verified_citations / all_citations if all_citations else None,
                good=0.98, watch=0.95,
                target="≥ 98%",
                definition="所有保存引用中通过真实页文本校验的比例。",
                how_to_read="科研场景的硬指标，任何下降都应查看具体运行。",
            ),
            self._percentage_metric(
                "task_completion_rate", "科研任务完成率",
                len(task_completed) / len(task_terminal)
                if task_terminal else None,
                good=0.85, watch=0.70,
                target="≥ 85%",
                definition="有明确终态的科研任务中，全部计划步骤完成的比例。",
                how_to_read="partial 不一定错误，可能是本地证据不足，应结合停止原因判断。",
            ),
            self._percentage_metric(
                "failure_rate", "运行失败率",
                sum(row["status"] == "failed" for row in terminal)
                / len(terminal) if terminal else None,
                good=0.05, watch=0.10, lower_is_better=True,
                target="≤ 5%",
                definition="终态 Agent Run 中工程失败的比例。",
                how_to_read="不包含证据不足和主动追问，它们是正常智能体行为。",
            ),
            self._seconds_metric(
                "p50_latency", "P50 运行耗时",
                self._percentile(latencies, 0.50),
                good=90, watch=180, target="≤ 90 秒",
                definition="一半 Agent Run 在该时间内完成。",
                how_to_read="反映日常交互体感，模型和检索都会影响。",
            ),
            self._seconds_metric(
                "p95_latency", "P95 运行耗时",
                self._percentile(latencies, 0.95),
                good=180, watch=300, target="≤ 180 秒",
                definition="95% Agent Run 在该时间内完成。",
                how_to_read="用于发现长尾卡顿；超过 300 秒应检查模型超时与串行步骤。",
            ),
            QualityMetric(
                key="safe_stop_count", label="证据不足停止",
                value=float(sum(
                    row["status"] == "insufficient_evidence"
                    for row in terminal
                )),
                display=str(sum(
                    row["status"] == "insufficient_evidence"
                    for row in terminal
                )),
                unit="次", judgement=MetricJudgement.INFO,
                target="由评测集判断是否正确",
                definition="智能体因本地证据不足而停止的运行次数。",
                how_to_read="数量本身没有好坏；库外题停止是正确，库内题停止可能是召回问题。",
            ),
        ]
        overall, summary = self._overall(metrics, latest_evaluation)
        return ObservabilityOverview(
            generated_at=datetime.now(UTC),
            window_days=window_days,
            data_basis=(
                f"最近 {window_days} 天本地 SQLite："
                f"{len(run_rows)} 次运行、{len(task_rows)} 个任务、"
                f"{'1 个最新评测' if latest_evaluation else '暂无评测'}"
            ),
            overall_judgement=overall,
            overall_summary=summary,
            metrics=metrics,
            status_distribution=self._distribution(
                [row["status"] for row in run_rows]
            ),
            intent_distribution=self._distribution(
                [row["intent"] for row in run_rows]
            ),
            stop_reason_distribution=self._distribution(
                [row["stop_reason"] or "not_finished" for row in run_rows]
            ),
            recent_runs=[self._recent_run(row) for row in run_rows[:12]],
            recent_tasks=[self._recent_task(row) for row in task_rows[:8]],
            latest_evaluation=latest_evaluation,
        )

    @staticmethod
    def _duration(row: sqlite3.Row) -> float | None:
        if not row["completed_at"]:
            return None
        started = datetime.fromisoformat(row["created_at"])
        completed = datetime.fromisoformat(row["completed_at"])
        return round(max(0.0, (completed - started).total_seconds()), 2)

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float | None:
        if not values:
            return None
        index = max(0, math.ceil(percentile * len(values)) - 1)
        return round(values[index], 2)

    @staticmethod
    def _percentage_metric(
        key: str, label: str, value: float | None, *,
        good: float, watch: float, target: str, definition: str,
        how_to_read: str, lower_is_better: bool = False,
    ) -> QualityMetric:
        if value is None:
            judgement = MetricJudgement.NO_DATA
            display = "暂无数据"
        else:
            if lower_is_better:
                judgement = (
                    MetricJudgement.GOOD if value <= good
                    else MetricJudgement.WATCH if value <= watch
                    else MetricJudgement.BAD
                )
            else:
                judgement = (
                    MetricJudgement.GOOD if value >= good
                    else MetricJudgement.WATCH if value >= watch
                    else MetricJudgement.BAD
                )
            display = f"{value:.1%}"
        return QualityMetric(
            key=key, label=label, value=value, display=display,
            unit="%", judgement=judgement, target=target,
            definition=definition, how_to_read=how_to_read,
        )

    @staticmethod
    def _seconds_metric(
        key: str, label: str, value: float | None, *,
        good: float, watch: float, target: str, definition: str,
        how_to_read: str,
    ) -> QualityMetric:
        if value is None:
            judgement = MetricJudgement.NO_DATA
            display = "暂无数据"
        else:
            judgement = (
                MetricJudgement.GOOD if value <= good
                else MetricJudgement.WATCH if value <= watch
                else MetricJudgement.BAD
            )
            display = f"{value:.1f} 秒"
        return QualityMetric(
            key=key, label=label, value=value, display=display,
            unit="seconds", judgement=judgement, target=target,
            definition=definition, how_to_read=how_to_read,
        )

    @staticmethod
    def _distribution(values: list[str]) -> list[DistributionItem]:
        counts = Counter(values)
        total = sum(counts.values())
        return [
            DistributionItem(
                key=key, label=key, count=count,
                share=round(count / total, 4) if total else 0.0,
            )
            for key, count in counts.most_common()
        ]

    def _recent_run(self, row: sqlite3.Row) -> RecentAgentRun:
        return RecentAgentRun(
            id=row["id"], question=row["question"], status=row["status"],
            intent=row["intent"], mode=row["mode"],
            citation_count=row["citation_count"],
            verified_citation_count=row["verified_count"],
            duration_seconds=self._duration(row),
            stop_reason=row["stop_reason"] or "",
            prompt_id=row["prompt_id"] or "",
            prompt_version=row["prompt_version"] or "",
            model_name=row["model_name"] or "",
            structured_output_valid=bool(row["structured_output_valid"]),
            claim_count=int(row["claim_count"] or 0),
            uncited_claim_count=int(row["uncited_claim_count"] or 0),
            repair_attempted=bool(row["repair_attempted"]),
            fallback_reason=row["fallback_reason"] or "",
            prompt_tokens=int(row["prompt_tokens"] or 0),
            completion_tokens=int(row["completion_tokens"] or 0),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def _recent_task(row: sqlite3.Row) -> RecentResearchTask:
        return RecentResearchTask(
            id=row["id"], goal=row["goal"], task_type=row["task_type"],
            status=row["status"], completed_steps=row["completed_steps"],
            step_count=row["step_count"], stop_reason=row["stop_reason"] or "",
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def _evaluation_snapshot(
        row: sqlite3.Row | None, case_rows: list[sqlite3.Row]
    ) -> EvaluationSnapshot | None:
        if row is None:
            return None
        metrics_data = json.loads(row["metrics_json"] or "{}")
        if not metrics_data:
            return None
        cases = [
            EvaluationCaseResult.model_validate_json(item["result_json"])
            for item in case_rows
        ]
        return EvaluationSnapshot(
            id=row["id"], dataset_name=row["dataset_name"],
            dataset_version=row["dataset_version"], status=row["status"],
            metrics=EvaluationMetrics(**metrics_data),
            failed_cases=[item for item in cases if not item.passed],
            created_at=datetime.fromisoformat(row["created_at"]),
            completed_at=(
                datetime.fromisoformat(row["completed_at"])
                if row["completed_at"] else None
            ),
        )

    @staticmethod
    def _overall(
        metrics: list[QualityMetric], evaluation: EvaluationSnapshot | None
    ) -> tuple[MetricJudgement, str]:
        if evaluation is None:
            return (
                MetricJudgement.NO_DATA,
                "还没有正式评测。运行次数只能说明系统被使用，不能证明回答正确。",
            )
        failed = [
            item for item in metrics
            if item.judgement == MetricJudgement.BAD
        ]
        watched = [
            item for item in metrics
            if item.judgement == MetricJudgement.WATCH
        ]
        if failed:
            return (
                MetricJudgement.BAD,
                f"有 {len(failed)} 项核心指标未达最低线，先查看失败评测和对应 Agent Run。",
            )
        if watched:
            return (
                MetricJudgement.WATCH,
                f"评测可用，但有 {len(watched)} 项需要观察。优先处理失败题和长尾延迟。",
            )
        return (
            MetricJudgement.GOOD,
            "最新评测和证据指标达到当前门槛，仍需在更多学科与真实用户任务中复验。",
        )
