from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config.settings import Settings
from backend.main import create_app


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    frontend = tmp_path / "frontend"
    assets = frontend / "assets"
    assets.mkdir(parents=True)
    (frontend / "index.html").write_text("<h1>test</h1>", encoding="utf-8")
    (frontend / "admin.html").write_text("<h1>admin</h1>", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def client(project: Path) -> TestClient:
    settings = Settings(
        app_name="Test Research Agent",
        app_env="test",
        host="127.0.0.1",
        port=8000,
        data_dir=project / "data",
        log_dir=project / "logs",
        database_path=project / "data" / "test.db",
        downloads_dir=project / "data" / "downloads",
        permission_ttl_minutes=15,
        project_root=project,
        admin_access_key="test-admin-key",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client
