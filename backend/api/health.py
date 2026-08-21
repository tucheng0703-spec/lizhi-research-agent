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
        "frontend_version": request.app.state.frontend_version,
        "storage": {
            "data_ready": settings.data_dir.exists(),
            "logs_ready": settings.log_dir.exists(),
            "database_ready": settings.database_path.exists(),
            "sqlite_max_connections": settings.sqlite_max_connections,
            "sqlite_busy_timeout_ms": settings.sqlite_busy_timeout_ms,
        },
        "model": {
            "configured": bool(
                settings.openai_api_key and settings.openai_model
            ),
            "called": False,
            "reason": "健康检查不调用模型；智能体可在 evidence_only 模式运行",
            "timeout_seconds": settings.model_timeout_seconds,
            "max_retries": settings.model_max_retries,
        },
    }
