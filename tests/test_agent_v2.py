from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from backend.agents.presentation import (
    StructuredAnswerError,
    build_presentation,
    parse_claim_package,
)
from backend.agents.prompting import PromptRegistry
from backend.agents.intent import IntentRecognizer
from backend.agents.workflows import MultiRoundRetriever, RetrievalRound
from backend.repositories.agent_repository import AgentRepository
from backend.repositories.document_repository import DocumentRepository
from backend.schemas.agent import (
    AgentCitation,
    ClaimType,
    EvidenceItem,
    ResearchIntent,
    ResearchMemory,
)


def evidence(document_id: str = "doc-1") -> EvidenceItem:
    return EvidenceItem(
        chunk_id=f"chunk-{document_id}",
        document_id=document_id,
        title="Online peer support and health anxiety",
        authors=["A. Author"],
        year=2024,
        doi="10.1000/example",
        page_number=3,
        quote="Online peer support was associated with lower health anxiety.",
        score=0.91,
        relative_path=f"{document_id}.pdf",
        retrieval_reason="factor_and_outcome_match",
        retrieval_round="exact_keywords",
    )


def citation(marker: int, document_id: str, path: str) -> AgentCitation:
    return AgentCitation(
        marker=marker,
        document_id=document_id,
        title="Same canonical paper",
        authors=["A. Author"],
        year=2024,
        doi="https://doi.org/10.1000/SAME",
        page_number=marker + 2,
        quote=f"Verified quote {marker}",
        relative_path=path,
        verified=True,
    )


def test_prompt_registry_composes_versioned_reproducible_prompt():
    registry = PromptRegistry()
    first = registry.compose(
        intent=ResearchIntent.MECHANISM_ANALYSIS,
        question="在线同伴如何影响健康焦虑？",
        memory=ResearchMemory(current_topic="健康焦虑"),
        evidence=[evidence()],
    )
    second = registry.compose(
        intent=ResearchIntent.MECHANISM_ANALYSIS,
        question="在线同伴如何影响健康焦虑？",
        memory=ResearchMemory(current_topic="健康焦虑"),
        evidence=[evidence()],
    )
    assert first.prompt_id == "research_answer"
    assert first.version == "2.1.0"
    assert first.intent_prompt_id == "mechanism_analysis_v1"
    assert first.prompt_hash == second.prompt_hash
    assert "Memory 只用于理解指代" in first.system_text


def test_claim_schema_rejects_uncited_substantive_claim():
    with pytest.raises(StructuredAnswerError, match="缺少引用"):
        parse_claim_package(
            {
                "direct_answer": "存在关联。",
                "claims": [
                    {
                        "claim_id": "c1",
                        "text": "在线同伴降低健康焦虑。",
                        "claim_type": "direct_evidence",
                        "citation_markers": [],
                    }
                ],
            },
            {1},
        )


def test_presentation_groups_duplicate_doi_and_links_claims():
    claims = parse_claim_package(
        {
            "direct_answer": "两页证据支持同一结论。",
            "claims": [
                {
                    "claim_id": "c1",
                    "text": "同一论文包含两处互补证据。",
                    "claim_type": "direct_evidence",
                    "citation_markers": [1, 2],
                }
            ],
        },
        {1, 2},
    )[1]
    presentation = build_presentation(
        question="这篇论文有什么证据？",
        direct_answer="两页证据支持同一结论。",
        claims=claims,
        conflicts=[],
        evidence_gaps=[],
        follow_up_suggestion="",
        citations=[
            citation(1, "doc-a", "a.pdf"),
            citation(2, "doc-b", "b.pdf"),
        ],
    )
    assert len(presentation.documents) == 1
    document = presentation.documents[0]
    assert document.duplicate_source_count == 2
    assert len(document.evidence_items) == 2
    assert all(item.supports_claim_ids == ["c1"] for item in document.evidence_items)
    assert presentation.claims[0].claim_type == ClaimType.DIRECT_EVIDENCE


def test_agent_repository_migration_adds_trace_columns(tmp_path: Path):
    database = tmp_path / "trace.db"
    DocumentRepository(database)
    AgentRepository(database)
    with sqlite3.connect(database) as connection:
        run_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(agent_runs)")
        }
        step_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(agent_steps)")
        }
    assert {
        "prompt_id",
        "prompt_version",
        "prompt_hash",
        "structured_output_valid",
        "fallback_reason",
        "presentation_json",
        "trace_json",
        "budget_json",
    } <= run_columns
    assert "tool_version" in step_columns


def test_cross_document_relation_question_has_its_own_intent():
    decision = IntentRecognizer().recognize(
        "帮我分析一下这几篇论文之间的关联"
    )
    assert decision.intent == ResearchIntent.RELATION_ANALYSIS
    assert decision.confidence >= 0.8


def test_independent_retrieval_queries_run_concurrently():
    lock = threading.Lock()
    active = 0
    maximum_active = 0

    class FakeTools:
        @staticmethod
        def search_local_literature(query, **kwargs):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.04)
            with lock:
                active -= 1
            return [
                EvidenceItem(
                    chunk_id=f"chunk-{query}",
                    document_id=f"doc-{query}",
                    title=f"alpha beta {query}",
                    authors=[],
                    year=2026,
                    doi=None,
                    page_number=1,
                    quote=f"alpha beta {query} relationship evidence",
                    score=1.0,
                    relative_path=f"{query}.txt",
                )
            ]

    MultiRoundRetriever(FakeTools()).retrieve(
        [RetrievalRound("parallel", ["one", "two", "three"])],
        max_evidence=3,
        space_id=None,
        anchor_query="alpha beta",
    )
    assert maximum_active >= 2
