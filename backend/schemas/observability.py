from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel

from backend.schemas.task import EvaluationCaseResult, EvaluationMetrics


class MetricJudgement(str, Enum):
    GOOD = "good"
    WATCH = "watch"
    BAD = "bad"
    INFO = "info"
    NO_DATA = "no_data"


class QualityMetric(BaseModel):
    key: str
    label: str
    value: float | None
    display: str
    unit: str
    judgement: MetricJudgement
    target: str
    definition: str
    how_to_read: str


class DistributionItem(BaseModel):
    key: str
    label: str
    count: int
    share: float


class RecentAgentRun(BaseModel):
    id: str
    question: str
    status: str
    intent: str
    mode: str
    citation_count: int
    verified_citation_count: int
    duration_seconds: float | None
    stop_reason: str
    prompt_id: str = ""
    prompt_version: str = ""
    model_name: str = ""
    structured_output_valid: bool = False
    claim_count: int = 0
    uncited_claim_count: int = 0
    repair_attempted: bool = False
    fallback_reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    created_at: datetime


class RecentResearchTask(BaseModel):
    id: str
    goal: str
    task_type: str
    status: str
    completed_steps: int
    step_count: int
    stop_reason: str
    created_at: datetime


class EvaluationSnapshot(BaseModel):
    id: str
    dataset_name: str
    dataset_version: str
    status: str
    metrics: EvaluationMetrics
    failed_cases: list[EvaluationCaseResult]
    created_at: datetime
    completed_at: datetime | None


class ObservabilityOverview(BaseModel):
    generated_at: datetime
    window_days: int
    data_basis: str
    overall_judgement: MetricJudgement
    overall_summary: str
    metrics: list[QualityMetric]
    status_distribution: list[DistributionItem]
    intent_distribution: list[DistributionItem]
    stop_reason_distribution: list[DistributionItem]
    recent_runs: list[RecentAgentRun]
    recent_tasks: list[RecentResearchTask]
    latest_evaluation: EvaluationSnapshot | None

