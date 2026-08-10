from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from backend.schemas.agent import (
    AgentIndexStats,
    AgentRun,
    AgentRunCreate,
    AgentSessionDetail,
    AgentSessionArchiveRequest,
    AgentSessionArchiveResult,
    AgentSessionSummary,
)
from backend.security.evaluation import evaluation_participant_id

router = APIRouter(tags=["research-agent"])


def _participant(request: Request) -> str | None:
    return evaluation_participant_id(request)


def _validate_session_owner(
    request: Request,
    session_id: str | None,
    participant_id: str | None,
) -> None:
    if (
        session_id
        and participant_id
        and not request.app.state.agent_repository.session_belongs_to_participant(
            session_id,
            participant_id,
        )
    ):
        raise HTTPException(status_code=404, detail="会话不存在")


def _enforce_run_budget(
    request: Request,
    participant_id: str | None,
) -> None:
    if not participant_id:
        return
    maximum = request.app.state.settings.evaluation_max_runs_per_participant
    used = request.app.state.agent_repository.count_participant_runs(
        participant_id
    )
    if used >= maximum:
        raise HTTPException(
            status_code=429,
            detail=(
                f"本轮评测最多提交 {maximum} 个问题。"
                "请整理现有结果并提交评价。"
            ),
        )


@router.post("/agent/runs", response_model=AgentRun, status_code=201)
def create_agent_run(
    payload: AgentRunCreate, request: Request
) -> AgentRun:
    participant_id = _participant(request)
    _validate_session_owner(request, payload.session_id, participant_id)
    _enforce_run_budget(request, participant_id)
    return request.app.state.research_agent.run(
        payload.question,
        session_id=payload.session_id,
        space_id=payload.space_id,
        max_evidence=payload.max_evidence,
        participant_id=participant_id,
    )


@router.post(
    "/agent/runs/async",
    response_model=AgentRun,
    status_code=202,
)
def start_agent_run(
    payload: AgentRunCreate,
    request: Request,
) -> AgentRun:
    participant_id = _participant(request)
    _validate_session_owner(request, payload.session_id, participant_id)
    _enforce_run_budget(request, participant_id)
    return request.app.state.research_agent.start(
        payload.question,
        session_id=payload.session_id,
        space_id=payload.space_id,
        max_evidence=payload.max_evidence,
        participant_id=participant_id,
    )


@router.get("/agent/runs", response_model=list[AgentRun])
def list_agent_runs(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    session_id: str | None = Query(default=None, max_length=100),
) -> list[AgentRun]:
    return request.app.state.agent_repository.list_runs(
        limit,
        session_id=session_id,
        evaluation_participant_id=_participant(request),
    )


@router.get("/agent/runs/{run_id}", response_model=AgentRun)
def get_agent_run(run_id: str, request: Request) -> AgentRun:
    participant_id = _participant(request)
    if (
        participant_id
        and not request.app.state.agent_repository.run_belongs_to_participant(
            run_id,
            participant_id,
        )
    ):
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    run = request.app.state.agent_repository.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    return run


@router.get(
    "/agent/sessions",
    response_model=list[AgentSessionSummary],
)
def list_agent_sessions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    space_id: str | None = Query(default=None),
) -> list[AgentSessionSummary]:
    return request.app.state.agent_repository.list_sessions(
        limit,
        space_id=space_id,
        evaluation_participant_id=_participant(request),
    )


@router.get(
    "/agent/sessions/{session_id}",
    response_model=AgentSessionDetail,
)
def get_agent_session(
    session_id: str,
    request: Request,
) -> AgentSessionDetail:
    session = request.app.state.agent_repository.get_session_detail(
        session_id,
        evaluation_participant_id=_participant(request),
    )
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session


@router.post(
    "/agent/sessions/archive",
    response_model=AgentSessionArchiveResult,
)
def archive_agent_sessions(
    payload: AgentSessionArchiveRequest,
    request: Request,
) -> AgentSessionArchiveResult:
    return request.app.state.agent_repository.archive_sessions(
        payload.session_ids,
        evaluation_participant_id=_participant(request),
    )


@router.post("/agent/index/rebuild", response_model=AgentIndexStats)
def rebuild_agent_index(request: Request) -> AgentIndexStats:
    return request.app.state.agent_repository.rebuild_index()


@router.get("/agent/index", response_model=AgentIndexStats)
def get_agent_index(request: Request) -> AgentIndexStats:
    return request.app.state.agent_repository.ensure_index()
