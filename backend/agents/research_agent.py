from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from dataclasses import dataclass
from threading import Thread
from time import monotonic

from backend.agents.intent import IntentRecognizer
from backend.agents.model_provider import (
    ModelProviderError,
    ModelResponseError,
    ResponsesModelProvider,
)
from backend.agents.prompting import PromptRegistry
from backend.agents.presentation import (
    StructuredAnswerError,
    build_presentation,
    parse_claim_package,
    render_presentation,
)
from backend.agents.tools import ResearchTools, ToolInvocationError
from backend.agents.research_team import (
    CitationVerifierAgent,
    CoordinatorAgent,
    DocumentReaderAgent,
    LiteratureScoutAgent,
    MemoryAgent,
)
from backend.agents.workflows import (
    MultiRoundRetriever,
    QueryAugmentation,
    WorkflowRouter,
)
from backend.repositories.agent_repository import (
    AgentRepository,
    RepositoryBusyError,
)
from backend.schemas.agent import (
    AgentBudgetTrace,
    AgentCitation,
    AgentMode,
    AgentPlan,
    AgentRun,
    AgentRunStatus,
    AgentRunTrace,
    AnswerPresentation,
    ClaimType,
    EvidenceCoverage,
    EvidencePackage,
    EvidenceItem,
    PromptTrace,
    ResearchAnalysisRequest,
    ResearchClaim,
    ResearchDocumentScope,
    ResearchIntent,
    ResearchMemory,
)
from backend.services.audit_service import AuditService

@dataclass(slots=True)
class AgentDependencies:
    repository: AgentRepository
    tools: ResearchTools
    model: ResponsesModelProvider
    audit: AuditService
    evaluation_mode: bool = False
    prompt_registry: PromptRegistry | None = None
    model_query_expansion_enabled: bool = False


