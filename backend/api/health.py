from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter(tags=["system"])


@router.get("/health")
def health(request: Request) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
        "storage": {
            "data_ready": settings.data_dir.exists(),
            "logs_ready": settings.log_dir.exists(),
            "database_ready": settings.database_path.exists(),
        },
        "model": {
            "configured": bool(
                settings.openai_api_key and settings.openai_model
            ),
            "called": False,
            "reason": "健康检查不调用模型；智能体可在 evidence_only 模式运行",
        },
    }
