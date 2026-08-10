from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from backend.schemas.permission import (
    DirectoryInspectRequest,
    DirectoryInspectResponse,
    PermissionDecision,
    PermissionRecord,
    PermissionRequestCreate,
)
from backend.security.admin import require_admin

router = APIRouter(tags=["permissions"])


@router.post("/permissions/request", response_model=PermissionRecord, status_code=201)
def request_permission(
    payload: PermissionRequestCreate, request: Request
) -> PermissionRecord:
    return request.app.state.permission_service.request(payload)


@router.post("/permissions/{permission_id}/decision", response_model=PermissionRecord)
def decide_permission(
    permission_id: str,
    payload: PermissionDecision,
    request: Request,
) -> PermissionRecord:
    return request.app.state.permission_service.decide(
        permission_id, payload.approved
    )


@router.get("/permissions", response_model=list[PermissionRecord])
def list_permissions(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    _: None = Depends(require_admin),
) -> list[PermissionRecord]:
    return request.app.state.permission_repository.list_recent(limit)


@router.post("/files/inspect", response_model=DirectoryInspectResponse)
def inspect_directory(
    payload: DirectoryInspectRequest, request: Request
) -> DirectoryInspectResponse:
    return request.app.state.local_connector.inspect_directory(
        payload.permission_id, payload.path
    )


@router.get("/audit")
def recent_audit(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    _: None = Depends(require_admin),
) -> list[dict[str, object]]:
    return request.app.state.audit_service.recent(limit)
