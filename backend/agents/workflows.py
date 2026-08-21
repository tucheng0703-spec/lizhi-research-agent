from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from backend.agents.intent import IntentDecision
from backend.agents.tools import ResearchTools, ToolInvocationError
from backend.schemas.agent import EvidenceItem, ResearchIntent


@dataclass(slots=True)
class RetrievalRound:
    round_name: str
    queries: list[str]


@dataclass(slots=True)
class RetrievalCall:
    round_name: str
    query: str
    results: list[EvidenceItem]
    error_type: str = ""
    attempts: int = 1
    timed_out: bool = False


@dataclass(slots=True)
class QueryAugmentation:
    original_query: str
    augmented_query: str
    additions: list[str]
    reasons: list[str]
    strategy: str = "rule_based"
    model_notes: list[str] | None = None


class WorkflowRouter:
    def augment_query(
        self, question: str, decision: IntentDecision
    ) -> QueryAugmentation:
        additions: list[str] = []
        reasons: list[str] = []
        for key in (
            "focus",
            "factor",
            "outcome",
            "population",
            "method",
            "comparison_a",
            "comparison_b",
            "document_title",
            "time_scope",
        ):
            value = decision.slots.get(key, "").strip()
            if value and value not in question and value not in additions:
                additions.append(value)
                reasons.append(f"用词槽 {key} 补充检索约束")
        expanded = self._expanded_queries(question, decision.slots)
        for query in expanded:
            if query and query not in additions:
                additions.append(query)
                reasons.append("补充中英文同义词或领域术语")
        workflow_terms = {
            ResearchIntent.RELATION_ANALYSIS: (
                "cross-document synthesis relationship commonality difference"
                " 跨文献 关联 共同点 差异"
            ),
            ResearchIntent.MECHANISM_ANALYSIS: "mechanism pathway mediation 机制 路径",
            ResearchIntent.COMPARISON: "comparison difference 比较 差异",
            ResearchIntent.METHOD_REVIEW: "method sample variables 方法 样本 变量",
            ResearchIntent.RESEARCH_GAP: "limitations future research 局限 未来研究",
            ResearchIntent.EVIDENCE_LOOKUP: "",
            ResearchIntent.DOCUMENT_SPECIFIC: "findings conclusion 结论",
        }[decision.intent]
        if workflow_terms:
            additions.append(workflow_terms)
            reasons.append(f"按 {decision.intent.value} 工作流补充检索词")
        augmented = " ".join([question.strip(), *additions]).strip()
        return QueryAugmentation(
            original_query=question,
            augmented_query=augmented,
            additions=additions,
            reasons=reasons,
        )

    @staticmethod
    def merge_model_terms(
        augmentation: QueryAugmentation,
        model_payload: dict[str, object],
    ) -> QueryAugmentation:
        additions = list(augmentation.additions)
        reasons = list(augmentation.reasons)
        generic = {
            "evidence", "findings", "result", "paper", "article",
            "证据", "原文", "文献", "论文",
        }
        candidates: list[str] = []
        focus = model_payload.get("search_focus")
        if isinstance(focus, str):
            candidates.append(focus)
        for key in ("keywords_zh", "keywords_en", "domain_terms"):
            values = model_payload.get(key)
            if isinstance(values, list):
                candidates.extend(
                    value for value in values if isinstance(value, str)
                )
        for candidate in candidates[:12]:
            cleaned = candidate.strip()
            if (
                2 <= len(cleaned) <= 80
                and cleaned.casefold() not in generic
                and cleaned not in augmentation.original_query
                and cleaned not in additions
                and cleaned.casefold()
                not in " ".join(additions).casefold()
            ):
                additions.append(cleaned)
                reasons.append("模型基于原始 Query 生成的检索候选词")
        return QueryAugmentation(
            original_query=augmentation.original_query,
            augmented_query=" ".join(
                [augmentation.original_query.strip(), *additions]
            ).strip(),
            additions=additions,
            reasons=reasons,
            strategy="hybrid_model_and_rules",
            model_notes=[
                value
                for value in model_payload.get("notes", [])
                if isinstance(value, str)
            ][:3]
            if isinstance(model_payload.get("notes"), list)
            else [],
        )

    def build_rounds(
        self,
        question: str,
        decision: IntentDecision,
        augmentation: QueryAugmentation,
    ) -> list[RetrievalRound]:
        slots = decision.slots
        exact_parts = [
            slots.get("document_title", ""),
            slots.get("focus", ""),
            slots.get("factor", ""),
            slots.get("outcome", ""),
            slots.get("comparison_a", ""),
            slots.get("comparison_b", ""),
            slots.get("method", ""),
        ]
        exact = " ".join(part for part in exact_parts if part).strip()
        expanded = self._expanded_queries(question, slots)
        if (
            decision.intent == ResearchIntent.EVIDENCE_LOOKUP
            and slots.get("focus")
        ):
            return [
                RetrievalRound("exact_keywords", [slots["focus"]]),
                RetrievalRound(
                    "slot_expansion", [augmentation.augmented_query]
                ),
                RetrievalRound(
                    "intent_workflow",
                    [expanded[0] if expanded else slots["focus"]],
                ),
            ]
        exact_queries = (
            list(dict.fromkeys([exact, question]))
            if exact and exact != question
            else [question]
        )
        workflow = self._workflow_queries(decision.intent, slots)
        return [
            RetrievalRound("exact_keywords", exact_queries),
            RetrievalRound(
                "slot_expansion",
                list(
                    dict.fromkeys(
                        [augmentation.augmented_query, *expanded]
                    )
                )[:2],
            ),
            RetrievalRound(
                "intent_workflow",
                [workflow[0] if workflow else (exact or question)],
            ),
        ]

    @staticmethod
    def required_slots(intent: ResearchIntent) -> list[str]:
        return {
            ResearchIntent.COMPARISON: ["comparison_a", "comparison_b"],
            ResearchIntent.DOCUMENT_SPECIFIC: ["document_title"],
        }.get(intent, [])

    @staticmethod
    def clarification_question(decision: IntentDecision) -> str:
        labels = {
            "comparison_a": "第一个比较对象",
            "comparison_b": "第二个比较对象",
            "document_title": "论文题名",
        }
        missing = "、".join(
            labels.get(slot, slot) for slot in decision.missing_slots
        )
        return f"为了准确执行 {decision.intent.value} 工作流，请补充：{missing}。"

    @staticmethod
    def _expanded_queries(
        question: str, slots: dict[str, str]
    ) -> list[str]:
        glossary = {
            "在线同伴": "online peers online peer support",
            "同伴支持": "peer support social support",
            "慢性病": "chronic illness chronic pain",
            "健康恐惧": "health fears health anxiety",
            "情绪支持": "emotional support",
            "信息支持": "informational support advice",
            "医生医疗团队": (
                "physicians medical team medical team joining behavior "
                "physician performance"
            ),
            "医疗团队": (
                "medical team physician team joining behavior "
                "physician performance"
            ),
            "医生团队": "online physician teams online medical teams",
            "医生表现": "physician performance doctor performance",
            "不同风险": "disease risk risk categories risk stratification",
            "团队作用": "team effect impact performance",
            "团队结构": "team structure team composition heterogeneity",
            "复杂网络": "complex networks",
            "扩散": "diffusion rumor spreading",
            "系统脆弱性": "structural fragility network robustness",
            "研究空白": "research gap limitations future research",
            "风险分层": "risk stratification risk classification risk tiering",
            "风险分级": "risk stratification risk grading",
            "糖尿病": "diabetes diabetes mellitus",
            "高血压": "hypertension high blood pressure",
            "患者决策": "patient decision-making patient choice",
            "患者选择": "patient choice physician selection",
            "不同群体": "patient subgroups heterogeneity",
        }
        matched = [
            english for chinese, english in glossary.items()
            if chinese in question or any(chinese in value for value in slots.values())
        ]
        slot_query = " ".join(
            slots.get(key, "")
            for key in (
                "factor",
                "outcome",
                "population",
                "method",
                "comparison_a",
                "comparison_b",
            )
            if slots.get(key)
        )
        return list(
            dict.fromkeys(
                query.strip()
                for query in (" ".join(matched), slot_query)
                if query.strip()
            )
        )

    @staticmethod
    def _workflow_queries(
        intent: ResearchIntent, slots: dict[str, str]
    ) -> list[str]:
        topic = slots.get("topic", "")
        if intent == ResearchIntent.MECHANISM_ANALYSIS:
            return [
                f"{topic} mechanism pathway mediation effect",
                f"{topic} 机制 路径 中介 影响",
            ]
        if intent == ResearchIntent.RELATION_ANALYSIS:
            return [
                f"{topic} cross-document synthesis relationship",
                f"{topic} 跨文献 关联 共同点 差异 边界",
            ]
        if intent == ResearchIntent.COMPARISON:
            return [
                f"{slots.get('comparison_a', '')} {topic}",
                f"{slots.get('comparison_b', '')} {topic}",
            ]
        if intent == ResearchIntent.METHOD_REVIEW:
            return [
                f"{topic} method data sample variables measurement",
                f"{topic} 方法 数据 样本 变量 测量",
            ]
        if intent == ResearchIntent.RESEARCH_GAP:
            return [
                f"{topic} limitations future research research gap",
                f"{topic} 局限 未来研究 研究空白 展望",
            ]
        if intent == ResearchIntent.DOCUMENT_SPECIFIC:
            return [slots.get("document_title", topic)]
        if intent == ResearchIntent.EVIDENCE_LOOKUP:
            return [slots.get("focus", "") or topic]
        return [topic]


