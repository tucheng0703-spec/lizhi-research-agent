from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from backend.agents.browser_adapter import EgoLiteBrowserAdapter
from backend.repositories.agent_repository import AgentRepository
from backend.repositories.discovery_repository import DiscoveryRepository
from backend.schemas.discovery import (
    AuthenticatedDownloadImportCreate,
    BrowserDownloadArtifact,
    BrowserSessionStart,
    BrowserSessionStatus,
    BrowserSessionView,
    CandidateStatus,
    DownloadJob,
    DownloadStatus,
)
from backend.services.audit_service import AuditService
from backend.services.document_parser import DocumentParser
from backend.services.library_service import LibraryService


BLOCKED_HOST_MARKERS = (
    "sci-hub",
    "libgen",
    "library.lol",
    "annas-archive",
)


class BrowserAutomationService:
    """Visible browser handoff using a dedicated persistent profile."""

    def __init__(
        self,
        repository: DiscoveryRepository,
        library: LibraryService,
        agent_repository: AgentRepository,
        parser: DocumentParser,
        audit: AuditService,
        data_dir: Path,
        downloads_dir: Path,
        adapter: EgoLiteBrowserAdapter,
    ) -> None:
        self.repository = repository
        self.library = library
        self.agent_repository = agent_repository
        self.parser = parser
        self.audit = audit
        self.adapter = adapter
        self.root = (data_dir / "browser_automation").resolve()
        self.sessions_dir = self.root / "sessions"
        self.profile_dir = self.root / "profiles" / "research-access"
        self.staging_dir = self.root / "downloads"
        self.downloads_dir = downloads_dir.resolve()
        for directory in (
            self.sessions_dir,
            self.profile_dir,
            self.staging_dir,
            self.downloads_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.processes: dict[str, subprocess.Popen[bytes]] = {}

    def start(self, payload: BrowserSessionStart) -> BrowserSessionView:
        candidate = self.repository.get_candidate(payload.candidate_id)
        if candidate is None:
            raise ValueError("候选文献不存在")
        if not payload.account_rights_confirmed:
            raise ValueError("必须确认使用本人账号或本人机构订阅权限")
        adapter_status = self.adapter.status()
        if not adapter_status.available:
            raise ValueError(adapter_status.reason)
        self._validate_landing_url(candidate.landing_url)
        active = [
            item
            for item in self.list_sessions()
            if item.status
            in {
                BrowserSessionStatus.STARTING,
                BrowserSessionStatus.AWAITING_USER,
                BrowserSessionStatus.DOWNLOAD_DETECTED,
            }
        ]
        if active:
            raise ValueError("已有浏览器会话运行中，请先完成或关闭当前会话")

        session_id = str(uuid4())
        session_dir = self.sessions_dir / session_id
        session_dir.mkdir(parents=True, exist_ok=False)
        state_file = session_dir / "state.json"
        stop_file = session_dir / "stop.request"
        started_at = datetime.now(UTC)
        initial = {
            "id": session_id,
            "candidate_id": candidate.id,
            "status": BrowserSessionStatus.STARTING.value,
            "landing_url": candidate.landing_url,
            "current_url": candidate.landing_url,
            "downloads": [],
            "error": "",
            "started_at": started_at.isoformat(),
            "updated_at": started_at.isoformat(),
        }
        state_file.write_text(
            json.dumps(initial, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        command = [
            sys.executable,
            "-m",
            "backend.scripts.browser_session_worker",
            "--session-id",
            session_id,
            "--candidate-id",
            candidate.id,
            "--url",
            candidate.landing_url,
            "--profile-dir",
            str(self.profile_dir),
            "--download-dir",
            str(self.staging_dir / session_id),
            "--state-file",
            str(state_file),
            "--stop-file",
            str(stop_file),
        ]
        creationflags = (
            subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        )
        process = subprocess.Popen(
            command,
            cwd=str(Path(__file__).resolve().parents[2]),
            creationflags=creationflags,
        )
        self.processes[session_id] = process
        self.audit.record(
            "authenticated_browser_session",
            "started",
            {
                "session_id": session_id,
                "candidate_id": candidate.id,
                "landing_host": urlparse(candidate.landing_url).hostname,
                "profile": "dedicated_research_access",
            },
        )
        time.sleep(0.15)
        return self.get(session_id)

    def get(self, session_id: str) -> BrowserSessionView:
        state_file = self._session_dir(session_id) / "state.json"
        if not state_file.exists():
            raise ValueError("浏览器会话不存在")
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError("浏览器会话状态暂时不可读，请稍后重试") from exc
        updated_at = datetime.fromisoformat(data["updated_at"])
        if (
            data["status"]
            in {
                BrowserSessionStatus.STARTING.value,
                BrowserSessionStatus.AWAITING_USER.value,
                BrowserSessionStatus.DOWNLOAD_DETECTED.value,
            }
            and (datetime.now(UTC) - updated_at).total_seconds() > 10
        ):
            data["status"] = BrowserSessionStatus.FAILED.value
            data["error"] = "浏览器工作进程已停止；请重新开始会话"
            data["updated_at"] = datetime.now(UTC).isoformat()
            state_file.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        candidate = self.repository.get_candidate(data["candidate_id"])
        site_name = self._site_name(data.get("current_url") or data["landing_url"])
        return BrowserSessionView(
            id=data["id"],
            candidate_id=data["candidate_id"],
            status=BrowserSessionStatus(data["status"]),
            landing_url=data["landing_url"],
            current_url=data.get("current_url") or data["landing_url"],
            site_name=site_name,
            profile_path=str(self.profile_dir),
            preserves_login_state=True,
            requires_user_action=True,
            downloads=[BrowserDownloadArtifact(**item) for item in data.get("downloads", [])],
            instructions=self._instructions(candidate.title if candidate else "目标论文"),
            error=data.get("error", ""),
            started_at=datetime.fromisoformat(data["started_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
        )

    def list_sessions(self, limit: int = 20) -> list[BrowserSessionView]:
        directories = sorted(
            (item for item in self.sessions_dir.iterdir() if item.is_dir()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        sessions: list[BrowserSessionView] = []
        for item in directories[:limit]:
            try:
                sessions.append(self.get(item.name))
            except ValueError:
                continue
        return sessions

    def close(self, session_id: str) -> BrowserSessionView:
        session_dir = self._session_dir(session_id)
        (session_dir / "stop.request").touch(exist_ok=True)
        process = self.processes.get(session_id)
        if process:
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()
        time.sleep(0.1)
        return self.get(session_id)

    def import_latest(
        self, payload: AuthenticatedDownloadImportCreate
    ) -> DownloadJob:
        if not payload.rights_attested:
            raise ValueError("必须确认下载来自本人合法账号或机构订阅")
        session = self.get(payload.session_id)
        if session.candidate_id != payload.candidate_id:
            raise ValueError("浏览器会话与候选文献不一致")
        if not session.downloads:
            raise ValueError("尚未检测到下载文件，请在浏览器中使用平台正常下载按钮")
        candidate = self.repository.get_candidate(payload.candidate_id)
        if candidate is None:
            raise ValueError("候选文献不存在")
        artifact = session.downloads[-1]
        source = Path(artifact.local_path).resolve()
        session_download_dir = (self.staging_dir / session.id).resolve()
        if session_download_dir not in source.parents or not source.is_file():
            raise ValueError("下载文件不在受控暂存目录")
        with source.open("rb") as handle:
            signature = handle.read(8)
        if not signature.startswith(b"%PDF-"):
            raise ValueError("下载内容不是 PDF，可能是登录页或错误页面")
        parsed = self.parser.parse(source)
        self._verify_candidate(candidate.title, candidate.doi, parsed.title, parsed.doi)

        job = self.repository.create_download_job(
            candidate,
            payload.space_id,
            source_url=artifact.source_url or session.current_url,
            rights_basis="user_authenticated_subscription_attested",
        )
        self.repository.update_download_job(job.id, DownloadStatus.DOWNLOADING)
        destination = (
            self.downloads_dir
            / f"{self._safe_filename(candidate.title)}-{job.id[:8]}.pdf"
        ).resolve()
        if self.downloads_dir not in destination.parents:
            raise ValueError("正式下载目标超出项目下载目录")
        try:
            shutil.copy2(source, destination)
            hasher = hashlib.sha256()
            with destination.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    hasher.update(chunk)
            digest = hasher.hexdigest()
            size = destination.stat().st_size
            self.repository.update_download_job(
                job.id,
                DownloadStatus.DOWNLOADED,
                final_url=session.current_url,
                local_path=str(destination),
                sha256=digest,
                size_bytes=size,
            )
            batch = self.library.import_downloaded_file(
                destination,
                payload.space_id,
            )
            self.agent_repository.rebuild_index()
            if batch.failed:
                raise RuntimeError("PDF 校验成功，但导入研究空间失败")
            self.repository.update_download_job(
                job.id,
                DownloadStatus.IMPORTED,
                final_url=session.current_url,
                local_path=str(destination),
                sha256=digest,
                size_bytes=size,
                completed=True,
            )
            self.repository.update_candidate_status(
                candidate.id,
                CandidateStatus.IMPORTED,
            )
            self.audit.record(
                "authenticated_literature_import",
                "completed",
                {
                    "session_id": session.id,
                    "candidate_id": candidate.id,
                    "space_id": payload.space_id,
                    "sha256": digest,
                    "size_bytes": size,
                    "rights_basis": "user_authenticated_subscription_attested",
                },
            )
        except Exception as exc:
            self.repository.update_download_job(
                job.id,
                DownloadStatus.FAILED,
                local_path=str(destination) if destination.exists() else "",
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
                completed=True,
            )
            raise
        completed = self.repository.get_download_job(job.id)
        if completed is None:
            raise RuntimeError("下载任务记录丢失")
        return completed

    def _session_dir(self, session_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f-]{36}", session_id):
            raise ValueError("浏览器会话 ID 无效")
        directory = (self.sessions_dir / session_id).resolve()
        if self.sessions_dir not in directory.parents:
            raise ValueError("浏览器会话路径无效")
        return directory

    @staticmethod
    def _validate_landing_url(url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("只允许打开 HTTPS 论文落地页")
        host = parsed.hostname.casefold()
        if any(marker in host for marker in BLOCKED_HOST_MARKERS):
            raise ValueError("该来源不在合规浏览器自动化范围内")

    @staticmethod
    def _site_name(url: str) -> str:
        host = (urlparse(url).hostname or "").casefold()
        if "cnki.net" in host:
            return "中国知网"
        if "sciencedirect.com" in host or "elsevier.com" in host:
            return "Elsevier / ScienceDirect"
        if "doi.org" in host:
            return "DOI 出版商跳转页"
        return host or "论文来源网站"

    @staticmethod
    def _instructions(title: str) -> list[str]:
        return [
            f"核对当前页面题名是否为：{title}",
            "首次使用时由你本人完成登录、学校统一认证、扫码或验证码",
            "确认页面显示本人账号或机构拥有全文访问权限",
            "点击网站正常提供的 PDF/全文下载按钮；智能体会监测下载完成",
            "回到科研智能体确认导入，系统将校验 PDF、题名或 DOI 后入库",
        ]

    @staticmethod
    def _verify_candidate(
        expected_title: str,
        expected_doi: str | None,
        parsed_title: str,
        parsed_doi: str | None,
    ) -> None:
        normalize_doi = lambda value: (value or "").lower().removeprefix("https://doi.org/").strip()
        if expected_doi and parsed_doi:
            if normalize_doi(expected_doi) != normalize_doi(parsed_doi):
                raise ValueError("PDF DOI 与候选论文不一致，已阻止错误导入")
            return
        expected = BrowserAutomationService._title_tokens(expected_title)
        actual = BrowserAutomationService._title_tokens(parsed_title)
        if not expected or not actual:
            raise ValueError("无法从 PDF 提取足够题名信息，请人工核对后再处理")
        similarity = len(expected & actual) / max(1, len(expected | actual))
        if similarity < 0.32:
            raise ValueError("PDF 题名与候选论文相似度过低，已阻止错误导入")

    @staticmethod
    def _title_tokens(value: str) -> set[str]:
        normalized = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", value.lower())
        latin = {token for token in normalized.split() if len(token) > 2}
        chinese = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
        bigrams = {chinese[index:index + 2] for index in range(len(chinese) - 1)}
        return latin | bigrams

    @staticmethod
    def _safe_filename(title: str) -> str:
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
        return (cleaned[:120] or "literature").rstrip(" .")
