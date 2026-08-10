from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class DocumentStatus(str, Enum):
    IDENTIFIED = "identified"
    PARSING = "parsing"
    PARSED = "parsed"
    DUPLICATE = "duplicate"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class BatchStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ResearchSpaceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    discipline: str = Field(default="", max_length=120)
    research_question: str = Field(default="", max_length=1000)


class ResearchSpace(BaseModel):
    id: str
    name: str
    discipline: str
    research_question: str
    created_at: datetime


class LibraryPreviewRequest(BaseModel):
    permission_id: str
    path: str = Field(min_length=1, max_length=2048)
    recursive: bool = True


class ExtensionCount(BaseModel):
    extension: str
    count: int
    size_bytes: int
    supported: bool


class LibraryPreviewResponse(BaseModel):
    directory_name: str
    total_files: int
    supported_files: int
    unsupported_files: int
    total_size_bytes: int
    by_extension: list[ExtensionCount]
    estimated_minutes_low: int
    estimated_minutes_high: int
    recursive: bool
    content_read: bool = False


class ImportCreate(BaseModel):
    permission_id: str
    path: str = Field(min_length=1, max_length=2048)
    space_id: str
    recursive: bool = True


class ImportBatch(BaseModel):
    id: str
    space_id: str
    directory_name: str
    status: BatchStatus
    total: int
    processed: int
    imported: int
    duplicates: int
    failed: int
    unsupported: int
    created_at: datetime
    completed_at: datetime | None = None


class DocumentSummary(BaseModel):
    id: str
    file_name: str
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    language: str
    page_count: int
    text_char_count: int
    status: DocumentStatus
    duplicate_of_id: str | None
    duplicate_reason: str | None
    source_count: int
    imported_at: datetime


class DocumentSource(BaseModel):
    id: str
    relative_path: str
    file_name: str
    size_bytes: int
    modified_at: datetime


class DocumentCard(BaseModel):
    document_id: str
    research_question: str = ""
    methods: str = ""
    datasets: str = ""
    metrics: str = ""
    conclusions: str = ""
    limitations: str = ""
    keywords: list[str] = Field(default_factory=list)
    notes: str = ""
    read_status: str = "unread"
    updated_at: datetime


class DocumentCardUpdate(BaseModel):
    research_question: str = Field(default="", max_length=4000)
    methods: str = Field(default="", max_length=4000)
    datasets: str = Field(default="", max_length=4000)
    metrics: str = Field(default="", max_length=4000)
    conclusions: str = Field(default="", max_length=8000)
    limitations: str = Field(default="", max_length=8000)
    keywords: list[str] = Field(default_factory=list, max_length=40)
    notes: str = Field(default="", max_length=12000)
    read_status: str = Field(default="unread", pattern="^(unread|reading|read)$")


class DocumentDetail(DocumentSummary):
    abstract: str
    journal: str
    metadata_sources: dict[str, str]
    parse_error: str | None
    sources: list[DocumentSource]
    card: DocumentCard


class LibraryStats(BaseModel):
    documents: int
    sources: int
    parsed: int
    duplicates: int
    failed: int
    unsupported: int
    total_pages: int
