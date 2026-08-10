from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class PermissionAction(str, Enum):
    SELECT_DIRECTORY = "select_directory"
    IMPORT = "import"
    DOWNLOAD = "download"
    DELETE = "delete"
    SYNC = "sync"


class PermissionStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class PermissionRequestCreate(BaseModel):
    action: PermissionAction
    target: str = Field(min_length=1, max_length=2048)
    reason: str = Field(min_length=3, max_length=300)


class PermissionDecision(BaseModel):
    approved: bool


class PermissionRecord(BaseModel):
    id: str
    action: PermissionAction
    target_display: str
    reason: str
    status: PermissionStatus
    risks: list[str]
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None


class DirectoryInspectRequest(BaseModel):
    permission_id: str
    path: str = Field(min_length=1, max_length=2048)


class FileMetadata(BaseModel):
    name: str
    extension: str
    size_bytes: int


class DirectoryInspectResponse(BaseModel):
    directory_name: str
    supported_files: list[FileMetadata]
    skipped_count: int
    recursive: bool = False
    content_read: bool = False

