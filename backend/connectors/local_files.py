from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException

from backend.schemas.permission import (
    DirectoryInspectResponse,
    FileMetadata,
)
from backend.services.audit_service import AuditService
from backend.services.permission_service import PermissionService


SUPPORTED_EXTENSIONS = {".pdf", ".md", ".txt", ".html", ".htm"}


class LocalFileConnector:
    def __init__(
        self,
        permissions: PermissionService,
        audit: AuditService,
    ) -> None:
        self.permissions = permissions
        self.audit = audit

    def inspect_directory(
        self, permission_id: str, requested_path: str
    ) -> DirectoryInspectResponse:
        path = self.permissions.require_read_scope(permission_id, requested_path)
        if not path.is_dir():
            raise HTTPException(status_code=422, detail="目标不是目录")

        supported: list[FileMetadata] = []
        skipped = 0
        try:
            for item in path.iterdir():
                if item.is_file() and item.suffix.lower() in SUPPORTED_EXTENSIONS:
                    stat = item.stat()
                    supported.append(
                        FileMetadata(
                            name=item.name,
                            extension=item.suffix.lower(),
                            size_bytes=stat.st_size,
                        )
                    )
                else:
                    skipped += 1
        except OSError as exc:
            self.audit.record(
                "directory_inspected",
                "error",
                {
                    "permission_id": permission_id,
                    "path": str(path),
                    "error_type": type(exc).__name__,
                },
            )
            raise HTTPException(status_code=422, detail="目录无法读取") from exc

        supported.sort(key=lambda item: item.name.lower())
        self.audit.record(
            "directory_inspected",
            "success",
            {
                "permission_id": permission_id,
                "path": str(path),
                "supported_count": len(supported),
                "skipped_count": skipped,
            },
        )
        return DirectoryInspectResponse(
            directory_name=path.name,
            supported_files=supported,
            skipped_count=skipped,
        )

