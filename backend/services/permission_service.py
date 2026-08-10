from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import HTTPException, status

from backend.repositories.permission_repository import PermissionRepository
from backend.schemas.permission import (
    PermissionAction,
    PermissionRecord,
    PermissionRequestCreate,
    PermissionStatus,
)
from backend.services.audit_service import AuditService


LOCAL_ACTIONS = {
    PermissionAction.SELECT_DIRECTORY,
    PermissionAction.IMPORT,
    PermissionAction.DELETE,
    PermissionAction.SYNC,
}
READ_ACTIONS = {
    PermissionAction.SELECT_DIRECTORY,
    PermissionAction.IMPORT,
}
SENSITIVE_PARTS = {
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    "windows",
    "system32",
    "programdata",
}

RISK_COPY = {
    PermissionAction.SELECT_DIRECTORY: [
        "确认后仅允许读取所选目录范围",
        "不会递归扫描，也不会读取文件正文",
    ],
    PermissionAction.IMPORT: [
        "确认后仅允许读取所选目录范围",
        "预检只读取元数据；开始导入后会读取支持格式的正文并写入本地数据库",
        "原始文献不会被移动、修改或上传",
    ],
    PermissionAction.DOWNLOAD: [
        "确认后只允许访问本次指定的 HTTPS 下载地址",
        "下载会在本地 data/downloads 产生新文件并记录哈希与来源",
        "确认不代表可以绕过付费墙、验证码、机构授权或许可证",
    ],
    PermissionAction.DELETE: [
        "删除可能造成不可逆数据损失",
        "当前阶段未实现删除执行器，只记录确认决定",
    ],
    PermissionAction.SYNC: [
        "同步可能把资料发送到外部位置",
        "当前阶段未实现同步执行器，只记录确认决定",
    ],
}


class PermissionService:
    def __init__(
        self,
        repository: PermissionRepository,
        audit: AuditService,
        ttl_minutes: int,
    ) -> None:
        self.repository = repository
        self.audit = audit
        self.ttl_minutes = ttl_minutes

    def request(self, payload: PermissionRequestCreate) -> PermissionRecord:
        normalized = self._normalize_target(payload.action, payload.target)
        now = datetime.now(UTC)
        record = PermissionRecord(
            id=str(uuid4()),
            action=payload.action,
            target_display=self._display_target(payload.action, normalized),
            reason=payload.reason,
            status=PermissionStatus.PENDING,
            risks=RISK_COPY[payload.action],
            created_at=now,
            expires_at=now + timedelta(minutes=self.ttl_minutes),
        )
        self.repository.create(record, normalized)
        self.audit.record(
            "permission_requested",
            "pending",
            {
                "permission_id": record.id,
                "action": record.action.value,
                "target": normalized,
            },
        )
        return record

    def decide(self, permission_id: str, approved: bool) -> PermissionRecord:
        stored = self.repository.get(permission_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="授权请求不存在")
        record, normalized = stored
        now = datetime.now(UTC)
        if record.status != PermissionStatus.PENDING:
            raise HTTPException(status_code=409, detail="授权请求已经处理")
        if record.expires_at < now:
            updated = self.repository.update_status(
                permission_id, PermissionStatus.EXPIRED, now
            )
            self.audit.record(
                "permission_decided",
                "expired",
                {"permission_id": permission_id, "target": normalized},
            )
            if updated is None:
                raise HTTPException(status_code=404, detail="授权请求不存在")
            return updated
        outcome = PermissionStatus.APPROVED if approved else PermissionStatus.DENIED
        updated = self.repository.update_status(permission_id, outcome, now)
        self.audit.record(
            "permission_decided",
            outcome.value,
            {
                "permission_id": permission_id,
                "action": record.action.value,
                "target": normalized,
            },
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="授权请求不存在")
        return updated

    def require_read_scope(self, permission_id: str, candidate: str) -> Path:
        stored = self.repository.get(permission_id)
        if stored is None:
            raise HTTPException(status_code=403, detail="缺少有效授权")
        record, normalized_scope = stored
        now = datetime.now(UTC)
        if (
            record.status != PermissionStatus.APPROVED
            or record.expires_at < now
            or record.action not in READ_ACTIONS
        ):
            raise HTTPException(status_code=403, detail="授权未确认、已过期或动作不匹配")
        scope = Path(normalized_scope).resolve()
        resolved_candidate = Path(candidate).expanduser().resolve()
        if resolved_candidate != scope and scope not in resolved_candidate.parents:
            self.audit.record(
                "scope_check",
                "denied",
                {
                    "permission_id": permission_id,
                    "target": str(resolved_candidate),
                },
            )
            raise HTTPException(status_code=403, detail="目标超出已授权范围")
        return resolved_candidate

    def require_download_target(
        self, permission_id: str, candidate_url: str
    ) -> str:
        stored = self.repository.get(permission_id)
        if stored is None:
            raise HTTPException(status_code=403, detail="缺少有效下载授权")
        record, normalized_target = stored
        now = datetime.now(UTC)
        normalized_candidate = self._normalize_target(
            PermissionAction.DOWNLOAD, candidate_url
        )
        if (
            record.status != PermissionStatus.APPROVED
            or record.expires_at < now
            or record.action != PermissionAction.DOWNLOAD
            or normalized_candidate != normalized_target
        ):
            self.audit.record(
                "download_scope_check",
                "denied",
                {"permission_id": permission_id},
            )
            raise HTTPException(
                status_code=403,
                detail="下载授权未确认、已过期或 URL 不匹配",
            )
        return normalized_candidate

    @staticmethod
    def _normalize_target(action: PermissionAction, raw_target: str) -> str:
        if action == PermissionAction.DOWNLOAD:
            parsed = urlparse(raw_target)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="下载目标必须是 HTTP(S) 地址",
                )
            return raw_target

        path = Path(raw_target).expanduser().resolve()
        PermissionService._validate_local_path(path)
        return str(path)

    @staticmethod
    def _validate_local_path(path: Path) -> None:
        if path == Path(path.anchor):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="不能授权整个磁盘根目录",
            )
        lowered = {part.lower() for part in path.parts}
        blocked = lowered.intersection(SENSITIVE_PARTS)
        if blocked:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="目标包含系统目录或常见凭据目录，不能授权",
            )
        if not path.exists():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="本地目标不存在",
            )

    @staticmethod
    def _display_target(action: PermissionAction, normalized: str) -> str:
        if action == PermissionAction.DOWNLOAD:
            parsed = urlparse(normalized)
            return parsed.netloc
        path = Path(normalized)
        return path.name or "已选择目录"
