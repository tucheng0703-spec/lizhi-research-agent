from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from backend.schemas.observability import ObservabilityOverview
from backend.schemas.agent import AgentRun
from backend.security.admin import require_admin

router = APIRouter(tags=["stage-6-observability"])


@router.get("/observability/overview", response_model=ObservabilityOverview)
def get_observability_overview(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    _: None = Depends(require_admin),
) -> ObservabilityOverview:
    """Aggregate local Agent, task, citation and evaluation quality data."""
    return request.app.state.observability_service.overview(days)


@router.get("/observability/runs/{run_id}", response_model=AgentRun)
def get_observability_run(
    run_id: str,
    request: Request,
    _: None = Depends(require_admin),
) -> AgentRun:
    run = request.app.state.agent_repository.get_run(run_id)
    if run is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="智能体运行不存在")
    return run
