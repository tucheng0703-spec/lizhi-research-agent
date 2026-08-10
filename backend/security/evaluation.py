from __future__ import annotations

import re
from hmac import compare_digest

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

PARTICIPANT_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,80}$")

PUBLIC_PATHS = {
    "/",
    "/admin",
    "/api/health",
    "/api/evaluation/config",
    "/api/evaluation/access",
}


def evaluation_participant_id(request: Request) -> str | None:
    if not request.app.state.settings.evaluation_mode:
        return None
    participant_id = request.headers.get(
        "X-Evaluation-Participant", ""
    ).strip()
    return participant_id if PARTICIPANT_PATTERN.fullmatch(participant_id) else None


class EvaluationAccessMiddleware(BaseHTTPMiddleware):
    """Protect small-group evaluation sessions on a trusted private LAN."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        settings = request.app.state.settings
        if not settings.evaluation_mode:
            return await call_next(request)

        path = request.url.path
        if path in PUBLIC_PATHS or path.startswith("/assets/"):
            return await call_next(request)

        if self._valid_admin(request):
            return await call_next(request)

        if settings.evaluation_profile == "personal_local":
            if not self._is_loopback(request):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": "个人本地评测只允许从当前电脑访问。"
                    },
                )
            if self._is_personal_local_allowed(request.method, path):
                return await call_next(request)
            if self._is_sensitive_mutation(request.method, path):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": (
                            "个人本地评测允许配置自己的文献，"
                            "但线上发现、下载、删除和批处理仍保持关闭。"
                        )
                    },
                )
            return await call_next(request)

        if not settings.evaluation_access_code:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "评测模式缺少访问码，请由项目管理员重新启动评测服务。"
                },
            )

        access_code = request.headers.get("X-Evaluation-Key", "")
        if not access_code or not compare_digest(
            access_code,
            settings.evaluation_access_code,
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "评测访问码无效或已失效。"},
            )

        if evaluation_participant_id(request) is None:
            return JSONResponse(
                status_code=400,
                content={"detail": "缺少有效的评测参与者标识。"},
            )

        if self._is_sensitive_mutation(request.method, path):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "小范围评测模式只允许科研对话、查阅文献和提交反馈；"
                        "本地目录、下载、重建及删除操作已关闭。"
                    )
                },
            )
        return await call_next(request)

    @staticmethod
    def _is_loopback(request: Request) -> bool:
        client_host = request.client.host if request.client else ""
        return client_host in {"127.0.0.1", "::1", "testclient"}

    @staticmethod
    def _is_personal_local_allowed(method: str, path: str) -> bool:
        if method.upper() in {"GET", "HEAD", "OPTIONS"}:
            return True
        exact_paths = {
            "/api/permissions/request",
            "/api/files/inspect",
            "/api/library/preview",
            "/api/library/import",
            "/api/agent/index/rebuild",
            "/api/spaces",
            "/api/evaluation/feedback",
        }
        if path in exact_paths:
            return True
        if path.startswith("/api/permissions/") and path.endswith("/decision"):
            return True
        return False

    @staticmethod
    def _valid_admin(request: Request) -> bool:
        expected = request.app.state.settings.admin_access_key
        supplied = request.headers.get("X-Admin-Key", "")
        return bool(expected and supplied and compare_digest(supplied, expected))

    @staticmethod
    def _is_sensitive_mutation(method: str, path: str) -> bool:
        if path == "/api/tasks" or path.startswith("/api/tasks/"):
            return True
        if method.upper() in {"GET", "HEAD", "OPTIONS"}:
            return False
        exact_paths = {
            "/api/permissions/request",
            "/api/files/inspect",
            "/api/library/preview",
            "/api/library/import",
            "/api/agent/index/rebuild",
            "/api/agent/sessions/archive",
            "/api/evaluations",
        }
        if path in exact_paths:
            return True
        sensitive_prefixes = (
            "/api/permissions/",
            "/api/discovery/",
            "/api/admin/",
        )
        if path.startswith(sensitive_prefixes):
            return True
        if path == "/api/spaces" and method.upper() == "POST":
            return True
        if path.startswith("/api/documents/") and method.upper() in {
            "PUT",
            "PATCH",
            "DELETE",
        }:
            return True
        return False
