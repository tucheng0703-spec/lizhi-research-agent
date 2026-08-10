from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from dataclasses import dataclass
from threading import Thread

from backend.agents.intent import IntentRecognizer
from backend.agents.model_provider import (
    ModelProviderError,
    ResponsesModelProvider,
)
from backend.agents.tools import ResearchTools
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
from backend.repositories.agent_repository import AgentRepository
from backend.schemas.agent import (
    AgentCitation,
    AgentMode,
    AgentPlan,
    AgentRun,
    AgentRunStatus,
    EvidenceItem,
)
from backend.services.audit_service import AuditService


AGENT_INSTRUCTIONS = """你是科研分析智能体，不是摘要拼接器。
只依据提供的本地文献证据回答，不得使用模型记忆补充事实。
先识别不同文献分别研究了什么对象、因素、结果与方法，再进行跨文献分析。
回答至少区分：直接证据、跨文献可支持的推论、当前证据不能回答的部分。
用户要求分析机制时，组织为“影响路径—适用群体/情境—证据差异—研究启示”，
不得仅逐条复述摘要；用户要求找文献时，按题名与研究问题相关性排序。
每个实质性结论后必须使用已有的 〔数字〕 引用标记。
不得创造题名、作者、DOI、页码、引用标记或原文。
证据条目的题名才代表本地实际收录文献；证据原文中出现的参考文献题名只是被引外部文献，
不得说成已在本地文献库中收录。若用户问“是哪一篇文献”，优先回答本地证据条目的题名，
并明确区分“本地文献直接讨论”“只在参考文献中提到”“主题相关但没有出现原词”。
证据冲突时并列说明；证据不足时明确说明。
回答使用中文，先给结论，再给证据边界，不重复列出参考文献详情。
"""

QUERY_EXPANSION_INSTRUCTIONS = """你是科研检索 Query 分析器，不回答问题。
根据用户原始 Query、规则意图和已有词槽，生成少量高辨识度检索词。
严格返回 JSON 对象：
{
  "search_focus": "去掉口语框架后的核心检索对象",
  "keywords_zh": ["2-5个中文同义词或学术术语"],
  "keywords_en": ["2-5个对应英文术语或常用缩写"],
  "domain_terms": ["最多3个必要领域限定词"],
  "notes": ["简短说明"]
}
不得猜测具体论文题名、作者或结论；不得加入“evidence/findings/文献/论文”等通用词；
不得改变研究对象、比较关系或因果方向。"""


@dataclass(slots=True)
class AgentDependencies:
    repository: AgentRepository
    tools: ResearchTools
    model: ResponsesModelProvider
    audit: AuditService
    evaluation_mode: bool = False


