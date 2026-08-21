from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from backend.schemas.agent import (
    AgentIndexStats,
    AgentRun,
    AgentRunCreate,
    AgentRunStatus,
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


@router.get("/agent/runs/{run_id}/progress")
def get_agent_run_progress(run_id: str, request: Request) -> dict[str, object]:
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
    pending_task = request.app.state.agent_repository.get_active_pending_task(
        run.session_id
    )
    return {
        "id": run.id,
        "session_id": run.session_id,
        "status": run.status,
        "mode": run.mode,
        "intent": run.intent,
        "intent_confidence": run.intent_confidence,
        "intent_transition": run.intent_transition,
        "slots": run.slots,
        "stop_reason": run.stop_reason,
        "plan": run.plan,
        "verified_citation_count": sum(
            1 for citation in run.citations if citation.verified
        ),
        "steps": run.steps,
        "created_at": run.created_at,
        "completed_at": run.completed_at,
        "pending_task": (
            pending_task.model_dump(mode="json") if pending_task else None
        ),
    }


@router.post(
    "/agent/runs/{run_id}/retry",
    response_model=AgentRun,
    status_code=202,
)
def retry_agent_run(run_id: str, request: Request) -> AgentRun:
    participant_id = _participant(request)
    repository = request.app.state.agent_repository
    if (
        participant_id
        and not repository.run_belongs_to_participant(run_id, participant_id)
    ):
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    prior = repository.get_run(run_id)
    if prior is None:
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    if prior.status != AgentRunStatus.RECOVERABLE_ERROR:
        raise HTTPException(status_code=409, detail="只有可恢复运行可以重试")
    memory_step = next(
        (
            step
            for step in reversed(prior.steps)
            if step.step_type == "memory_resolution"
        ),
        None,
    )
    question = (
        str(memory_step.output.get("resolved_question") or prior.question)
        if memory_step
        else prior.question
    )
    retried = request.app.state.research_agent.start(
        question,
        session_id=prior.session_id,
        space_id=repository.get_run_space_id(run_id),
        max_evidence=int(prior.plan.budget.get("max_evidence_pages", 8)),
        participant_id=participant_id,
    )
    repository.add_event(
        run_id,
        "retry_requested",
        "completed",
        {"retried_run_id": retried.id},
    )
    return retried


@router.get("/agent/runs/{run_id}/events")
def stream_agent_run_events(
    run_id: str,
    request: Request,
    after: int = Query(default=0, ge=0),
) -> StreamingResponse:
    participant_id = _participant(request)
    repository = request.app.state.agent_repository
    if (
        participant_id
        and not repository.run_belongs_to_participant(run_id, participant_id)
    ):
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    if repository.get_run(run_id) is None:
        raise HTTPException(status_code=404, detail="智能体运行不存在")
    header_id = request.headers.get("last-event-id", "").strip()
    cursor = max(after, int(header_id) if header_id.isdigit() else 0)
    terminal = {
        AgentRunStatus.COMPLETED,
        AgentRunStatus.NEEDS_CLARIFICATION,
        AgentRunStatus.INSUFFICIENT_EVIDENCE,
        AgentRunStatus.RECOVERABLE_ERROR,
        AgentRunStatus.FAILED,
    }

    async def events():
        nonlocal cursor
        idle_ticks = 0
        while True:
            if await request.is_disconnected():
                break
            batch = repository.list_events(run_id, after_id=cursor)
            for item in batch:
                cursor = item.id
                payload = json.dumps(
                    item.model_dump(mode="json"),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                yield (
                    f"id: {item.id}\n"
                    f"event: {item.event_type}\n"
                    f"data: {payload}\n\n"
                )
            if batch:
                idle_ticks = 0
            else:
                idle_ticks += 1
            run = repository.get_run(run_id)
            if run is None or (
                run.status in terminal and not batch and idle_ticks >= 2
            ):
                yield (
                    "event: stream_end\n"
                    f"data: {json.dumps({'run_id': run_id, 'status': run.status.value if run else 'missing'}, ensure_ascii=False)}\n\n"
                )
                break
            if idle_ticks >= 40:
                yield ": heartbeat\n\n"
                idle_ticks = 0
            await asyncio.sleep(0.25)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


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
