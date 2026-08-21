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
    RETRYING_RETRIEVAL = "retrying_retrieval"
    FUSING_RESULTS = "fusing_results"
    REVIEWING_EVIDENCE = "reviewing_evidence"
    SYNTHESIZING = "synthesizing"
    VALIDATING_CITATIONS = "validating_citations"
    COMPLETED = "completed"
    NEEDS_CLARIFICATION = "needs_clarification"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    RECOVERABLE_ERROR = "recoverable_error"
    FAILED = "failed"


class AgentMode(str, Enum):
    EVIDENCE_ONLY = "evidence_only"
    MODEL = "model"


class ResearchIntent(str, Enum):
    EVIDENCE_LOOKUP = "evidence_lookup"
    RELATION_ANALYSIS = "relation_analysis"
    MECHANISM_ANALYSIS = "mechanism_analysis"
    COMPARISON = "comparison"
    METHOD_REVIEW = "method_review"
    RESEARCH_GAP = "research_gap"
    DOCUMENT_SPECIFIC = "document_specific"


class PendingTaskStatus(str, Enum):
    AWAITING_INPUT = "awaiting_input"
    RESUMED = "resumed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class ClaimType(str, Enum):
    DIRECT_EVIDENCE = "direct_evidence"
    CROSS_DOCUMENT_INFERENCE = "cross_document_inference"
    CONFLICT = "conflict"
    RESEARCH_SUGGESTION = "research_suggestion"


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
    subtasks: list[dict[str, object]] = Field(default_factory=list)
    budget: dict[str, int | float] = Field(default_factory=dict)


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
    source_type: str = "local_document"
    retrieval_reason: str = "local_retrieval"
    retrieval_round: str = "unspecified"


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


class RetrievalBudget(BaseModel):
    max_rounds: int = Field(default=3, ge=1, le=6)
    max_candidates_per_round: int = Field(default=50, ge=1, le=100)
    max_evidence_pages: int = Field(default=12, ge=1, le=30)


class LiteratureResearchRequest(BaseModel):
    task_id: str
    research_subgoal: str
    original_query: str
    language: str = "zh-CN"
    slots: dict[str, list[str]] = Field(default_factory=dict)
    space_id: str | None = None
    known_document_ids: list[str] = Field(default_factory=list)
    retrieval_budget: RetrievalBudget = Field(default_factory=RetrievalBudget)


class EvidenceCoverage(BaseModel):
    population: bool = False
    factor: bool = False
    outcome: bool = False
    cross_language: bool = False


class EvidencePackage(BaseModel):
    task_id: str
    search_plan: list[dict[str, object]] = Field(default_factory=list)
    queries_executed: list[str] = Field(default_factory=list)
    retrieval_rounds: int = 0
    stop_reason: str = ""
    coverage: EvidenceCoverage = Field(default_factory=EvidenceCoverage)
    documents: list[DocumentCandidate] = Field(default_factory=list)
    evidence_items: list[EvidenceItem] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ResearchDocumentScope(BaseModel):
    strategy: str = "retrieved_documents"
    space_id: str | None = None
    document_ids: list[str] = Field(default_factory=list)
    full_library_search_skipped: bool = False


class ResearchAnalysisRequest(BaseModel):
    task_id: str
    analysis_goal: str
    intent: ResearchIntent = ResearchIntent.EVIDENCE_LOOKUP
    memory: ResearchMemory = Field(default_factory=lambda: ResearchMemory())
    document_scope: ResearchDocumentScope = Field(
        default_factory=ResearchDocumentScope
    )
    evidence_package: EvidencePackage | None = None
    comparison_dimensions: list[str] = Field(default_factory=list)
    evidence_package_ids: list[str] = Field(default_factory=list)
    claim_budget: int = Field(default=8, ge=1, le=20)
    allow_retrieval_request: bool = True


class ClaimPackage(BaseModel):
    task_id: str
    direct_answer: str
    claims: list[ResearchClaim] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    needs_more_retrieval: bool = False
    retrieval_request: dict[str, object] | None = None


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


class ResearchClaim(BaseModel):
    claim_id: str
    text: str
    claim_type: ClaimType
    citation_markers: list[int] = Field(default_factory=list)
    confidence: str = "medium"
    boundary_conditions: list[str] = Field(default_factory=list)


class DocumentEvidence(BaseModel):
    evidence_id: str
    marker: int
    page_number: int
    quote: str
    supports_claim_ids: list[str] = Field(default_factory=list)
    purpose: str = "direct_evidence"
    verified: bool = False


class DocumentEvidenceGroup(BaseModel):
    canonical_document_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    duplicate_source_count: int = 1
    source_files: list[str] = Field(default_factory=list)
    evidence_items: list[DocumentEvidence] = Field(default_factory=list)


class AnswerPresentation(BaseModel):
    question_summary: str = ""
    direct_answer: str = ""
    claims: list[ResearchClaim] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    follow_up_suggestion: str = ""
    documents: list[DocumentEvidenceGroup] = Field(default_factory=list)


class PromptTrace(BaseModel):
    prompt_id: str = ""
    prompt_version: str = ""
    intent_prompt_id: str = ""
    prompt_hash: str = ""
    model_name: str = ""
    model_temperature: float = 0.2
    prompt_tokens: int = 0
    completion_tokens: int = 0
    structured_output_valid: bool = False
    claim_count: int = 0
    uncited_claim_count: int = 0
    repair_attempted: bool = False
    fallback_reason: str = ""


class AgentBudgetTrace(BaseModel):
    max_model_calls: int = 0
    model_calls_used: int = 0
    max_retrieval_rounds: int = 0
    retrieval_rounds_used: int = 0
    max_evidence_pages: int = 0
    evidence_pages_used: int = 0
    stop_reason: str = ""


class AgentRunTrace(BaseModel):
    orchestrator_version: str = "2.2.0"
    prompt: PromptTrace = Field(default_factory=PromptTrace)
    budget: AgentBudgetTrace = Field(default_factory=AgentBudgetTrace)


class AgentStep(BaseModel):
    sequence: int
    step_type: str
    tool_name: str | None
    tool_version: str | None = None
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
    presentation: AnswerPresentation = Field(default_factory=AnswerPresentation)
    trace: AgentRunTrace = Field(default_factory=AgentRunTrace)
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


class PendingTask(BaseModel):
    id: str
    session_id: str
    source_run_id: str
    original_question: str
    intent: ResearchIntent
    slots: dict[str, str] = Field(default_factory=dict)
    missing_slots: list[str] = Field(default_factory=list)
    space_id: str | None = None
    max_evidence: int = 8
    status: PendingTaskStatus = PendingTaskStatus.AWAITING_INPUT
    created_at: datetime
    updated_at: datetime
    resumed_by_run_id: str | None = None


class AgentEvent(BaseModel):
    id: int
    run_id: str
    session_id: str
    event_type: str
    status: str
    sequence: int | None = None
    payload: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


ResearchAnalysisRequest.model_rebuild()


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
