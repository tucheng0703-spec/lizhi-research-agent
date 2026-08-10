from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from backend.schemas.task import (
    EvaluationRun,
    EvaluationRunCreate,
    ResearchTask,
    ResearchTaskCreate,
)

router = APIRouter(tags=["research-tasks"])


@router.post("/tasks", response_model=ResearchTask, status_code=201)
def execute_task(
    payload: ResearchTaskCreate, request: Request
) -> ResearchTask:
    return request.app.state.research_task_agent.execute(payload)


@router.get("/tasks", response_model=list[ResearchTask])
def list_tasks(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
) -> list[ResearchTask]:
    return request.app.state.task_repository.list_tasks(limit)


@router.get("/tasks/{task_id}", response_model=ResearchTask)
def get_task(task_id: str, request: Request) -> ResearchTask:
    task = request.app.state.task_repository.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="科研任务不存在")
    return task


@router.post("/evaluations", response_model=EvaluationRun, status_code=201)
def execute_evaluation(
    payload: EvaluationRunCreate, request: Request
) -> EvaluationRun:
    return request.app.state.evaluation_service.evaluate(
        payload.dataset, space_id=payload.space_id
    )


@router.get("/evaluations/{evaluation_id}", response_model=EvaluationRun)
def get_evaluation(evaluation_id: str, request: Request) -> EvaluationRun:
    evaluation = request.app.state.task_repository.get_evaluation(
        evaluation_id
    )
    if evaluation is None:
        raise HTTPException(status_code=404, detail="评测运行不存在")
    return evaluation
