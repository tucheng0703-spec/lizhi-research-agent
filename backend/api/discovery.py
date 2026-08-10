from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from backend.schemas.discovery import (
    AuthenticatedDownloadImportCreate,
    BrowserAdapterStatus,
    BrowserHandoff,
    BrowserSessionStart,
    BrowserSessionView,
    DiscoveryCandidate,
    DiscoverySearchRequest,
    DiscoverySearchResponse,
    DownloadJob,
    OpenAccessDownloadCreate,
)

router = APIRouter(tags=["scholarly-discovery"])


@router.post(
    "/discovery/search", response_model=DiscoverySearchResponse
)
def search_scholarly_literature(
    payload: DiscoverySearchRequest, request: Request
) -> DiscoverySearchResponse:
    return request.app.state.discovery_service.search(payload)


@router.get(
    "/discovery/candidates", response_model=list[DiscoveryCandidate]
)
def list_discovery_candidates(
    request: Request,
    search_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[DiscoveryCandidate]:
    return request.app.state.discovery_repository.list_candidates(
        search_id=search_id, limit=limit
    )


@router.get(
    "/discovery/browser-adapter", response_model=BrowserAdapterStatus
)
def browser_adapter_status(request: Request) -> BrowserAdapterStatus:
    return request.app.state.browser_adapter.status()


@router.post(
    "/discovery/candidates/{candidate_id}/browser-handoff",
    response_model=BrowserHandoff,
)
def create_browser_handoff(
    candidate_id: str, request: Request
) -> BrowserHandoff:
    candidate = request.app.state.discovery_repository.get_candidate(
        candidate_id
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="候选文献不存在")
    return request.app.state.browser_adapter.handoff(candidate)


@router.post(
    "/discovery/browser-sessions",
    response_model=BrowserSessionView,
    status_code=201,
)
def start_authenticated_browser_session(
    payload: BrowserSessionStart,
    request: Request,
) -> BrowserSessionView:
    try:
        return request.app.state.browser_automation_service.start(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/discovery/browser-sessions",
    response_model=list[BrowserSessionView],
)
def list_authenticated_browser_sessions(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[BrowserSessionView]:
    return request.app.state.browser_automation_service.list_sessions(limit)


@router.get(
    "/discovery/browser-sessions/{session_id}",
    response_model=BrowserSessionView,
)
def get_authenticated_browser_session(
    session_id: str,
    request: Request,
) -> BrowserSessionView:
    try:
        return request.app.state.browser_automation_service.get(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/discovery/browser-sessions/{session_id}/close",
    response_model=BrowserSessionView,
)
def close_authenticated_browser_session(
    session_id: str,
    request: Request,
) -> BrowserSessionView:
    try:
        return request.app.state.browser_automation_service.close(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/discovery/authenticated-imports",
    response_model=DownloadJob,
    status_code=201,
)
def import_authenticated_download(
    payload: AuthenticatedDownloadImportCreate,
    request: Request,
) -> DownloadJob:
    try:
        return request.app.state.browser_automation_service.import_latest(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/discovery/downloads",
    response_model=DownloadJob,
    status_code=201,
)
def download_open_access_literature(
    payload: OpenAccessDownloadCreate, request: Request
) -> DownloadJob:
    try:
        return request.app.state.literature_download_service.download_open_access(
            payload
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/discovery/downloads/{job_id}", response_model=DownloadJob
)
def get_download_job(job_id: str, request: Request) -> DownloadJob:
    job = request.app.state.discovery_repository.get_download_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="下载任务不存在")
    return job
