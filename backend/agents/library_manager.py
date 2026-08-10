from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from backend.repositories.agent_repository import AgentRepository
from backend.repositories.document_repository import DocumentRepository
from backend.schemas.document import (
    BatchStatus,
    ImportBatch,
    ImportCreate,
    LibraryPreviewRequest,
    LibraryPreviewResponse,
    ResearchSpace,
)
from backend.schemas.permission import (
    PermissionAction,
    PermissionRequestCreate,
)
from backend.services.library_service import LibraryService
from backend.services.permission_service import PermissionService


@dataclass(slots=True)
class LibraryImportResult:
    space: ResearchSpace
    preview: LibraryPreviewResponse
    batch: ImportBatch
    indexed_pages: int
    indexed_chunks: int


class PersonalLibraryManager:
    """Connects an explicitly approved local folder to the research agent."""

    def __init__(
        self,
        documents: DocumentRepository,
        permissions: PermissionService,
        library: LibraryService,
        agent_repository: AgentRepository,
    ) -> None:
        self.documents = documents
        self.permissions = permissions
        self.library = library
        self.agent_repository = agent_repository

    def request_import(self, path: Path):
        return self.permissions.request(
            PermissionRequestCreate(
                action=PermissionAction.IMPORT,
                target=str(path),
                reason="将用户明确选择的本地文献加入个人科研证据库",
            )
        )

    def preview_approved(
        self, permission_id: str, path: Path, recursive: bool
    ) -> LibraryPreviewResponse:
        return self.library.preview(
            LibraryPreviewRequest(
                permission_id=permission_id,
                path=str(path),
                recursive=recursive,
            )
        )

    def import_approved(
        self,
        permission_id: str,
        path: Path,
        *,
        space_name: str,
        discipline: str,
        research_question: str,
        recursive: bool,
        timeout_seconds: float = 3600,
    ) -> LibraryImportResult:
        space = self._find_or_create_space(
            space_name, discipline, research_question
        )
        preview = self.preview_approved(
            permission_id, path, recursive
        )
        batch = self.library.start_import(
            ImportCreate(
                permission_id=permission_id,
                path=str(path),
                space_id=space.id,
                recursive=recursive,
            )
        )
        deadline = time.monotonic() + timeout_seconds
        while batch.status in {BatchStatus.PENDING, BatchStatus.RUNNING}:
            if time.monotonic() >= deadline:
                raise TimeoutError("文献导入超时，后台批次仍保留，可稍后查看")
            time.sleep(0.1)
            current = self.documents.get_batch(batch.id)
            if current is None:
                raise RuntimeError("文献导入批次记录丢失")
            batch = current
        if batch.status != BatchStatus.COMPLETED:
            raise RuntimeError("文献导入批次失败")
        index = self.agent_repository.rebuild_index()
        return LibraryImportResult(
            space=space,
            preview=preview,
            batch=batch,
            indexed_pages=index.pages,
            indexed_chunks=index.chunks,
        )

    def _find_or_create_space(
        self,
        name: str,
        discipline: str,
        research_question: str,
    ) -> ResearchSpace:
        normalized = name.strip()
        for space in self.documents.list_spaces():
            if space.name.casefold() == normalized.casefold():
                return space
        return self.documents.create_space(
            normalized, discipline.strip(), research_question.strip()
        )