class ResearchAgent:
    def __init__(self, dependencies: AgentDependencies) -> None:
        self.repository = dependencies.repository
        self.tools = dependencies.tools
        self.model = dependencies.model
        self.audit = dependencies.audit
        self.evaluation_mode = dependencies.evaluation_mode
        self.prompt_registry = dependencies.prompt_registry or PromptRegistry()
        self.model_query_expansion_enabled = (
            dependencies.model_query_expansion_enabled
        )
        self.intent_recognizer = IntentRecognizer()
        self.workflow_router = WorkflowRouter()
        self.retriever = MultiRoundRetriever(self.tools)
        self.memory_agent = MemoryAgent()
        self.coordinator = CoordinatorAgent(self.memory_agent)
        self.literature_scout = LiteratureScoutAgent(self.tools)
        self.document_reader = DocumentReaderAgent(self.tools)
        self.citation_verifier = CitationVerifierAgent(self.tools)

    def run(
        self,
        question: str,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        max_evidence: int = 8,
        participant_id: str | None = None,
        _prepared: tuple[AgentMode, object, str] | None = None,
    ) -> AgentRun:
        if _prepared is None:
            mode = (
                AgentMode.MODEL
                if self.model.configured
                else AgentMode.EVIDENCE_ONLY
            )
            context = (
                self.repository.get_session(session_id)
                if session_id
                else None
            )
            if context is None:
                context = self.repository.create_session(
                    question,
                    space_id,
                    evaluation_participant_id=participant_id,
                    inherit_space_memory=not self.evaluation_mode,
                )
            run_id = self.repository.create_run(
                question, mode, space_id, context.session_id
            )
        else:
            mode, context, run_id = _prepared
        sequence = 0
        pending_task = self.repository.get_active_pending_task(
            context.session_id
        )
        resume_pending = bool(
            pending_task
            and not self.intent_recognizer.is_explicit_switch(question)
        )
        effective_question = (
            f"{pending_task.original_question}；用户补充：{question}"
            if resume_pending and pending_task
            else question
        )
        try:
            if resume_pending and pending_task:
                self.repository.resume_pending_task(pending_task.id, run_id)
            elif pending_task:
                self.repository.cancel_active_pending_task(
                    context.session_id, run_id
                )
            self.repository.update_run(
                run_id, AgentRunStatus.RESOLVING_MEMORY
            )
            resolved_question, memory_used = self.memory_agent.resolve(
                effective_question,
                context,
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "memory_resolution",
                "completed",
                {
                    "question": question,
                    "session_id": context.session_id,
                    "pending_task_id": (
                        pending_task.id
                        if resume_pending and pending_task
                        else ""
                    ),
                },
                {
                    "resolved_question": resolved_question,
                    "memory_used": memory_used,
                    "current_topic": context.memory.current_topic,
                    "resumed_pending_task": resume_pending,
                },
                tool_name="memory_agent",
            )
            self.repository.update_run(
                run_id, AgentRunStatus.RECOGNIZING_INTENT
            )
            decision = (
                self.intent_recognizer.resume_pending(
                    question,
                    intent=pending_task.intent,
                    slots=pending_task.slots,
                    missing_slots=pending_task.missing_slots,
                )
                if resume_pending and pending_task
                else self.intent_recognizer.recognize(
                    question, context.slots
                )
            )
            transition = self.intent_recognizer.detect_transition(
                question, decision, context
            )
            route = self.coordinator.route(
                resolved_question,
                context,
                decision,
            )
            resolved_question = route.resolved_question
            self.repository.update_run(
                run_id, AgentRunStatus.ROUTING_TEAM
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "team_routing",
                "completed",
                {
                    "intent": decision.intent.value,
                    "question": question,
                    "pending_task_resumed": resume_pending,
                },
                {
                    "roles": route.roles,
                    "resolved_question": resolved_question,
                    "memory_used": route.memory_used,
                },
                tool_name="coordinator_agent",
            )
            self.repository.update_run(
                run_id,
                AgentRunStatus.DETECTING_INTENT_SWITCH,
                intent=decision.intent,
                intent_confidence=decision.confidence,
                previous_intent=transition.previous_intent,
                intent_transition=transition.transition,
                switch_reason=transition.reason,
                slots=decision.slots,
                missing_slots=decision.missing_slots,
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "intent_and_slots",
                "completed",
                {
                    "original_query": question,
                    "previous_intent": (
                        context.active_intent.value
                        if context.active_intent
                        else None
                    ),
                    "inherited_slots": context.slots,
                },
                {
                    "intent": decision.intent.value,
                    "confidence": decision.confidence,
                    "triggers": decision.triggers,
                    "secondary_intent": (
                        decision.secondary_intent.value
                        if decision.secondary_intent
                        else None
                    ),
                    "transition": transition.transition.value,
                    "switch_reason": transition.reason,
                    "slots": decision.slots,
                    "missing_slots": decision.missing_slots,
                },
            )
            if resume_pending and pending_task:
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "pending_task_resume",
                    "completed" if not decision.missing_slots else "partial",
                    {
                        "pending_task_id": pending_task.id,
                        "source_run_id": pending_task.source_run_id,
                        "user_input": question,
                    },
                    {
                        "intent": decision.intent.value,
                        "slots": decision.slots,
                        "remaining_missing_slots": decision.missing_slots,
                        "resolved_question": resolved_question,
                    },
                    tool_name="memory_agent",
                    tool_version="2.2.0",
                )
            self.repository.update_session(
                context.session_id, decision.intent, decision.slots
            )

            if decision.missing_slots:
                answer = self.workflow_router.clarification_question(decision)
                presentation = build_presentation(
                    question=question,
                    direct_answer=answer,
                    claims=[],
                    conflicts=[],
                    evidence_gaps=[
                        "缺少必要信息：" + "、".join(decision.missing_slots)
                    ],
                    follow_up_suggestion="补充以上信息后继续当前会话。",
                    citations=[],
                )
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.NEEDS_CLARIFICATION,
                    answer=answer,
                    stop_reason="missing_required_slots",
                    completed=True,
                    presentation=presentation,
                    trace=AgentRunTrace(
                        prompt=PromptTrace(
                            prompt_id="deterministic_clarification",
                            prompt_version="1.0.0",
                            intent_prompt_id=decision.intent.value,
                            structured_output_valid=True,
                        ),
                        budget=AgentBudgetTrace(
                            stop_reason="missing_required_slots"
                        ),
                    ),
                )
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "slot_clarification",
                    "needs_user_input",
                    {"missing_slots": decision.missing_slots},
                    {"question": answer},
                )
                self.repository.create_pending_task(
                    session_id=context.session_id,
                    source_run_id=run_id,
                    original_question=(
                        pending_task.original_question
                        if resume_pending and pending_task
                        else question
                    ),
                    intent=decision.intent,
                    slots=decision.slots,
                    missing_slots=decision.missing_slots,
                    space_id=space_id,
                    max_evidence=max_evidence,
                )
                self.repository.complete_resumed_pending_task(run_id)
                return self._require_run(run_id)

            augmentation = self.workflow_router.augment_query(
                resolved_question, decision
            )
            augmentation = self._model_expand_query(
                resolved_question,
                decision.intent.value,
                decision.slots,
                augmentation,
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "query_augmentation",
                "completed",
                {
                    "original_query": augmentation.original_query,
                    "intent": decision.intent.value,
                    "slots": decision.slots,
                },
                {
                    "augmented_query": augmentation.augmented_query,
                    "additions": augmentation.additions,
                    "reasons": augmentation.reasons,
                    "strategy": augmentation.strategy,
                    "model_notes": augmentation.model_notes or [],
                    "semantic_policy": "只补充检索约束，不覆盖原始问题",
                },
                tool_name="augment_user_query",
            )

            self.repository.update_run(
                run_id, AgentRunStatus.SELECTING_WORKFLOW
            )
            reuse_session_documents = (
                decision.intent == ResearchIntent.RELATION_ANALYSIS
                and bool(context.memory.key_document_ids)
            )
            rounds = (
                []
                if reuse_session_documents
                else self.workflow_router.build_rounds(
                    resolved_question, decision, augmentation
                )
            )
            search_queries = [
                query for round_plan in rounds for query in round_plan.queries
            ]
            plan = AgentPlan(
                goal=f"多智能体基于本地文献完成：{resolved_question}",
                workflow=decision.intent.value,
                search_queries=search_queries,
                success_criteria=[
                    "多轮关键词召回后取得含真实页码的本地证据",
                    "每个实质性结论都有引用标记",
                    "所有引用通过页文本校验",
                ],
                stopping_rules=[
                    "关键词槽缺失时先追问",
                    "本地库没有证据时停止",
                    "引用校验失败时拒绝输出",
                ],
                subtasks=[
                    {
                        "task_id": "literature-research",
                        "agent": "literature_researcher",
                        "depends_on": [],
                        "completion": "返回已验证 EvidencePackage",
                    },
                    *(
                        [
                            {
                                "task_id": "research-analysis",
                                "agent": "research_analyst",
                                "depends_on": ["literature-research"],
                                "completion": "返回通过引用校验的 ClaimPackage",
                            }
                        ]
                        if decision.intent != ResearchIntent.EVIDENCE_LOOKUP
                        else []
                    ),
                ],
                budget={
                    "max_retrieval_rounds": len(rounds),
                    "max_evidence_pages": max_evidence,
                    "max_model_calls": (
                        1 if self._is_literature_finding(question) else (
                            3
                            if decision.intent == ResearchIntent.EVIDENCE_LOOKUP
                            else 4
                        )
                    ),
                    "max_supplemental_retrievals": 1,
                },
            )
            self.repository.update_run(
                run_id, AgentRunStatus.PLANNING_RETRIEVAL, plan=plan
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "workflow_plan",
                "completed",
                {"intent": decision.intent.value},
                {
                    "workflow": plan.workflow,
                    "rounds": [
                        {
                            "round_name": item.round_name,
                            "queries": item.queries,
                        }
                        for item in rounds
                    ],
                },
            )

            self.repository.update_run(
                run_id, AgentRunStatus.LOCATING_DOCUMENTS
            )
            candidates = []
            evidence: list[EvidenceItem] = []
            calls = []
            retrieval_errors: list[ToolInvocationError] = []
            if reuse_session_documents:
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "evidence_scope_resolution",
                    "completed",
                    {
                        "intent": decision.intent.value,
                        "memory_document_count": len(
                            context.memory.key_document_ids
                        ),
                    },
                    {
                        "strategy": "reuse_session_documents",
                        "document_ids": context.memory.key_document_ids[-12:],
                        "full_library_search_skipped": True,
                    },
                    tool_name="memory_agent",
                    tool_version="2.1.0",
                )
            elif self._is_literature_finding(question) or self._is_metadata_question(
                question
            ):
                try:
                    candidates = self.literature_scout.locate(
                        augmentation.augmented_query,
                        space_id=space_id,
                        limit=max(max_evidence, 8),
                    )
                except ToolInvocationError as exc:
                    retrieval_errors.append(exc)
            else:
                with ThreadPoolExecutor(
                    max_workers=2,
                    thread_name_prefix="research-scout",
                ) as pool:
                    candidate_future = pool.submit(
                        self.literature_scout.locate,
                        augmentation.augmented_query,
                        space_id=space_id,
                        limit=max(max_evidence, 8),
                    )
                    evidence_future = pool.submit(
                        self.retriever.retrieve,
                        rounds,
                        max_evidence=max_evidence,
                        space_id=space_id,
                        anchor_query=augmentation.augmented_query,
                    )
                    try:
                        candidates = candidate_future.result()
                    except ToolInvocationError as exc:
                        retrieval_errors.append(exc)
                    try:
                        evidence, calls = evidence_future.result()
                    except ToolInvocationError as exc:
                        retrieval_errors.append(exc)
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "document_location",
                "completed",
                {
                    "query": augmentation.augmented_query,
                    "space_id": space_id,
                },
                {
                    "candidate_count": len(candidates),
                    "strategy": (
                        "reuse_session_documents"
                        if reuse_session_documents
                        else "full_library_location"
                    ),
                    "candidates": [
                        {
                            "document_id": item.document_id,
                            "title": item.title,
                            "score": item.score,
                            "taxonomy_path_zh": item.taxonomy_path_zh,
                            "matched_terms": item.matched_terms,
                        }
                        for item in candidates[:10]
                    ],
                },
                tool_name=(
                    "memory_agent"
                    if reuse_session_documents
                    else "literature_scout_agent"
                ),
                tool_version="2.1.0" if reuse_session_documents else None,
            )
            self.repository.update_run(run_id, AgentRunStatus.RETRIEVING)
            metadata_candidate = (
                self._best_metadata_candidate(question, candidates)
                if self._is_metadata_question(question)
                else None
            )
            if self._is_literature_finding(question) or metadata_candidate:
                # A literature-list request has already been narrowed at the
                # document level. Reading the shortlisted documents is both
                # faster and more precise than running a full-library passage
                # search before returning the list.
                evidence, calls = [], []
            elif not reuse_session_documents and not calls:
                evidence, calls = self.retriever.retrieve(
                    rounds,
                    max_evidence=max_evidence,
                    space_id=space_id,
                    anchor_query=augmentation.augmented_query,
                )
            for call in calls:
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "tool_call",
                    "degraded" if call.error_type else "completed",
                    {
                        "round_name": call.round_name,
                        "query": call.query,
                        "limit": max(max_evidence, 8),
                    },
                    {
                        "result_count": len(call.results),
                        "documents": len(
                            {item.document_id for item in call.results}
                        ),
                        "error_type": call.error_type,
                        "attempts": call.attempts,
                        "timed_out": call.timed_out,
                    },
                    tool_name="search_local_literature",
                )
            self.repository.update_run(
                run_id, AgentRunStatus.DEEP_READING
            )
            deep_evidence: list[EvidenceItem] = []
            try:
                if metadata_candidate:
                    metadata_evidence = self.tools.read_document_metadata(
                        metadata_candidate.document_id
                    )
                    deep_evidence = (
                        [metadata_evidence] if metadata_evidence else []
                    )
                elif reuse_session_documents:
                    deep_evidence = self.tools.deep_read_documents(
                        augmentation.augmented_query,
                        context.memory.key_document_ids[-12:],
                        limit=max_evidence,
                    )
                else:
                    deep_evidence = self.document_reader.read(
                        augmentation.augmented_query,
                        candidates[: max(max_evidence, 6)],
                        limit=max_evidence,
                    )
            except ToolInvocationError as exc:
                retrieval_errors.append(exc)
            evidence = self._merge_team_evidence(
                deep_evidence,
                evidence,
                max_evidence,
            )
            failed_calls = [call for call in calls if call.error_type]
            if retrieval_errors or failed_calls:
                self.repository.update_run(
                    run_id, AgentRunStatus.RETRYING_RETRIEVAL
                )
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "retrieval_recovery",
                    "degraded" if evidence else "recoverable",
                    {
                        "failed_operation_count": (
                            len(retrieval_errors) + len(failed_calls)
                        ),
                        "retry_limit": 1,
                    },
                    {
                        "recovered": bool(evidence),
                        "strategy": (
                            "partial_results_and_deep_read"
                            if evidence
                            else "retry_from_same_session"
                        ),
                        "error_type": (
                            type(retrieval_errors[-1]).__name__
                            if retrieval_errors
                            else failed_calls[-1].error_type
                        ),
                        "attempts": max(
                            [
                                *(item.attempts for item in retrieval_errors),
                                *(item.attempts for item in failed_calls),
                            ],
                            default=1,
                        ),
                    },
                    tool_name="retrieval_recovery_policy",
                    tool_version="2.2.0",
                )
                self.repository.update_run(
                    run_id, AgentRunStatus.DEEP_READING
                )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "document_deep_read",
                "completed",
                {
                    "candidate_documents": len(candidates),
                    "query": augmentation.augmented_query,
                },
                {
                    "pages_read": len(deep_evidence),
                    "documents_read": len(
                        {item.document_id for item in deep_evidence}
                    ),
                    "selected_evidence": len(evidence),
                },
                tool_name="document_reader_agent",
            )
            self.repository.update_run(
                run_id, AgentRunStatus.FUSING_RESULTS
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "rrf_fusion",
                "completed",
                {"calls": len(calls), "rrf_k": self.retriever.rrf_k},
                {
                    "selected_evidence": len(evidence),
                    "distinct_documents": len(
                        {item.document_id for item in evidence}
                    ),
                    "scores": {
                        item.chunk_id: item.score for item in evidence
                    },
                },
                tool_name="reciprocal_rank_fusion",
            )

            self.repository.update_run(
                run_id, AgentRunStatus.REVIEWING_EVIDENCE
            )
            citations = self._citations(evidence)
            distinct_documents = len(
                {item.document_id for item in evidence}
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "evidence_review",
                "completed",
                {"evidence_count": len(evidence)},
                {
                    "distinct_documents": distinct_documents,
                    "sufficient": bool(evidence),
                },
            )
            coverage_text = " ".join(item.quote.casefold() for item in evidence)
            slot_coverage = {
                key: bool(value and value.casefold() in coverage_text)
                for key, value in decision.slots.items()
            }
            evidence_package = EvidencePackage(
                task_id=f"{run_id}:literature-research",
                search_plan=[
                    {
                        "round_name": item.round_name,
                        "queries": item.queries,
                    }
                    for item in rounds
                ],
                queries_executed=[call.query for call in calls],
                retrieval_rounds=len({call.round_name for call in calls}),
                stop_reason=(
                    "coverage_sufficient" if evidence else "no_local_evidence"
                ),
                coverage=EvidenceCoverage(
                    population=slot_coverage.get("population", False),
                    factor=slot_coverage.get("factor", False),
                    outcome=slot_coverage.get("outcome", False),
                    cross_language=any(
                        re.search(r"[A-Za-z]", query)
                        for query in [call.query for call in calls]
                    ),
                ),
                documents=candidates,
                evidence_items=evidence,
                gaps=[
                    key
                    for key in ("population", "factor", "outcome")
                    if decision.slots.get(key)
                    and not slot_coverage.get(key, False)
                ],
            )
            analysis_request = ResearchAnalysisRequest(
                task_id=f"{run_id}:research-analysis",
                analysis_goal=resolved_question,
                intent=decision.intent,
                memory=context.memory,
                document_scope=ResearchDocumentScope(
                    strategy=(
                        "reuse_session_documents"
                        if reuse_session_documents
                        else "retrieved_documents"
                    ),
                    space_id=space_id,
                    document_ids=list(
                        dict.fromkeys(
                            item.document_id for item in evidence
                        )
                    ),
                    full_library_search_skipped=reuse_session_documents,
                ),
                evidence_package=evidence_package,
                evidence_package_ids=[evidence_package.task_id],
                claim_budget=8,
                allow_retrieval_request=True,
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "specialist_agent_result",
                "completed" if evidence else "insufficient_evidence",
                {
                    "task_id": evidence_package.task_id,
                    "input_schema_valid": True,
                    "budget": plan.budget,
                },
                {
                    "output_schema_valid": True,
                    "canonical_document_count": len(
                        {item.document_id for item in evidence}
                    ),
                    "evidence_item_count": len(evidence),
                    "retrieval_rounds": evidence_package.retrieval_rounds,
                    "stop_reason": evidence_package.stop_reason,
                    "gaps": evidence_package.gaps,
                },
                tool_name="run_literature_research",
                tool_version="2.0.0",
            )
            if not evidence and (retrieval_errors or failed_calls):
                answer = (
                    "本地检索暂时不可用，本轮已保留意图、词槽、Memory "
                    "和文献范围。你可以直接重试，不需要重新描述问题。"
                )
                presentation = build_presentation(
                    question=question,
                    direct_answer=answer,
                    claims=[],
                    conflicts=[],
                    evidence_gaps=["本地 SQLite 检索超时或繁忙，尚未形成证据结论"],
                    follow_up_suggestion="点击重试或在当前会话发送“重试”。",
                    citations=[],
                )
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.RECOVERABLE_ERROR,
                    answer=answer,
                    stop_reason="retrieval_temporarily_unavailable",
                    completed=True,
                    presentation=presentation,
                    trace=AgentRunTrace(
                        prompt=PromptTrace(
                            prompt_id="retrieval_recovery",
                            prompt_version="2.2.0",
                            intent_prompt_id=decision.intent.value,
                            structured_output_valid=True,
                            fallback_reason="retrieval_temporarily_unavailable",
                        ),
                        budget=AgentBudgetTrace(
                            max_retrieval_rounds=len(rounds),
                            retrieval_rounds_used=len(
                                {call.round_name for call in calls}
                            ),
                            max_evidence_pages=max_evidence,
                            evidence_pages_used=0,
                            stop_reason="retrieval_temporarily_unavailable",
                        ),
                    ),
                )
                self.repository.complete_resumed_pending_task(run_id)
                return self._require_run(run_id)
            if not evidence:
                answer = (
                    "本地文献库中没有检索到足以回答该问题的证据。"
                    "请缩小研究对象、补充关键词或导入相关文献。"
                )
                presentation = build_presentation(
                    question=question,
                    direct_answer=answer,
                    claims=[],
                    conflicts=[],
                    evidence_gaps=["本地文献库没有覆盖当前问题的可验证证据"],
                    follow_up_suggestion="补充研究对象、变量或导入相关文献后重试。",
                    citations=[],
                )
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.INSUFFICIENT_EVIDENCE,
                    answer=answer,
                    stop_reason="no_local_evidence",
                    completed=True,
                    presentation=presentation,
                    trace=AgentRunTrace(
                        prompt=PromptTrace(
                            prompt_id="deterministic_evidence",
                            prompt_version="1.0.0",
                            intent_prompt_id=(
                                f"deterministic_{decision.intent.value}"
                            ),
                            structured_output_valid=True,
                        ),
                        budget=AgentBudgetTrace(
                            max_retrieval_rounds=len(rounds),
                            retrieval_rounds_used=len(
                                {call.round_name for call in calls}
                            ),
                            max_evidence_pages=max_evidence,
                            evidence_pages_used=0,
                            stop_reason="no_local_evidence",
                        ),
                    ),
                )
                self._save_memory(
                    context,
                    space_id,
                    question,
                    decision,
                    [],
                )
                self.repository.complete_resumed_pending_task(run_id)
                return self._require_run(run_id)

            self.repository.update_run(
                run_id, AgentRunStatus.ANALYZING
            )
            model_fallback = ""
            prompt_trace = PromptTrace(
                prompt_id="deterministic_evidence",
                prompt_version="1.0.0",
                intent_prompt_id=f"deterministic_{decision.intent.value}",
                model_name=self.model.model if mode == AgentMode.MODEL else "",
                structured_output_valid=True,
            )
            if metadata_candidate:
                answer = self._metadata_answer(metadata_candidate)
                mode = AgentMode.EVIDENCE_ONLY
                prompt_trace.model_name = ""
                presentation = self._evidence_presentation(
                    question, answer, citations
                )
            elif self._is_literature_finding(question):
                answer = self._literature_finding_answer(evidence)
                mode = AgentMode.EVIDENCE_ONLY
                prompt_trace.model_name = ""
                presentation = self._evidence_presentation(
                    question, answer, citations
                )
            else:
                model_call_started: float | None = None
                if mode == AgentMode.MODEL:
                    model_call_started = monotonic()
                    sequence += 1
                    self.repository.add_step(
                        run_id,
                        sequence,
                        "model_request",
                        "running",
                        {
                            "purpose": decision.intent.value,
                            "evidence_count": len(evidence),
                            "analysis_request": {
                                "intent": analysis_request.intent.value,
                                "memory_topic": (
                                    analysis_request.memory.current_topic
                                ),
                                "document_scope": (
                                    analysis_request.document_scope.model_dump()
                                ),
                                "evidence_package_id": (
                                    evidence_package.task_id
                                ),
                            },
                        },
                        {
                            "model_name": self.model.model,
                            "thinking": "disabled",
                            "response_format": "json_object",
                            "max_tokens": 1800,
                        },
                        tool_name="responses_model",
                        tool_version="2.1.0",
                    )
                try:
                    answer, presentation, prompt_trace = self._synthesize(
                        analysis_request,
                        mode,
                        citations=citations,
                    )
                except ModelProviderError as exc:
                    # Retrieval and citation verification have already
                    # succeeded. A provider failure must not discard it.
                    answer = self._evidence_only_answer(evidence)
                    mode = AgentMode.EVIDENCE_ONLY
                    model_fallback = type(exc).__name__
                    prompt_trace = getattr(
                        exc,
                        "prompt_trace",
                        prompt_trace.model_copy(
                            update={
                                "structured_output_valid": False,
                                "fallback_reason": type(exc).__name__,
                            }
                        ),
                    )
                    prompt_trace.fallback_reason = type(exc).__name__
                    presentation = self._evidence_presentation(
                        question, answer, citations
                    )
                if model_call_started is not None:
                    request_trace = self.model.last_request_trace
                    sequence += 1
                    self.repository.add_step(
                        run_id,
                        sequence,
                        "model_response",
                        "degraded" if model_fallback else "completed",
                        {
                            "model_name": self.model.model,
                            "purpose": decision.intent.value,
                        },
                        {
                            "duration_ms": request_trace.get(
                                "duration_ms",
                                round((monotonic() - model_call_started) * 1000),
                            ),
                            "thinking": request_trace.get(
                                "thinking", "disabled"
                            ),
                            "prompt_tokens": prompt_trace.prompt_tokens,
                            "completion_tokens": prompt_trace.completion_tokens,
                            "prompt_cache_hit_tokens": request_trace.get(
                                "prompt_cache_hit_tokens", 0
                            ),
                            "attempts": request_trace.get("attempts", 1),
                            "retried": request_trace.get("retried", False),
                            "fallback_reason": model_fallback,
                        },
                        tool_name="responses_model",
                        tool_version="2.1.0",
                    )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "synthesis",
                "completed",
                {"mode": mode.value, "evidence_count": len(evidence)},
                {
                    "answer_characters": len(answer),
                    "model_fallback": model_fallback,
                    "prompt_id": prompt_trace.prompt_id,
                    "prompt_version": prompt_trace.prompt_version,
                    "intent_prompt_id": prompt_trace.intent_prompt_id,
                    "structured_output_valid": (
                        prompt_trace.structured_output_valid
                    ),
                    "repair_attempted": prompt_trace.repair_attempted,
                },
                tool_name=(
                    "responses_model"
                    if mode == AgentMode.MODEL
                    else None
                ),
            )

            self.repository.update_run(
                run_id, AgentRunStatus.VALIDATING_CITATIONS
            )
            if mode == AgentMode.MODEL:
                answer, citations = self._compact_model_citations(
                    answer, citations
                )
            used_markers = {
                int(value) for value in re.findall(r"〔(\d+)〕", answer)
            }
            citations_to_validate = (
                [
                    citation
                    for citation in citations
                    if citation.marker in used_markers
                ]
                if mode == AgentMode.MODEL
                else citations
            )
            valid, errors = self.citation_verifier.validate(
                answer, citations_to_validate
            )
            if not valid and mode == AgentMode.MODEL:
                answer = self._evidence_only_answer(evidence)
                mode = AgentMode.EVIDENCE_ONLY
                citations_to_validate = citations
                valid, errors = self.citation_verifier.validate(
                    answer, citations_to_validate
                )
            verified = [
                citation.model_copy(update={"verified": valid})
                for citation in citations_to_validate
            ]
            presentation = build_presentation(
                question=question,
                direct_answer=presentation.direct_answer,
                claims=presentation.claims,
                conflicts=presentation.conflicts,
                evidence_gaps=presentation.evidence_gaps,
                follow_up_suggestion=presentation.follow_up_suggestion,
                citations=verified,
            )
            prompt_trace.claim_count = len(presentation.claims)
            prompt_trace.uncited_claim_count = sum(
                1
                for claim in presentation.claims
                if claim.claim_type != ClaimType.RESEARCH_SUGGESTION
                and not claim.citation_markers
            )
            run_trace = AgentRunTrace(
                prompt=prompt_trace,
                budget=AgentBudgetTrace(
                    max_model_calls=(
                        1 if self._is_literature_finding(question) else (
                            3
                            if decision.intent == ResearchIntent.EVIDENCE_LOOKUP
                            else 4
                        )
                    ),
                    model_calls_used=(
                        (2 if prompt_trace.repair_attempted else 1)
                        if prompt_trace.model_name
                        else 0
                    ) + int(
                        augmentation.strategy == "hybrid_rules_and_model"
                    ),
                    max_retrieval_rounds=len(rounds),
                    retrieval_rounds_used=len(
                        {call.round_name for call in calls}
                    ),
                    max_evidence_pages=max_evidence,
                    evidence_pages_used=len(evidence),
                ),
            )
            if decision.intent != ResearchIntent.EVIDENCE_LOOKUP:
                sequence += 1
                self.repository.add_step(
                    run_id,
                    sequence,
                    "specialist_agent_result",
                    "completed" if presentation.claims else "degraded",
                    {
                        "task_id": analysis_request.task_id,
                        "input_schema_valid": True,
                        "intent": analysis_request.intent.value,
                        "memory_topic": analysis_request.memory.current_topic,
                        "document_scope": (
                            analysis_request.document_scope.model_dump()
                        ),
                        "evidence_package_id": evidence_package.task_id,
                        "evidence_item_count": len(
                            evidence_package.evidence_items
                        ),
                        "claim_budget": analysis_request.claim_budget,
                    },
                    {
                        "output_schema_valid": bool(presentation.claims),
                        "claim_count": len(presentation.claims),
                        "evidence_gap_count": len(
                            presentation.evidence_gaps
                        ),
                        "needs_more_retrieval": False,
                        "stop_reason": (
                            "analysis_completed"
                            if presentation.claims
                            else "evidence_only_fallback"
                        ),
                    },
                    tool_name="run_research_analysis",
                    tool_version="2.0.0",
                )
            self.repository.save_citations(run_id, verified)
            self._save_memory(
                context,
                space_id,
                question,
                decision,
                verified,
            )
            sequence += 1
            self.repository.add_step(
                run_id,
                sequence,
                "citation_validation",
                "completed" if valid else "failed",
                {
                    "citation_count": len(citations_to_validate),
                    "answer_markers": sorted(
                        {
                            int(value)
                            for value in re.findall(r"〔(\d+)〕", answer)
                        }
                    ),
                },
                {"valid": valid, "errors": errors},
                tool_name="validate_citations",
            )
            if not valid:
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.FAILED,
                    answer="引用校验失败，智能体拒绝输出未经验证的答案。",
                    stop_reason="citation_validation_failed",
                    completed=True,
                    mode=mode,
                    presentation=presentation,
                    trace=run_trace,
                )
            else:
                stop_reason = (
                    "completed_with_local_evidence"
                    if distinct_documents >= 2
                    else "completed_with_single_source_limit"
                )
                if distinct_documents < 2:
                    answer += (
                        "\n\n证据边界：当前回答只检索到一个独立文献来源，"
                        "不应视为稳定共识。"
                    )
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.COMPLETED,
                    answer=answer,
                    stop_reason=stop_reason,
                    completed=True,
                    mode=mode,
                    presentation=presentation,
                    trace=run_trace.model_copy(
                        update={
                            "budget": run_trace.budget.model_copy(
                                update={"stop_reason": stop_reason}
                            )
                        }
                    ),
                )
            self.audit.record(
                "research_agent_run",
                "completed",
                {
                    "run_id": run_id,
                    "session_id": context.session_id,
                    "intent": decision.intent.value,
                    "transition": transition.transition.value,
                    "mode": mode.value,
                    "citations": len(citations),
                },
            )
            self.repository.complete_resumed_pending_task(run_id)
            return self._require_run(run_id)

        except Exception as exc:
            recoverable = isinstance(
                exc, (ToolInvocationError, RepositoryBusyError)
            )
            failure_status = (
                AgentRunStatus.RECOVERABLE_ERROR
                if recoverable
                else AgentRunStatus.FAILED
            )
            failure_answer = (
                "本地工具暂时繁忙，本轮状态和已完成步骤已经保留，可以直接重试。"
                if recoverable
                else "智能体运行失败，已保留此前步骤和证据记录。"
            )
            self.repository.update_run(
                run_id,
                failure_status,
                answer=failure_answer,
                stop_reason=(
                    "tool_temporarily_unavailable"
                    if recoverable
                    else type(exc).__name__
                ),
                completed=True,
                presentation=AnswerPresentation(
                    question_summary=(
                        f"你希望基于本地文献核验并回答：{question}"
                    ),
                    direct_answer=(
                        failure_answer
                    ),
                    evidence_gaps=[
                        "本地工具暂时不可用，可重试"
                        if recoverable
                        else "运行异常导致本轮未完成"
                    ],
                ),
                trace=AgentRunTrace(
                    prompt=PromptTrace(
                        fallback_reason=type(exc).__name__
                    ),
                    budget=AgentBudgetTrace(
                        stop_reason=type(exc).__name__
                    ),
                ),
            )
            self.audit.record(
                "research_agent_run",
                "recoverable_error" if recoverable else "failed",
                {
                    "run_id": run_id,
                    "error_type": type(exc).__name__,
                    "recoverable": recoverable,
                },
            )
            self.repository.complete_resumed_pending_task(run_id)
            return self._require_run(run_id)

    def start(
        self,
        question: str,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        max_evidence: int = 8,
        participant_id: str | None = None,
    ) -> AgentRun:
        mode = (
            AgentMode.MODEL
            if self.model.configured
            else AgentMode.EVIDENCE_ONLY
        )
        context = (
            self.repository.get_session(session_id)
            if session_id
            else None
        )
        if context is None:
            context = self.repository.create_session(
                question,
                space_id,
                evaluation_participant_id=participant_id,
                inherit_space_memory=not self.evaluation_mode,
            )
        run_id = self.repository.create_run(
            question,
            mode,
            space_id,
            context.session_id,
        )
        worker = Thread(
            target=self.run,
            kwargs={
                "question": question,
                "session_id": context.session_id,
                "space_id": space_id,
                "max_evidence": max_evidence,
                "participant_id": participant_id,
                "_prepared": (mode, context, run_id),
            },
            daemon=True,
            name=f"research-run-{run_id[:8]}",
        )
        worker.start()
        return self._require_run(run_id)

    @staticmethod
    def _citations(
        evidence: list[EvidenceItem],
    ) -> list[AgentCitation]:
        return [
            AgentCitation(
                marker=index,
                document_id=item.document_id,
                title=item.title,
                authors=item.authors,
                year=item.year,
                doi=item.doi,
                page_number=item.page_number,
                quote=item.quote,
                relative_path=item.relative_path,
                verified=False,
            )
            for index, item in enumerate(evidence, start=1)
        ]

    def _model_expand_query(
        self,
        question: str,
        intent: str,
        slots: dict[str, str],
        augmentation: QueryAugmentation,
    ) -> QueryAugmentation:
        augmentation.strategy = "rules_memory_and_taxonomy"
        augmentation.model_notes = [
            "模型候选检索词未启用，使用词槽、双语词典、分类和记忆"
        ]
        if (
            not self.model_query_expansion_enabled
            or not self.model.configured
            or self._is_literature_finding(question)
            or intent == ResearchIntent.RELATION_ANALYSIS.value
        ):
            return augmentation
        prompt_id, version, instructions = (
            self.prompt_registry.query_expansion_prompt()
        )
        try:
            payload = self.model.generate_json(
                instructions,
                json.dumps(
                    {
                        "original_query": question,
                        "intent": intent,
                        "confirmed_slots": slots,
                        "rule_additions": augmentation.additions,
                    },
                    ensure_ascii=False,
                ),
                max_tokens=700,
            )
        except ModelProviderError as exc:
            augmentation.model_notes = [
                f"{prompt_id} v{version} 调用失败，已回退规则增强："
                f"{type(exc).__name__}"
            ]
            return augmentation
        generic = {
            "evidence", "findings", "literature", "paper", "study",
            "文献", "论文", "研究", "证据", "结果",
        }
        candidates: list[str] = []
        for key in ("keywords_zh", "keywords_en", "domain_terms"):
            values = payload.get(key) or []
            if not isinstance(values, list):
                continue
            for raw in values:
                value = re.sub(r"\s+", " ", str(raw)).strip(" ，,;；")
                if (
                    1 < len(value) <= 60
                    and value.casefold() not in generic
                    and not re.search(r"[《》“”\"']", value)
                    and value not in candidates
                ):
                    candidates.append(value)
        accepted = candidates[:10]
        for value in accepted:
            if value not in augmentation.additions:
                augmentation.additions.append(value)
                augmentation.reasons.append("模型候选词经程序过滤后补充")
        augmentation.augmented_query = " ".join(
            dict.fromkeys(
                [augmentation.original_query, *augmentation.additions]
            )
        )
        augmentation.strategy = "hybrid_rules_and_model"
        notes = payload.get("notes") or []
        augmentation.model_notes = [
            f"{prompt_id} v{version}：接受 {len(accepted)} 个候选词",
            *(
                [str(item)[:160] for item in notes[:3]]
                if isinstance(notes, list)
                else []
            ),
        ]
        return augmentation

    @staticmethod
    def _compact_model_citations(
        answer: str,
        citations: list[AgentCitation],
    ) -> tuple[str, list[AgentCitation]]:
        used = {
            int(value) for value in re.findall(r"〔(\d+)〕", answer)
        }
        defined = {citation.marker: citation for citation in citations}
        ordered_old = sorted(marker for marker in used if marker in defined)
        mapping = {
            old_marker: new_marker
            for new_marker, old_marker in enumerate(ordered_old, start=1)
        }
        compact_answer = re.sub(
            r"〔(\d+)〕",
            lambda match: (
                f"〔{mapping[int(match.group(1))]}〕"
                if int(match.group(1)) in mapping
                else match.group(0)
            ),
            answer,
        )
        compact_citations = [
            defined[old_marker].model_copy(
                update={"marker": mapping[old_marker]}
            )
            for old_marker in ordered_old
        ]
        return compact_answer, compact_citations

    @staticmethod
    def _merge_team_evidence(
        deep_evidence: list[EvidenceItem],
        retrieved_evidence: list[EvidenceItem],
        limit: int,
    ) -> list[EvidenceItem]:
        merged: list[EvidenceItem] = []
        seen: set[tuple[str, int]] = set()
        per_document: dict[str, int] = {}
        for item in [*deep_evidence, *retrieved_evidence]:
            key = (item.document_id, item.page_number)
            if key in seen or per_document.get(item.document_id, 0) >= 2:
                continue
            merged.append(item)
            seen.add(key)
            per_document[item.document_id] = (
                per_document.get(item.document_id, 0) + 1
            )
            if len(merged) >= limit:
                break
        return merged

    def _save_memory(
        self,
        context,
        space_id: str | None,
        question: str,
        decision,
        citations: list[AgentCitation],
    ) -> None:
        memory = self.memory_agent.update(
            context.memory,
            question,
            decision,
            citations,
        )
        context.memory = memory
        self.repository.update_session(
            context.session_id,
            decision.intent,
            decision.slots,
            memory,
        )
        if not self.evaluation_mode:
            self.repository.update_space_memory(space_id, memory)

    def _synthesize(
        self,
        request: ResearchAnalysisRequest,
        mode: AgentMode,
        *,
        citations: list[AgentCitation],
    ) -> tuple[str, AnswerPresentation, PromptTrace]:
        question = request.analysis_goal
        intent = request.intent
        memory = request.memory
        evidence = (
            request.evidence_package.evidence_items
            if request.evidence_package
            else []
        )
        if mode == AgentMode.EVIDENCE_ONLY:
            answer = self._evidence_only_answer(evidence)
            return (
                answer,
                self._evidence_presentation(question, answer, citations),
                PromptTrace(
                    prompt_id="deterministic_evidence",
                    prompt_version="1.0.0",
                    intent_prompt_id=f"deterministic_{intent.value}",
                    structured_output_valid=True,
                ),
            )
        composed = self.prompt_registry.compose(
            intent=intent,
            question=question,
            memory=memory,
            evidence=evidence,
        )
        trace = PromptTrace(
            prompt_id=composed.prompt_id,
            prompt_version=composed.version,
            intent_prompt_id=composed.intent_prompt_id,
            prompt_hash=composed.prompt_hash,
            model_name=self.model.model,
            model_temperature=0.1,
        )
        try:
            payload = self.model.generate_json(
                composed.system_text,
                composed.user_text,
                max_tokens=1800,
            )
            try:
                parsed = parse_claim_package(
                    payload, {item.marker for item in citations}
                )
            except StructuredAnswerError as first_error:
                trace.repair_attempted = True
                payload = self.model.generate_json(
                    composed.system_text,
                    (
                        f"{composed.user_text}\n\n"
                        "上一次输出未通过 Schema 或引用校验。"
                        f"错误：{first_error}。只修复结构和引用，不新增事实。"
                    ),
                    max_tokens=1800,
                )
                try:
                    parsed = parse_claim_package(
                        payload, {item.marker for item in citations}
                    )
                except StructuredAnswerError as second_error:
                    failure = ModelResponseError(
                        f"结构化回答修复后仍无效：{second_error}"
                    )
                    trace.fallback_reason = "structured_output_invalid"
                    failure.prompt_trace = trace
                    raise failure from second_error
        except ModelProviderError as exc:
            usage = getattr(self.model, "last_usage", {})
            trace.prompt_tokens = int(usage.get("prompt_tokens") or 0)
            trace.completion_tokens = int(
                usage.get("completion_tokens") or 0
            )
            trace.fallback_reason = trace.fallback_reason or type(exc).__name__
            exc.prompt_trace = trace
            raise
        usage = getattr(self.model, "last_usage", {})
        trace.prompt_tokens = int(usage.get("prompt_tokens") or 0)
        trace.completion_tokens = int(usage.get("completion_tokens") or 0)
        trace.structured_output_valid = True
        direct, claims, conflicts, gaps, follow_up = parsed
        presentation = build_presentation(
            question=question,
            direct_answer=direct,
            claims=claims,
            conflicts=conflicts,
            evidence_gaps=gaps,
            follow_up_suggestion=follow_up,
            citations=citations,
        )
        return render_presentation(presentation), presentation, trace

    @staticmethod
    def _evidence_presentation(
        question: str,
        answer: str,
        citations: list[AgentCitation],
    ) -> AnswerPresentation:
        claims = [
            ResearchClaim(
                claim_id=f"c{citation.marker}",
                text=(
                    f"《{citation.title}》第 {citation.page_number} 页"
                    "提供了可回溯的本地直接证据。"
                ),
                claim_type=ClaimType.DIRECT_EVIDENCE,
                citation_markers=[citation.marker],
                confidence="high" if citation.verified else "medium",
            )
            for citation in citations
        ]
        direct = answer.split("\n\n", 1)[0].strip()
        return build_presentation(
            question=question,
            direct_answer=direct,
            claims=claims,
            conflicts=[],
            evidence_gaps=[],
            follow_up_suggestion="",
            citations=citations,
        )

    @staticmethod
    def _evidence_only_answer(evidence: list[EvidenceItem]) -> str:
        lines = [
            (
                f"本轮已完成 {len({item.document_id for item in evidence})} "
                f"篇候选文献、{len(evidence)} 个证据页的精读。"
                "生成模型本轮未完成跨文献推理，以下先交付已核验的直接证据："
            )
        ]
        for index, item in enumerate(evidence, start=1):
            compact = re.sub(r"\s+", " ", item.quote).strip()
            lines.append(
                f"{index}. 《{item.title}》（p. {item.page_number}）\n"
                f"{compact} 〔{index}〕"
            )
        lines.append(
            "证据边界：以上是原文证据，不等同于已经完成机制归纳；"
            "可以从历史对话重新提交“基于这些文献继续分析”，"
            "记忆智能体会保留当前主题和关键文献。"
        )
        return "\n\n".join(lines)

    @staticmethod
    def _is_literature_finding(question: str) -> bool:
        lowered = question.lower()
        return any(
            marker in lowered
            for marker in (
                "找出", "找到", "寻找", "相似论文", "相关论文",
                "找一下", "查找文献",
                "相关文献", "find paper", "find literature",
                "similar paper", "related paper",
            )
        )

    @staticmethod
    def _is_metadata_question(question: str) -> bool:
        lowered = question.casefold()
        return any(
            marker in lowered
            for marker in (
                "谁的文章", "誰的文章", "谁写的", "誰寫的",
                "作者是谁", "作者是誰", "作者", "哪一年",
                "发表年份", "doi", "who wrote", "author",
            )
        )

    @staticmethod
    def _best_metadata_candidate(
        question: str,
        candidates: list[DocumentCandidate],
    ) -> DocumentCandidate | None:
        if not candidates:
            return None
        normalized_question = re.sub(
            r"[\W_]+", "", question, flags=re.UNICODE
        ).casefold()

        def score(candidate: DocumentCandidate) -> float:
            normalized_title = re.sub(
                r"[\W_]+", "", candidate.title, flags=re.UNICODE
            ).casefold()
            similarity = SequenceMatcher(
                None, normalized_title, normalized_question
            ).ratio()
            if normalized_title and normalized_title in normalized_question:
                similarity += 2.0
            return similarity

        best = max(candidates, key=score)
        return best if score(best) >= 0.34 else None

    @staticmethod
    def _metadata_answer(candidate: DocumentCandidate) -> str:
        authors = (
            "、".join(candidate.authors)
            if candidate.authors
            else "当前结构化元数据仍未提取到作者"
        )
        details = []
        if candidate.year:
            details.append(f"发表年份：{candidate.year}")
        if candidate.doi:
            details.append(f"DOI：{candidate.doi}")
        suffix = f"\n\n{'；'.join(details)}。" if details else ""
        return (
            f"《{candidate.title}》的作者是：{authors}。〔1〕"
            f"{suffix}\n\n作者信息来自本地 PDF 首页和结构化元数据，"
            "不是根据相似文献推测。"
        )

    @staticmethod
    def _literature_finding_answer(
        evidence: list[EvidenceItem],
    ) -> str:
        lines = [
            "按题名概念、正文相关性和多轮召回结果，"
            "本地文献库中最相似的论文如下："
        ]
        for index, item in enumerate(evidence, start=1):
            doi = f"；DOI：{item.doi}" if item.doi else ""
            quote = re.sub(r"\s+", " ", item.quote).strip()
            lines.append(
                f"{index}. 《{item.title}》（p. {item.page_number}{doi}）\n"
                f"{quote} 〔{index}〕"
            )
        return "\n\n".join(lines)

    def _require_run(self, run_id: str) -> AgentRun:
        run = self.repository.get_run(run_id)
        if run is None:
            raise RuntimeError("智能体运行记录丢失")
        return run
