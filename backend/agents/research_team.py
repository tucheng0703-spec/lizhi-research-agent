from __future__ import annotations

import re
from dataclasses import dataclass

from backend.agents.intent import IntentDecision, SessionContext
from backend.agents.tools import ResearchTools
from backend.schemas.agent import (
    AgentCitation,
    DocumentCandidate,
    EvidenceItem,
    ResearchIntent,
    ResearchMemory,
)


@dataclass(slots=True)
class TeamRoute:
    resolved_question: str
    roles: list[str]
    memory_used: list[str]


class MemoryAgent:
    """Resolve references and maintain evidence-safe research memory."""

    reference_markers = (
        "这个内容",
        "这个问题",
        "它",
        "那",
        "上述",
        "前面",
        "刚才",
        "现有文献",
        "进一步",
    )

    def resolve(
        self,
        question: str,
        context: SessionContext,
    ) -> tuple[str, list[str]]:
        memory = context.memory
        used: list[str] = []
        resolved = question.strip()
        if any(marker in question for marker in self.reference_markers):
            if memory.current_topic:
                resolved += f"；延续研究主题：{memory.current_topic}"
                used.append("current_topic")
            elif memory.recent_questions:
                resolved += f"；上一轮问题：{memory.recent_questions[-1]}"
                used.append("recent_question")
            if memory.research_goal and memory.research_goal not in resolved:
                resolved += f"；研究目标：{memory.research_goal}"
                used.append("research_goal")
        if memory.preferences:
            used.append("preferences")
        return resolved, used

    def update(
        self,
        memory: ResearchMemory,
        question: str,
        decision: IntentDecision,
        citations: list[AgentCitation],
    ) -> ResearchMemory:
        topic = (
            decision.slots.get("topic")
            or decision.slots.get("focus")
            or memory.current_topic
        )
        if any(marker in question for marker in self.reference_markers):
            topic = memory.current_topic or topic
        entities = [
            value
            for key, value in decision.slots.items()
            if key in {
                "focus",
                "factor",
                "outcome",
                "population",
                "comparison_a",
                "comparison_b",
                "document_title",
            }
            and value
        ]
        preferences = list(memory.preferences)
        if any(marker in question for marker in ("我希望", "请记住", "以后")):
            preferences.append(question[:180])
        recent_questions = list(
            dict.fromkeys(
                [
                    *memory.recent_questions[-5:],
                    question[:500],
                ]
            )
        )[-6:]
        return ResearchMemory(
            current_topic=(topic or "")[:400],
            research_goal=(
                memory.research_goal
                or (question[:300] if len(memory.recent_questions) == 0 else "")
            ),
            entities=list(dict.fromkeys([*memory.entities, *entities]))[-20:],
            constraints=memory.constraints[-12:],
            recent_questions=recent_questions,
            key_document_ids=list(
                dict.fromkeys(
                    [
                        *memory.key_document_ids[-12:],
                        *(item.document_id for item in citations),
                    ]
                )
            )[-20:],
            preferences=list(dict.fromkeys(preferences))[-10:],
        )


class CoordinatorAgent:
    """Route work; it does not retrieve or author evidence itself."""

    def __init__(self, memory_agent: MemoryAgent) -> None:
        self.memory_agent = memory_agent

    def route(
        self,
        question: str,
        context: SessionContext,
        decision: IntentDecision,
    ) -> TeamRoute:
        resolved, memory_used = self.memory_agent.resolve(question, context)
        roles = [
            "research_coordinator",
            "literature_researcher",
        ]
        if decision.intent != ResearchIntent.EVIDENCE_LOOKUP:
            roles.append("research_analyst")
        return TeamRoute(resolved, roles, memory_used)

    @staticmethod
    def _is_title_lookup(question: str) -> bool:
        return bool(
            re.search(
                r"找|查|哪篇|哪一篇|相关文献|相关论文|find|paper",
                question,
                re.IGNORECASE,
            )
        )


class LiteratureScoutAgent:
    def __init__(self, tools: ResearchTools) -> None:
        self.tools = tools

    def locate(
        self,
        query: str,
        *,
        space_id: str | None,
        limit: int,
    ) -> list[DocumentCandidate]:
        return self.tools.locate_relevant_documents(
            query,
            limit=limit,
            space_id=space_id,
        )


class DocumentReaderAgent:
    def __init__(self, tools: ResearchTools) -> None:
        self.tools = tools

    def read(
        self,
        query: str,
        candidates: list[DocumentCandidate],
        *,
        limit: int,
    ) -> list[EvidenceItem]:
        return self.tools.deep_read_documents(
            query,
            [item.document_id for item in candidates],
            limit=limit,
        )


class CitationVerifierAgent:
    def __init__(self, tools: ResearchTools) -> None:
        self.tools = tools

    def validate(
        self,
        answer: str,
        citations: list[AgentCitation],
    ) -> tuple[bool, list[str]]:
        return self.tools.validate_citations(answer, citations)
