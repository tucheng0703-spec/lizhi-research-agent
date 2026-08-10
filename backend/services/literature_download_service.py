from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from backend.repositories.agent_repository import AgentRepository
from backend.repositories.discovery_repository import DiscoveryRepository
from backend.schemas.discovery import (
    AccessRoute,
    CandidateStatus,
    DownloadJob,
    DownloadStatus,
    OpenAccessDownloadCreate,
)
from backend.services.audit_service import AuditService
from backend.services.library_service import LibraryService
from backend.services.permission_service import PermissionService


class LiteratureDownloadService:
    def __init__(
        self,
        repository: DiscoveryRepository,
        permissions: PermissionService,
        library: LibraryService,
        agent_repository: AgentRepository,
        audit: AuditService,
        downloads_dir: Path,
        *,
        client: httpx.Client | None = None,
        max_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        self.repository = repository
        self.permissions = permissions
        self.library = library
        self.agent_repository = agent_repository
        self.audit = audit
        self.downloads_dir = downloads_dir.resolve()
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.client = client or httpx.Client(
            timeout=60,
            headers={"User-Agent": "LizhiResearchAgent/0.4"},
        )
        self.max_bytes = max_bytes

    def download_open_access(
        self, request: OpenAccessDownloadCreate
    ) -> DownloadJob:
        candidate = self.repository.get_candidate(request.candidate_id)
        if candidate is None:
            raise ValueError("候选文献不存在")
        if not request.rights_attested:
            raise ValueError("必须确认开放获取状态与合法使用目的")
        if (
            candidate.access_route != AccessRoute.OPEN_ACCESS
            or not candidate.is_open_access
            or not candidate.pdf_url
        ):
            raise ValueError(
                "该候选不是已确认的开放获取 PDF，必须转浏览器人工处理"
            )
        source_url = self.permissions.require_download_target(
            request.permission_id, candidate.pdf_url
        )
        job = self.repository.create_download_job(
            candidate, request.space_id
        )
        self.repository.update_download_job(
            job.id, DownloadStatus.DOWNLOADING
        )
        part_path: Path | None = None
        final_path: Path | None = None
        try:
            response, final_url = self._open_safe_stream(source_url)
            try:
                suffix = ".pdf"
                filename = (
                    f"{self._safe_filename(candidate.title)}-"
                    f"{job.id[:8]}{suffix}"
                )
                final_path = (self.downloads_dir / filename).resolve()
                if self.downloads_dir not in final_path.parents:
                    raise ValueError("下载目标超出内部下载目录")
                part_path = final_path.with_suffix(".pdf.part")
                digest = hashlib.sha256()
                size = 0
                first = b""
                with part_path.open("wb") as handle:
                    for chunk in response.iter_bytes(1024 * 1024):
                        if not chunk:
                            continue
                        if not first:
                            first = chunk[:8]
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise ValueError("PDF 超过 100 MB 下载上限")
                        digest.update(chunk)
                        handle.write(chunk)
                content_type = response.headers.get(
                    "content-type", ""
                ).lower()
                if not first.startswith(b"%PDF-") and "pdf" not in content_type:
                    raise ValueError("响应不是可验证的 PDF 文件")
                part_path.replace(final_path)
            finally:
                response.close()
            sha256 = digest.hexdigest()
            self.repository.update_download_job(
                job.id,
                DownloadStatus.DOWNLOADED,
                final_url=final_url,
                local_path=str(final_path),
                sha256=sha256,
                size_bytes=size,
            )
            self.repository.update_candidate_status(
                candidate.id, CandidateStatus.DOWNLOADED
            )
            batch = self.library.import_downloaded_file(
                final_path, request.space_id
            )
            self.agent_repository.rebuild_index()
            if batch.failed:
                raise RuntimeError("PDF 已下载，但解析导入失败")
            self.repository.update_download_job(
                job.id,
                DownloadStatus.IMPORTED,
                final_url=final_url,
                local_path=str(final_path),
                sha256=sha256,
                size_bytes=size,
                completed=True,
            )
            self.repository.update_candidate_status(
                candidate.id, CandidateStatus.IMPORTED
            )
            self.audit.record(
                "open_access_literature_download",
                "completed",
                {
                    "job_id": job.id,
                    "candidate_id": candidate.id,
                    "space_id": request.space_id,
                    "size_bytes": size,
                    "sha256": sha256,
                    "rights_basis": candidate.rights_basis,
                },
            )
        except Exception as exc:
            if part_path and part_path.exists():
                part_path.unlink()
            self.repository.update_download_job(
                job.id,
                DownloadStatus.FAILED,
                final_url="",
                local_path=str(final_path) if final_path else "",
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
                completed=True,
            )
            self.repository.update_candidate_status(
                candidate.id, CandidateStatus.FAILED
            )
            self.audit.record(
                "open_access_literature_download",
                "failed",
                {
                    "job_id": job.id,
                    "candidate_id": candidate.id,
                    "error_type": type(exc).__name__,
                },
            )
        completed = self.repository.get_download_job(job.id)
        if completed is None:
            raise RuntimeError("下载任务记录丢失")
        return completed

    def _open_safe_stream(
        self, initial_url: str
    ) -> tuple[httpx.Response, str]:
        current = initial_url
        for _ in range(6):
            self._validate_remote_url(current)
            request = self.client.build_request("GET", current)
            response = self.client.send(request, stream=True)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                response.close()
                if not location:
                    raise ValueError("下载重定向缺少 Location")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
            return response, current
        raise ValueError("下载重定向次数过多")

    @staticmethod
    def _validate_remote_url(url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("只允许 HTTPS 文献下载地址")
        host = parsed.hostname.casefold()
        if host in {"localhost", "localhost.localdomain"}:
            raise ValueError("禁止访问本机地址")
        try:
            addresses = {
                info[4][0]
                for info in socket.getaddrinfo(
                    parsed.hostname, parsed.port or 443
                )
            }
        except socket.gaierror as exc:
            raise ValueError("下载域名无法解析") from exc
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
            ):
                raise ValueError("禁止下载地址解析到私有或保留网络")

    @staticmethod
    def _safe_filename(title: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
        return (cleaned[:120] or "literature").rstrip(" .")
