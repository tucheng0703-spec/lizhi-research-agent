from __future__ import annotations

from hmac import compare_digest

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.schemas.evaluation_feedback import (
    EvaluationAccessRequest,
    EvaluationAccessResult,
    EvaluationConfig,
    EvaluationFeedbackCreate,
    EvaluationFeedbackRecord,
    EvaluationFeedbackSummary,
)
from backend.security.admin import require_admin
from backend.security.evaluation import (
    PARTICIPANT_PATTERN,
    evaluation_participant_id,
)

router = APIRouter(tags=["user-evaluation"])


@router.get("/evaluation/config", response_model=EvaluationConfig)
def evaluation_config(request: Request) -> EvaluationConfig:
    settings = request.app.state.settings
    personal_local = (
        settings.evaluation_mode
        and settings.evaluation_profile == "personal_local"
    )
    return EvaluationConfig(
        evaluation_mode=settings.evaluation_mode,
        evaluation_profile=settings.evaluation_profile,
        requires_access_code=bool(
            settings.evaluation_mode
            and not personal_local
            and settings.evaluation_access_code
        ),
        feedback_enabled=settings.evaluation_mode,
        local_library_enabled=(
            not settings.evaluation_mode or personal_local
        ),
        feedback_export_enabled=personal_local,
        restrictions=(
            (
                [
                    "文献与数据库只保存在当前电脑",
                    "允许授权并导入当前电脑上的文献目录",
                    "不允许线上下载、删除和科研任务批处理",
                ]
                if personal_local
                else [
                    "不允许读取或导入服务端本地目录",
                    "不允许下载、删除、重建或修改文献数据",
                    "不同浏览器只显示自己的评测会话",
                ]
            )
            if settings.evaluation_mode
            else []
        ),
    )


@router.post(
    "/evaluation/access",
    response_model=EvaluationAccessResult,
)
def verify_evaluation_access(
    payload: EvaluationAccessRequest,
    request: Request,
) -> EvaluationAccessResult:
    settings = request.app.state.settings
    if not settings.evaluation_mode:
        return EvaluationAccessResult(
            authorized=True,
            participant_id=payload.participant_id,
        )
    if settings.evaluation_profile == "personal_local":
        if not PARTICIPANT_PATTERN.fullmatch(payload.participant_id):
            raise HTTPException(status_code=422, detail="参与者标识格式无效。")
        return EvaluationAccessResult(
            authorized=True,
            participant_id=payload.participant_id,
        )
    if not PARTICIPANT_PATTERN.fullmatch(payload.participant_id):
        raise HTTPException(status_code=422, detail="参与者标识格式无效。")
    if (
        not settings.evaluation_access_code
        or not compare_digest(
            payload.access_code,
            settings.evaluation_access_code,
        )
    ):
        raise HTTPException(status_code=401, detail="评测访问码不正确。")
    return EvaluationAccessResult(
        authorized=True,
        participant_id=payload.participant_id,
    )


@router.post(
    "/evaluation/feedback",
    response_model=EvaluationFeedbackRecord,
    status_code=201,
)
def submit_evaluation_feedback(
    payload: EvaluationFeedbackCreate,
    request: Request,
) -> EvaluationFeedbackRecord:
    participant_id = evaluation_participant_id(request)
    if request.app.state.settings.evaluation_mode and not participant_id:
        raise HTTPException(status_code=400, detail="缺少评测参与者标识。")
    return request.app.state.feedback_repository.create(
        participant_id or "local-owner",
        payload,
    )


@router.get(
    "/evaluation/feedback/summary",
    response_model=EvaluationFeedbackSummary,
)
def evaluation_feedback_summary(
    request: Request,
    limit: int = Query(default=30, ge=1, le=100),
    _: None = Depends(require_admin),
) -> EvaluationFeedbackSummary:
    return request.app.state.feedback_repository.summary(limit)


@router.get("/evaluation/feedback/export")
def export_personal_evaluation_feedback(request: Request) -> dict[str, object]:
    settings = request.app.state.settings
    if (
        not settings.evaluation_mode
        or settings.evaluation_profile != "personal_local"
    ):
        raise HTTPException(
            status_code=403,
            detail="只有个人本地评测可以直接导出反馈。",
        )
    return {
        "product": settings.app_name,
        "profile": "personal_local",
        "exported_at": datetime.now(UTC).isoformat(),
        "privacy": (
            "此文件不包含文献正文、文献目录路径、API Key 或聊天正文。"
        ),
        "library": request.app.state.document_repository.stats().model_dump(
            mode="json"
        ),
        "feedback": request.app.state.feedback_repository.summary(
            100
        ).model_dump(mode="json"),
    }
