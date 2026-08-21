from __future__ import annotations

import re
from collections import OrderedDict

from pydantic import ValidationError

from backend.schemas.agent import (
    AgentCitation,
    AnswerPresentation,
    ClaimType,
    DocumentEvidence,
    DocumentEvidenceGroup,
    ResearchClaim,
)


class StructuredAnswerError(ValueError):
    pass


def parse_claim_package(
    payload: dict[str, object],
    valid_markers: set[int],
) -> tuple[str, list[ResearchClaim], list[str], list[str], str]:
    try:
        direct_answer = str(payload.get("direct_answer") or "").strip()
        raw_claims = payload.get("claims") or []
        if not isinstance(raw_claims, list):
            raise StructuredAnswerError("claims 必须是数组")
        claims = [ResearchClaim.model_validate(item) for item in raw_claims]
        conflicts = [str(item) for item in (payload.get("conflicts") or [])]
        gaps = [str(item) for item in (payload.get("evidence_gaps") or [])]
        follow_up = str(payload.get("follow_up_suggestion") or "").strip()
    except (ValidationError, TypeError) as exc:
        raise StructuredAnswerError("结构化回答不符合 Schema") from exc
    if not direct_answer:
        raise StructuredAnswerError("direct_answer 不能为空")
    seen_ids: set[str] = set()
    for claim in claims:
        if claim.claim_id in seen_ids:
            raise StructuredAnswerError(f"重复 claim_id：{claim.claim_id}")
        seen_ids.add(claim.claim_id)
        unknown = set(claim.citation_markers) - valid_markers
        if unknown:
            raise StructuredAnswerError(
                f"主张 {claim.claim_id} 使用未知引用：{sorted(unknown)}"
            )
        if (
            claim.claim_type != ClaimType.RESEARCH_SUGGESTION
            and not claim.citation_markers
        ):
            raise StructuredAnswerError(f"主张 {claim.claim_id} 缺少引用")
    return direct_answer, claims, conflicts, gaps, follow_up


def build_presentation(
    *,
    question: str,
    direct_answer: str,
    claims: list[ResearchClaim],
    conflicts: list[str],
    evidence_gaps: list[str],
    follow_up_suggestion: str,
    citations: list[AgentCitation],
) -> AnswerPresentation:
    claim_support: dict[int, list[str]] = {}
    claim_purpose: dict[int, str] = {}
    for claim in claims:
        for marker in claim.citation_markers:
            claim_support.setdefault(marker, []).append(claim.claim_id)
            claim_purpose.setdefault(marker, claim.claim_type.value)
    direct_markers = sorted(
        marker
        for marker, claim_ids in claim_support.items()
        if claim_ids
    )
    if direct_markers and not re.search(r"〔\d+〕", direct_answer):
        direct_answer += " " + "".join(
            f"〔{marker}〕" for marker in direct_markers
        )

    groups: OrderedDict[str, DocumentEvidenceGroup] = OrderedDict()
    for citation in citations:
        doi_key = re.sub(r"^https?://(dx\.)?doi\.org/", "", citation.doi or "")
        canonical_key = doi_key.strip().casefold() or citation.document_id
        group = groups.get(canonical_key)
        if group is None:
            group = DocumentEvidenceGroup(
                canonical_document_id=citation.document_id,
                title=citation.title,
                authors=citation.authors,
                year=citation.year,
                doi=citation.doi,
                source_files=[citation.relative_path] if citation.relative_path else [],
            )
            groups[canonical_key] = group
        elif citation.relative_path and citation.relative_path not in group.source_files:
            group.source_files.append(citation.relative_path)
            group.duplicate_source_count = len(group.source_files)
        if not any(item.marker == citation.marker for item in group.evidence_items):
            group.evidence_items.append(
                DocumentEvidence(
                    evidence_id=f"e{citation.marker}",
                    marker=citation.marker,
                    page_number=citation.page_number,
                    quote=citation.quote,
                    supports_claim_ids=claim_support.get(citation.marker, []),
                    purpose=claim_purpose.get(citation.marker, "direct_evidence"),
                    verified=citation.verified,
                )
            )
    for group in groups.values():
        group.evidence_items.sort(key=lambda item: (item.page_number, item.marker))

    summary = re.sub(r"\s+", " ", question).strip()
    return AnswerPresentation(
        question_summary=f"你希望基于本地文献核验并回答：{summary}",
        direct_answer=direct_answer,
        claims=claims,
        conflicts=conflicts,
        evidence_gaps=evidence_gaps,
        follow_up_suggestion=follow_up_suggestion,
        documents=list(groups.values()),
    )


def render_presentation(presentation: AnswerPresentation) -> str:
    direct_markers = sorted(
        {
            marker
            for claim in presentation.claims
            if claim.claim_type != ClaimType.RESEARCH_SUGGESTION
            for marker in claim.citation_markers
        }
    )
    direct_answer = presentation.direct_answer
    if direct_markers and not re.search(r"〔\d+〕", direct_answer):
        direct_answer += " " + "".join(
            f"〔{marker}〕" for marker in direct_markers
        )
    sections = [direct_answer]
    if presentation.claims:
        lines = []
        for claim in presentation.claims:
            markers = "".join(f"〔{marker}〕" for marker in claim.citation_markers)
            label = {
                ClaimType.DIRECT_EVIDENCE: "直接证据",
                ClaimType.CROSS_DOCUMENT_INFERENCE: "跨文献推论",
                ClaimType.CONFLICT: "证据冲突",
                ClaimType.RESEARCH_SUGGESTION: "研究建议",
            }[claim.claim_type]
            lines.append(f"【{label}】{claim.text}{markers}")
        sections.append("\n".join(lines))
    if presentation.evidence_gaps:
        sections.append("证据缺口：" + "；".join(presentation.evidence_gaps))
    if presentation.follow_up_suggestion:
        sections.append("下一步：" + presentation.follow_up_suggestion)
    return "\n\n".join(section for section in sections if section)