class ResearchAgent:
    def __init__(self, dependencies: AgentDependencies) -> None:
        self.repository = dependencies.repository
        self.tools = dependencies.tools
        self.model = dependencies.model
        self.audit = dependencies.audit
        self.evaluation_mode = dependencies.evaluation_mode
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
        try:
            self.repository.update_run(
                run_id, AgentRunStatus.RESOLVING_MEMORY
            )
            resolved_question, memory_used = self.memory_agent.resolve(
                question,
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
                },
                {
                    "resolved_question": resolved_question,
                    "memory_used": memory_used,
                    "current_topic": context.memory.current_topic,
                },
                tool_name="memory_agent",
            )
            self.repository.update_run(
                run_id, AgentRunStatus.RECOGNIZING_INTENT
            )
            decision = self.intent_recognizer.recognize(
                question, context.slots
            )
            transition = self.intent_recognizer.detect_transition(
                question, decision, context
            )
            route = self.coordinator.route(
                question,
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
            self.repository.update_session(
                context.session_id, decision.intent, decision.slots
            )

            if decision.missing_slots:
                answer = self.workflow_router.clarification_question(decision)
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.NEEDS_CLARIFICATION,
                    answer=answer,
                    stop_reason="missing_required_slots",
                    completed=True,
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
            rounds = self.workflow_router.build_rounds(
                resolved_question, decision, augmentation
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
            candidates = self.literature_scout.locate(
                augmentation.augmented_query,
                space_id=space_id,
                limit=max(max_evidence, 8),
            )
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
                tool_name="literature_scout_agent",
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
            else:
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
                    "completed",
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
                    },
                    tool_name="search_local_literature",
                )
            self.repository.update_run(
                run_id, AgentRunStatus.DEEP_READING
            )
            if metadata_candidate:
                metadata_evidence = self.tools.read_document_metadata(
                    metadata_candidate.document_id
                )
                deep_evidence = (
                    [metadata_evidence] if metadata_evidence else []
                )
            else:
                deep_evidence = self.document_reader.read(
                    augmentation.augmented_query,
                    candidates[: max(max_evidence, 6)],
                    limit=max_evidence,
                )
            evidence = self._merge_team_evidence(
                deep_evidence,
                evidence,
                max_evidence,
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
            if not evidence:
                answer = (
                    "本地文献库中没有检索到足以回答该问题的证据。"
                    "请缩小研究对象、补充关键词或导入相关文献。"
                )
                self.repository.update_run(
                    run_id,
                    AgentRunStatus.INSUFFICIENT_EVIDENCE,
                    answer=answer,
                    stop_reason="no_local_evidence",
                    completed=True,
                )
                self._save_memory(
                    context,
                    space_id,
                    question,
                    decision,
                    [],
                )
                return self._require_run(run_id)

            self.repository.update_run(
                run_id, AgentRunStatus.ANALYZING
            )
            model_fallback = ""
            if metadata_candidate:
                answer = self._metadata_answer(metadata_candidate)
                mode = AgentMode.EVIDENCE_ONLY
            elif self._is_literature_finding(question):
                answer = self._literature_finding_answer(evidence)
                mode = AgentMode.EVIDENCE_ONLY
            else:
                try:
                    answer = self._synthesize(
                        resolved_question,
                        evidence,
                        mode,
                        memory=context.memory.model_dump(),
                    )
                except ModelProviderError as exc:
                    # Retrieval and citation verification have already
                    # succeeded. A provider failure must not discard it.
                    answer = self._evidence_only_answer(evidence)
                    mode = AgentMode.EVIDENCE_ONLY
                    model_fallback = type(exc).__name__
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
            return self._require_run(run_id)

        except Exception as exc:
            self.repository.update_run(
                run_id,
                AgentRunStatus.FAILED,
                answer="智能体运行失败，已保留此前步骤和证据记录。",
                stop_reason=type(exc).__name__,
                completed=True,
            )
            self.audit.record(
                "research_agent_run",
                "failed",
                {"run_id": run_id, "error_type": type(exc).__name__},
            )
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
            "检索 Query 使用可审计的词槽、双语词典、分类和记忆，"
            "不消耗生成模型调用"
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
        question: str,
        evidence: list[EvidenceItem],
        mode: AgentMode,
        memory: dict[str, object] | None = None,
    ) -> str:
        if mode == AgentMode.EVIDENCE_ONLY:
            return self._evidence_only_answer(evidence)
        evidence_text = "\n\n".join(
            (
                f"〔{index}〕 题名：{item.title}\n"
                f"作者：{'、'.join(item.authors) if item.authors else '未记录'}\n"
                f"年份：{item.year or '未记录'}；DOI：{item.doi or '未记录'}；"
                f"页码：p. {item.page_number}\n{item.quote}"
            )
            for index, item in enumerate(evidence, start=1)
        )
        return self.model.generate(
            AGENT_INSTRUCTIONS,
            (
                f"研究问题：{question}\n\n"
                "研究记忆仅用于理解指代，不可作为事实证据："
                f"{json.dumps(memory or {}, ensure_ascii=False)}\n\n"
                f"精读后的本地证据：\n{evidence_text}"
            ),
            max_tokens=2600,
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
