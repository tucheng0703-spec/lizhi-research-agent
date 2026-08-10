from __future__ import annotations

import hashlib
import math
import mimetypes
import threading
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException

from backend.repositories.document_repository import DocumentRepository
from backend.schemas.document import (
    BatchStatus,
    DocumentStatus,
    ExtensionCount,
    ImportBatch,
    ImportCreate,
    LibraryPreviewRequest,
    LibraryPreviewResponse,
)
from backend.services.audit_service import AuditService
from backend.services.document_parser import (
    DocumentParser,
    UnsupportedDocumentError,
)
from backend.services.permission_service import PermissionService


class LibraryService:
    def __init__(
        self,
        repository: DocumentRepository,
        parser: DocumentParser,
        permissions: PermissionService,
        audit: AuditService,
    ) -> None:
        self.repository = repository
        self.parser = parser
        self.permissions = permissions
        self.audit = audit
        self._threads: dict[str, threading.Thread] = {}
        self._thread_lock = threading.Lock()

    def preview(self, payload: LibraryPreviewRequest) -> LibraryPreviewResponse:
        root = self.permissions.require_read_scope(
            payload.permission_id, payload.path
        )
        if not root.is_dir():
            raise HTTPException(status_code=422, detail="目标不是目录")
        files = self._discover(root, payload.recursive)
        groups: dict[str, dict[str, int | bool]] = defaultdict(
            lambda: {"count": 0, "size": 0, "supported": False}
        )
        supported = 0
        total_size = 0
        for path in files:
            extension = path.suffix.lower() or "[no-ext]"
            is_supported = extension in self.parser.supported_extensions
            groups[extension]["count"] = int(groups[extension]["count"]) + 1
            groups[extension]["size"] = int(groups[extension]["size"]) + path.stat().st_size
            groups[extension]["supported"] = is_supported
            supported += int(is_supported)
            total_size += path.stat().st_size

        low = max(1, math.ceil(supported / 45)) if supported else 0
        high = max(low, math.ceil(supported / 18)) if supported else 0
        response = LibraryPreviewResponse(
            directory_name=root.name,
            total_files=len(files),
            supported_files=supported,
            unsupported_files=len(files) - supported,
            total_size_bytes=total_size,
            by_extension=[
                ExtensionCount(
                    extension=extension,
                    count=int(values["count"]),
                    size_bytes=int(values["size"]),
                    supported=bool(values["supported"]),
                )
                for extension, values in sorted(
                    groups.items(), key=lambda item: (-int(item[1]["count"]), item[0])
                )
            ],
            estimated_minutes_low=low,
            estimated_minutes_high=high,
            recursive=payload.recursive,
        )
        self.audit.record(
            "library_previewed",
            "success",
            {
                "path": str(root),
                "total_files": response.total_files,
                "supported_files": response.supported_files,
            },
        )
        return response

    def start_import(self, payload: ImportCreate) -> ImportBatch:
        root = self.permissions.require_read_scope(
            payload.permission_id, payload.path
        )
        if not root.is_dir():
            raise HTTPException(status_code=422, detail="目标不是目录")
        if not self.repository.space_exists(payload.space_id):
            raise HTTPException(status_code=404, detail="研究空间不存在")
        files = self._discover(root, payload.recursive)
        candidates = [
            path
            for path in files
            if path.suffix.lower() in self.parser.known_extensions
        ]
        batch = self.repository.create_batch(
            payload.space_id, str(root), root.name, len(candidates)
        )
        thread = threading.Thread(
            target=self._process_batch,
            args=(batch.id, root, candidates, payload.space_id),
            name=f"import-{batch.id[:8]}",
            daemon=True,
        )
        with self._thread_lock:
            self._threads[batch.id] = thread
        thread.start()
        return batch

    def import_downloaded_file(
        self, path: Path, space_id: str
    ) -> ImportBatch:
        resolved = path.resolve()
        if not resolved.is_file():
            raise ValueError("下载文件不存在")
        if not self.repository.space_exists(space_id):
            raise ValueError("研究空间不存在")
        if resolved.suffix.lower() not in self.parser.known_extensions:
            raise ValueError("下载文件格式不受支持")
        batch = self.repository.create_batch(
            space_id, str(resolved.parent), resolved.parent.name, 1
        )
        self.repository.set_batch_status(batch.id, BatchStatus.RUNNING)
        try:
            outcome = self._import_one(
                batch.id,
                resolved.parent,
                resolved,
                space_id,
            )
            self.repository.increment_batch(batch.id, outcome)
            self.repository.set_batch_status(
                batch.id, BatchStatus.COMPLETED
            )
        except Exception:
            self.repository.set_batch_status(batch.id, BatchStatus.FAILED)
            raise
        completed = self.repository.get_batch(batch.id)
        if completed is None:
            raise RuntimeError("下载文献导入批次丢失")
        return completed

    def _process_batch(
        self,
        batch_id: str,
        root: Path,
        files: list[Path],
        space_id: str,
    ) -> None:
        self.repository.set_batch_status(batch_id, BatchStatus.RUNNING)
        try:
            for path in files:
                outcome = self._import_one(batch_id, root, path, space_id)
                self.repository.increment_batch(batch_id, outcome)
            self.repository.set_batch_status(batch_id, BatchStatus.COMPLETED)
            self.audit.record(
                "library_imported",
                "completed",
                {"batch_id": batch_id, "path": str(root), "files": len(files)},
            )
        except Exception as exc:
            self.repository.set_batch_status(batch_id, BatchStatus.FAILED)
            self.audit.record(
                "library_imported",
                "failed",
                {
                    "batch_id": batch_id,
                    "path": str(root),
                    "error_type": type(exc).__name__,
                },
            )
        finally:
            with self._thread_lock:
                self._threads.pop(batch_id, None)

    def _import_one(
        self, batch_id: str, root: Path, path: Path, space_id: str
    ) -> str:
        try:
            stat = path.stat()
            sha256 = self._sha256(path)
            existing_id = self.repository.find_by_hash(sha256)
            relative_path = str(path.relative_to(root))
            modified_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
            if existing_id:
                document_id = existing_id
                self.repository.add_source(
                    existing_id,
                    str(root),
                    str(path),
                    relative_path,
                    path.name,
                    stat.st_size,
                    modified_at,
                )
                self.repository.link_space(existing_id, space_id)
                existing_status = self.repository.get_document_status(existing_id)
                if existing_status not in {
                    DocumentStatus.FAILED,
                    DocumentStatus.IDENTIFIED,
                }:
                    self.repository.add_import_item(
                        batch_id, str(path), "duplicate_exact", existing_id
                    )
                    return "duplicate"
            else:
                document_id = self.repository.create_identified_document(
                    sha256=sha256,
                    file_name=path.name,
                    extension=path.suffix.lower(),
                    mime_type=mimetypes.guess_type(path.name)[0]
                    or self.parser.mime_type(path),
                    size_bytes=stat.st_size,
                    initial_title=self.parser.clean_filename(path.stem),
                )
                self.repository.add_source(
                    document_id,
                    str(root),
                    str(path),
                    relative_path,
                    path.name,
                    stat.st_size,
                    modified_at,
                )
                self.repository.link_space(document_id, space_id)

            if path.suffix.lower() not in self.parser.supported_extensions:
                message = "CAJ 已登记，但阶段 2 暂不解析"
                self.repository.set_status(
                    document_id, status=self._unsupported_status(), parse_error=message
                )
                self.repository.add_import_item(
                    batch_id, str(path), "unsupported", document_id, message
                )
                return "unsupported"

            self.repository.set_status(document_id, self._parsing_status())
            parsed = self.parser.parse(path)
            metadata = {
                "title": parsed.title,
                "normalized_title": parsed.normalized_title,
                "authors": parsed.authors,
                "year": parsed.year,
                "doi": parsed.doi,
                "abstract": parsed.abstract,
                "journal": parsed.journal,
                "language": parsed.language,
                "sources": parsed.sources,
            }
            self.repository.save_parsed(document_id, metadata, parsed.pages)
            duplicate = self.repository.find_duplicate_candidate(
                document_id, parsed.doi, parsed.normalized_title
            )
            item_status = "imported"
            outcome = "imported"
            if duplicate:
                duplicate_id, reason = duplicate
                self.repository.mark_duplicate(document_id, duplicate_id, reason)
                item_status = f"duplicate_{reason}"
                outcome = "duplicate"
            self.repository.add_import_item(
                batch_id, str(path), item_status, document_id
            )
            return outcome
        except UnsupportedDocumentError as exc:
            self.repository.add_import_item(
                batch_id, str(path), "unsupported", None, str(exc)
            )
            return "unsupported"
        except Exception as exc:
            document_id = locals().get("document_id")
            message = f"{type(exc).__name__}: {str(exc)[:400]}"
            if document_id:
                self.repository.set_status(
                    document_id, DocumentStatus.FAILED, message
                )
            self.repository.add_import_item(
                batch_id, str(path), "failed", document_id, message
            )
            return "failed"

    @staticmethod
    def _discover(root: Path, recursive: bool) -> list[Path]:
        iterator = root.rglob("*") if recursive else root.iterdir()
        return sorted(
            [path for path in iterator if path.is_file()],
            key=lambda item: str(item).lower(),
        )

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _unsupported_status():
        return DocumentStatus.UNSUPPORTED

    @staticmethod
    def _parsing_status():
        return DocumentStatus.PARSING
