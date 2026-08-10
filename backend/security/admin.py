from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, Request, status


def require_admin(
    request: Request,
    x_admin_key: str = Header(default="", alias="X-Admin-Key"),
) -> None:
    """Require the locally configured manager key for observability data."""
    expected = request.app.state.settings.admin_access_key
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "管理员后台尚未配置。请在 .env 中设置 "
                "RESEARCH_AGENT_ADMIN_KEY 后重启服务。"
            ),
        )
    if not x_admin_key or not secrets.compare_digest(x_admin_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="管理员口令不正确。",
        )