class MultiRoundRetriever:
    def __init__(self, tools: ResearchTools, rrf_k: int = 60) -> None:
        self.tools = tools
        self.rrf_k = rrf_k

    def retrieve(
        self,
        rounds: list[RetrievalRound],
        *,
        max_evidence: int,
        space_id: str | None,
        anchor_query: str | None = None,
    ) -> tuple[list[EvidenceItem], list[RetrievalCall]]:
        calls: list[RetrievalCall] = []
        fused_scores: dict[str, float] = {}
        coverage_scores: dict[str, float] = {}
        title_scores: dict[str, float] = {}
        evidence_by_id: dict[str, EvidenceItem] = {}
        jobs = [
            (round_plan.round_name, query)
            for round_plan in rounds
            for query in round_plan.queries
            if query.strip()
        ]
        # Retrieval rounds are logically independent. Start them together,
        # then consume results in plan order so fusion and audit traces remain
        # deterministic.
        with ThreadPoolExecutor(
            max_workers=min(4, max(1, len(jobs))),
            thread_name_prefix="retrieval",
        ) as pool:
            futures = [
                pool.submit(
                    self.tools.search_local_literature,
                    query,
                    limit=max(max_evidence, 8),
                    space_id=space_id,
                )
                for _, query in jobs
            ]
            for (round_name, query), future in zip(jobs, futures):
                try:
                    results = future.result()
                except ToolInvocationError as exc:
                    calls.append(
                        RetrievalCall(
                            round_name,
                            query,
                            [],
                            error_type=type(exc).__name__,
                            attempts=exc.attempts,
                            timed_out=exc.timed_out,
                        )
                    )
                    continue
                calls.append(
                    RetrievalCall(round_name, query, results)
                )
                for rank, item in enumerate(results, start=1):
                    evidence_by_id[item.chunk_id] = item
                    fused_scores[item.chunk_id] = (
                        fused_scores.get(item.chunk_id, 0.0)
                        + 1.0 / (self.rrf_k + rank)
                    )
                    coverage_scores[item.chunk_id] = max(
                        coverage_scores.get(item.chunk_id, 0.0),
                        self._semantic_coverage(
                            item, anchor_query or query
                        ),
                    )
                    title_scores[item.chunk_id] = max(
                        title_scores.get(item.chunk_id, 0.0),
                        self._title_alignment(
                            item.title, anchor_query or query
                        ),
                    )
        anchor = (anchor_query or "").lower()
        literature_finding = any(
            marker in anchor
            for marker in (
                "找出", "找到", "寻找", "相似论文", "相关论文",
                "相关文献", "find paper", "find literature",
                "similar paper", "related paper",
            )
        )
        combined_scores = {
            chunk_id: coverage_scores[chunk_id] + 0.65 * title_scores[chunk_id]
            for chunk_id in evidence_by_id
        }
        ranked = sorted(
            evidence_by_id.values(),
            key=lambda item: (
                title_scores[item.chunk_id] if literature_finding else 0.0,
                combined_scores[item.chunk_id],
                title_scores[item.chunk_id],
                coverage_scores[item.chunk_id],
                fused_scores[item.chunk_id],
            ),
            reverse=True,
        )
        selected: list[EvidenceItem] = []
        per_document: dict[str, int] = {}
        seen_pages: set[tuple[str, int]] = set()
        relevance_scores = (
            combined_scores if literature_finding else coverage_scores
        )
        best_coverage = max(relevance_scores.values(), default=0.0)
        # RRF only measures repeated retrieval, not semantic relevance.  When
        # none of the retrieved pages matches a complete concept from the
        # user's question/augmentation, do not let generic workflow words
        # (for example "mechanism" or a lone "gravity") create fake evidence.
        if best_coverage <= 0:
            return [], calls
        minimum_coverage = (
            max(0.12, best_coverage * 0.4)
        )
        for item in ranked:
            if relevance_scores[item.chunk_id] < minimum_coverage:
                continue
            page_key = (item.document_id, item.page_number)
            if page_key in seen_pages:
                continue
            count = per_document.get(item.document_id, 0)
            per_document_limit = 1 if literature_finding else 3
            if count >= per_document_limit:
                continue
            selected.append(
                item.model_copy(
                    update={"score": round(fused_scores[item.chunk_id], 6)}
                )
            )
            per_document[item.document_id] = count + 1
            seen_pages.add(page_key)
            if len(selected) >= max_evidence:
                break
        return selected, calls

    @staticmethod
    def _title_alignment(title: str, query: str) -> float:
        """Measure bilingual document-title alignment after multi-round RRF."""
        normalized_title = title.lower()
        normalized_query = query.lower()
        concepts = (
            (
                ("医生团队", "医疗团队", "医师团队"),
                ("physician team", "physicians' medical team", "medical team"),
            ),
            (
                ("医生", "医师"),
                ("physician", "physicians", "doctor", "doctors"),
            ),
            (
                ("作用", "影响", "效果"),
                ("affect", "effect", "impact", "influence"),
            ),
            (
                ("表现", "绩效"),
                ("performance", "outcome"),
            ),
            (
                ("加入", "参与"),
                ("join", "joining", "participation"),
            ),
            (
                ("在线医疗", "互联网医疗"),
                ("online healthcare", "online medical"),
            ),
            (
                ("风险", "疾病"),
                ("risk", "disease"),
            ),
        )
        mentioned = 0
        matched = 0
        for chinese_terms, english_terms in concepts:
            variants = (*chinese_terms, *english_terms)
            if not any(term in normalized_query for term in variants):
                continue
            mentioned += 1
            if any(term in normalized_title for term in variants):
                matched += 1
        if not mentioned:
            return 0.0
        score = matched / mentioned
        if (
            "medical team" in normalized_title
            and "join" in normalized_title
            and "performance" in normalized_title
            and any(term in normalized_query for term in ("作用", "影响", "effect"))
        ):
            score += 0.2
        return round(min(score, 1.2), 6)

    @staticmethod
    def _semantic_coverage(item: EvidenceItem, query: str) -> float:
        """Score complete user concepts, not arbitrary FTS fragments.

        FTS5 trigram retrieval deliberately uses OR so it can recover from
        wording changes.  It must therefore be followed by a stricter gate:
        Chinese concepts use meaningful three-character windows and English
        concepts use two-word phrases.  A document that only contains a
        fragment such as ``gravity equation`` cannot support a question about
        ``quantum gravity`` and ``event horizon``.
        """
        stopwords = {
            "online", "research", "effect", "result", "findings",
            "evidence", "mechanism", "pathway", "mediation",
            "comparison", "difference", "method", "sample", "variables",
            "future", "this", "that", "with", "from", "into",
        }
        english_words = [
            term.lower()
            for term in re.findall(r"[A-Za-z][A-Za-z-]{2,}", query)
            if term.lower() not in stopwords
        ]
        english_terms = {
            f"{english_words[index]} {english_words[index + 1]}"
            for index in range(len(english_words) - 1)
        }
        # A single long English term is useful only when there is no phrase
        # to preserve its meaning.  This avoids matching "gravity" in an
        # unrelated gravity-model paper.
        if not english_terms:
            english_terms.update(
                term for term in english_words if len(term) >= 5
            )

        generic_cjk = {
            "如何", "怎么", "什么", "哪些", "研究", "文献", "论文",
            "方法", "机制", "影响", "作用", "问题", "证据", "结论",
        }
        cjk_terms: set[str] = {
            phrase
            for phrase in (
                "在线同伴", "同伴支持", "慢性病", "健康恐惧",
                "情绪支持", "信息支持", "医生团队", "医生表现",
                "团队结构", "复杂网络", "系统脆弱性", "研究空白",
                "风险分层", "风险分级",
            )
            if phrase in query
        }
        for group in re.findall(r"[\u4e00-\u9fff]{3,}", query):
            cjk_terms.update(
                group[index : index + 3]
                for index in range(len(group) - 2)
                if group[index : index + 3] not in generic_cjk
            )
        terms = english_terms | cjk_terms
        if not terms:
            return 0.0
        haystack = f"{item.title} {item.quote}".lower()
        matched = sum(1 for term in terms if term.lower() in haystack)
        return round(matched / len(terms), 6)
