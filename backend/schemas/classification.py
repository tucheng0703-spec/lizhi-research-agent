from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class ClassificationRebuildRequest(BaseModel):
    space_id: str
    version_key: str = Field(
        default="taxonomy-v1.0.0", min_length=3, max_length=80
    )


class TaxonomyNodeView(BaseModel):
    id: str
    code: str
    level: int
    name_zh: str
    name_en: str
    description_zh: str
    description_en: str
    document_count: int
    children: list["TaxonomyNodeView"] = Field(default_factory=list)


class TaxonomyTreeView(BaseModel):
    space_id: str
    version_id: str
    version_key: str
    status: str
    classified_documents: int
    generated_at: datetime
    nodes: list[TaxonomyNodeView]


class DocumentClassificationView(BaseModel):
    document_id: str
    space_id: str
    version_key: str
    path_zh: list[str]
    path_en: list[str]
    confidence: float
    evidence: dict[str, object]
    reviewed: bool


class ClassificationRebuildResult(BaseModel):
    run_id: str
    space_id: str
    version_id: str
    version_key: str
    total_documents: int
    classified_documents: int
    low_confidence_documents: int
    language_counts: dict[str, int]
    leaf_counts: dict[str, int]
    completed_at: datetime


class ClassifiedDocumentItem(BaseModel):
    id: str
    title: str
    file_name: str
    language: str
    authors: list[str]
    year: int | None
    doi: str | None
    confidence: float
