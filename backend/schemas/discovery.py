from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class DiscoverySource(str, Enum):
    CROSSREF = "crossref"
    OPENALEX = "openalex"


class AccessRoute(str, Enum):
    OPEN_ACCESS = "open_access"
    AUTHENTICATED = "authenticated_subscription"
    METADATA_ONLY = "metadata_only"
    UNKNOWN = "unknown"


class CandidateStatus(str, Enum):
    DISCOVERED = "discovered"
    DOWNLOADED = "downloaded"
    IMPORTED = "imported"
    REJECTED = "rejected"
    FAILED = "failed"


class DownloadStatus(str, Enum):
    PENDING = "pending"
    DOWNLOADING = "downloading"
    DOWNLOADED = "downloaded"
    IMPORTED = "imported"
    FAILED = "failed"


class BrowserSessionStatus(str, Enum):
    STARTING = "starting"
    AWAITING_USER = "awaiting_user"
    DOWNLOAD_DETECTED = "download_detected"
    CLOSED = "closed"
    FAILED = "failed"


class DiscoverySearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=1000)
    sources: list[DiscoverySource] = Field(
        default_factory=lambda: [
            DiscoverySource.CROSSREF,
            DiscoverySource.OPENALEX,
        ]
    )
    limit: int = Field(default=10, ge=1, le=50)
    year_from: int | None = Field(default=None, ge=1800, le=2200)
    year_to: int | None = Field(default=None, ge=1800, le=2200)
    require_open_access: bool = False


class DiscoveryCandidate(BaseModel):
    id: str
    search_id: str
    source: DiscoverySource
    external_id: str
    doi: str | None
    title: str
    authors: list[str]
    year: int | None
    venue: str
    abstract: str
    landing_url: str
    pdf_url: str | None
    access_route: AccessRoute
    is_open_access: bool
    license: str | None
    rights_basis: str
    status: CandidateStatus
    discovered_at: datetime


class DiscoverySearchResponse(BaseModel):
    search_id: str
    query: str
    candidates: list[DiscoveryCandidate]
    warnings: list[str]


class OpenAccessDownloadCreate(BaseModel):
    candidate_id: str
    permission_id: str
    space_id: str
    rights_attested: bool
    intended_use: str = Field(
        default="personal_research",
        pattern="^(personal_research|teaching|text_data_mining)$",
    )


class DownloadJob(BaseModel):
    id: str
    candidate_id: str
    space_id: str
    status: DownloadStatus
    source_url: str
    final_url: str
    local_path: str
    sha256: str
    size_bytes: int
    rights_basis: str
    license: str | None
    error: str
    created_at: datetime
    completed_at: datetime | None


class BrowserAdapterStatus(BaseModel):
    name: str
    available: bool
    platform: str
    command: str | None
    reason: str
    preserves_login_state: bool


class BrowserHandoff(BaseModel):
    candidate_id: str
    landing_url: str
    adapter: BrowserAdapterStatus
    requires_user_action: bool
    instructions: list[str]
    prohibited_actions: list[str]


class BrowserSessionStart(BaseModel):
    candidate_id: str
    account_rights_confirmed: bool


class BrowserDownloadArtifact(BaseModel):
    file_name: str
    local_path: str
    source_url: str
    size_bytes: int
    detected_at: datetime


class BrowserSessionView(BaseModel):
    id: str
    candidate_id: str
    status: BrowserSessionStatus
    landing_url: str
    current_url: str
    site_name: str
    profile_path: str
    preserves_login_state: bool
    requires_user_action: bool
    downloads: list[BrowserDownloadArtifact]
    instructions: list[str]
    error: str
    started_at: datetime
    updated_at: datetime


class AuthenticatedDownloadImportCreate(BaseModel):
    session_id: str
    candidate_id: str
    space_id: str
    rights_attested: bool
    intended_use: str = Field(
        default="personal_research",
        pattern="^(personal_research|teaching)$",
    )
