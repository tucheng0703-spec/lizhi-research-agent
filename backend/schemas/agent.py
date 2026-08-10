from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class AgentRunStatus(str, Enum):
    RECEIVED = "received"
    RECOGNIZING_INTENT = "recognizing_intent"
    FILLING_SLOTS = "filling_slots"
    DETECTING_INTENT_SWITCH = "detecting_intent_switch"
    RESOLVING_MEMORY = "resolving_memory"
    ROUTING_TEAM = "routing_team"
    LOCATING_DOCUMENTS = "locating_documents"
    DEEP_READING = "deep_reading"
    ANALYZING = "analyzing"
    SELECTING_WORKFLOW = "selecting_workflow"
    PLANNING_RETRIEVAL = "planning_retrieval"
    RETRIEVING = "retrieving"
    FUSING_RESULTS = "fusing_results"
    REVIEWING_EVIDENCE = "reviewing_evidence"
    SYNTHESIZING = "synthesizing"
    VALIDATING_CITATIONS = "validating_citations"
    COMPLETED = "completed"
    NEEDS_CLARIFICATION = "needs_clarification"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    FAILED = "failed"


class AgentMode(str, Enum):
    EVIDENCE_ONLY = "evidence_only"
    MODEL = "model"


class ResearchIntent(str, Enum):
    EVIDENCE_LOOKUP = "evidence_lookup"
    MECHANISM_ANALYSIS = "mechanism_analysis"
    COMPARISON = "comparison"
    METHOD_REVIEW = "method_review"
    RESEARCH_GAP = "research_gap"
    DOCUMENT_SPECIFIC = "document_specific"


class IntentTransition(str, Enum):
    START = "start"
    CONTINUE = "continue"
    REFINE = "refine"
    SWITCH = "switch"
    AMBIGUOUS = "ambiguous"


class AgentRunCreate(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    session_id: str | None = None
    space_id: str | None = None
    max_evidence: int = Field(default=8, ge=2, le=20)


class AgentPlan(BaseModel):
    goal: str
    workflow: str = "evidence_lookup"
    search_queries: list[str]
    success_criteria: list[str]
    stopping_rules: list[str]


class EvidenceItem(BaseModel):
    chunk_id: str
    document_id: str
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    page_number: int
    quote: str
    score: float
    relative_path: str


class DocumentCandidate(BaseModel):
    document_id: str
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    language: str
    taxonomy_path_zh: list[str] = Field(default_factory=list)
    taxonomy_path_en: list[str] = Field(default_factory=list)
    score: float
    matched_terms: list[str] = Field(default_factory=list)


class AgentCitation(BaseModel):
    marker: int
    document_id: str
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    page_number: int
    quote: str
    relative_path: str
    verified: bool


class AgentStep(BaseModel):
    sequence: int
    step_type: str
    tool_name: str | None
    status: str
    input: dict[str, object]
    output: dict[str, object]
    created_at: datetime


class AgentRun(BaseModel):
    id: str
    session_id: str
    question: str
    status: AgentRunStatus
    mode: AgentMode
    intent: ResearchIntent
    intent_confidence: float
    previous_intent: ResearchIntent | None
    intent_transition: IntentTransition
    switch_reason: str
    slots: dict[str, str]
    missing_slots: list[str]
    plan: AgentPlan
    answer: str
    stop_reason: str
    citations: list[AgentCitation]
    steps: list[AgentStep]
    created_at: datetime
    completed_at: datetime | None


class AgentIndexStats(BaseModel):
    pages: int
    chunks: int
    text_characters: int
    refreshed: bool = False


class ResearchMemory(BaseModel):
    current_topic: str = ""
    research_goal: str = ""
    entities: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    recent_questions: list[str] = Field(default_factory=list)
    key_document_ids: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)


class AgentSessionSummary(BaseModel):
    id: str
    title: str
    space_id: str | None
    current_topic: str
    message_count: int
    last_status: AgentRunStatus | None
    created_at: datetime
    updated_at: datetime


class AgentSessionDetail(BaseModel):
    session: AgentSessionSummary
    memory: ResearchMemory
    runs: list[AgentRun]


class AgentSessionArchiveRequest(BaseModel):
    session_ids: list[str] = Field(min_length=1, max_length=50)


class AgentSessionArchiveResult(BaseModel):
    requested: int
    archived: int
    skipped_active: list[str] = Field(default_factory=list)
