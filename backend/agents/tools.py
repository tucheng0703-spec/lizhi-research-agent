from __future__ import annotations

import re

from backend.repositories.agent_repository import AgentRepository
from backend.schemas.agent import (
    AgentCitation,
    DocumentCandidate,
    EvidenceItem,
)


class ResearchTools:
    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository

    def search_local_literature(
        self,
        query: str,
        *,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[EvidenceItem]:
        self.repository.ensure_index()
        return self.repository.search(query, limit=limit, space_id=space_id)

    def validate_citations(
        self, answer: str, citations: list[AgentCitation]
    ) -> tuple[bool, list[str]]:
        errors: list[str] = []
        defined = {citation.marker for citation in citations}
        used = {int(value) for value in re.findall(r"〔(\d+)〕", answer)}
        missing = sorted(used - defined)
        if missing:
            errors.append(f"答案使用了未定义引用：{missing}")
        unused = sorted(defined - used)
        if unused:
            errors.append(f"引用未在答案中使用：{unused}")
        if not used:
            errors.append("答案没有引用标记")
        for citation in citations:
            if not self.repository.page_contains_quote(
                citation.document_id,
                citation.page_number,
                citation.quote,
            ):
                errors.append(
                    f"[{citation.marker}] 原文片段不属于对应页码"
                )
        return not errors, errors

    def locate_relevant_documents(
        self,
        query: str,
        *,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[DocumentCandidate]:
        return self.repository.locate_documents(
            query,
            limit=limit,
            space_id=space_id,
        )

    def deep_read_documents(
        self,
        query: str,
        document_ids: list[str],
        *,
        limit: int = 10,
    ) -> list[EvidenceItem]:
        return self.repository.deep_read_documents(
            query,
            document_ids,
            limit=limit,
        )

    def read_document_metadata(
        self,
        document_id: str,
    ) -> EvidenceItem | None:
        return self.repository.document_metadata_evidence(document_id)
