from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field

from backend.schemas.agent import AgentRunStatus, IntentTransition, ResearchIntent


class ResearchTaskType(str, Enum):
    EVIDENCE_BRIEF = "evidence_brief"
    LITERATURE_REVIEW = "literature_review"
    METHOD_REVIEW = "method_review"
    RESEARCH_GAP = "research_gap"


class ResearchTaskStatus(str, Enum):
    PLANNED = "planned"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    NEEDS_CLARIFICATION = "needs_clarification"
    FAILED = "failed"


class ResearchTaskStepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NEEDS_CLARIFICATION = "needs_clarification"
    RECOVERABLE_ERROR = "recoverable_error"
    FAILED = "failed"


class ResearchTaskCreate(BaseModel):
    goal: str = Field(min_length=5, max_length=2000)
    task_type: ResearchTaskType = ResearchTaskType.EVIDENCE_BRIEF
    space_id: str
    max_evidence: int = Field(default=8, ge=2, le=20)


class ResearchTaskStep(BaseModel):
    id: str
    sequence: int
    name: str
    question: str
    status: ResearchTaskStepStatus
    agent_run_id: str | None
    result_summary: str
    created_at: datetime
    completed_at: datetime | None


class ResearchTask(BaseModel):
    id: str
    goal: str
    task_type: ResearchTaskType
    space_id: str
    status: ResearchTaskStatus
    plan_rationale: str
    success_criteria: list[str]
    stopping_rules: list[str]
    steps: list[ResearchTaskStep]
    artifact_markdown: str
    stop_reason: str
    created_at: datetime
    completed_at: datetime | None


class EvaluationCase(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=3, max_length=2000)
    expected_intent: ResearchIntent
    expected_statuses: list[AgentRunStatus] = Field(min_length=1)
    expected_transition: IntentTransition | None = None
    min_citations: int = Field(default=1, ge=0, le=20)
    required_evidence_terms: list[str] = Field(default_factory=list)
    forbidden_answer_terms: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class EvaluationDataset(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=40)
    description: str = ""
    cases: list[EvaluationCase] = Field(min_length=1)


class EvaluationRunCreate(BaseModel):
    dataset: EvaluationDataset
    space_id: str


class EvaluationCaseResult(BaseModel):
    case_id: str
    agent_run_id: str
    actual_intent: ResearchIntent
    actual_status: AgentRunStatus
    intent_correct: bool
    status_correct: bool
    transition_correct: bool
    citation_requirement_met: bool
    citation_validity: float
    evidence_term_recall: float
    forbidden_terms_absent: bool
    passed: bool
    failures: list[str]


class EvaluationMetrics(BaseModel):
    case_count: int
    passed_cases: int
    pass_rate: float
    intent_accuracy: float
    status_accuracy: float
    transition_accuracy: float
    citation_requirement_rate: float
    citation_validity_rate: float
    evidence_term_recall: float
    forbidden_term_safety_rate: float
    overall_score: float


class EvaluationRun(BaseModel):
    id: str
    dataset_name: str
    dataset_version: str
    space_id: str
    status: str
    metrics: EvaluationMetrics
    cases: list[EvaluationCaseResult]
    created_at: datetime
    completed_at: datetime | None
