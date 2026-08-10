from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class EvaluationConfig(BaseModel):
    evaluation_mode: bool
    evaluation_profile: Literal["hosted_lan", "personal_local"]
    requires_access_code: bool
    feedback_enabled: bool
    local_library_enabled: bool
    feedback_export_enabled: bool
    restrictions: list[str] = Field(default_factory=list)


class EvaluationAccessRequest(BaseModel):
    access_code: str = Field(min_length=4, max_length=120)
    participant_id: str = Field(min_length=8, max_length=80)


class EvaluationAccessResult(BaseModel):
    authorized: bool
    participant_id: str


class EvaluationFeedbackCreate(BaseModel):
    participant_name: str = Field(default="", max_length=80)
    session_id: str | None = Field(default=None, max_length=100)
    run_id: str | None = Field(default=None, max_length=100)
    task_kind: Literal[
        "find_literature",
        "analyze_literature",
        "research_task",
        "other",
    ] = "other"
    task_success: Literal["yes", "partial", "no"]
    helpfulness: int = Field(ge=1, le=5)
    evidence_trust: int = Field(ge=1, le=5)
    ease_of_use: int = Field(ge=1, le=5)
    would_use_again: bool
    comment: str = Field(default="", max_length=2000)


class EvaluationFeedbackRecord(EvaluationFeedbackCreate):
    id: str
    participant_id: str
    created_at: datetime


class EvaluationFeedbackSummary(BaseModel):
    response_count: int
    full_success_count: int
    partial_success_count: int
    failed_count: int
    average_helpfulness: float | None
    average_evidence_trust: float | None
    average_ease_of_use: float | None
    would_use_again_rate: float | None
    recent: list[EvaluationFeedbackRecord]
