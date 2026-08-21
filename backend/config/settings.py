from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(slots=True)
class Settings:
    app_name: str
    app_env: str
    host: str
    port: int
    data_dir: Path
    log_dir: Path
    database_path: Path
    downloads_dir: Path
    permission_ttl_minutes: int
    project_root: Path
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = ""
    scholarly_contact_email: str = ""
    openalex_api_key: str = ""
    admin_access_key: str = ""
    evaluation_mode: bool = False
    evaluation_profile: str = "hosted_lan"
    evaluation_access_code: str = ""
    evaluation_max_runs_per_participant: int = 20
    model_query_expansion_enabled: bool = False
    sqlite_max_connections: int = 3
    sqlite_acquire_timeout_seconds: float = 5.0
    sqlite_busy_timeout_ms: int = 5000
    model_timeout_seconds: float = 60.0
    model_max_retries: int = 1

    @classmethod
    def from_env(cls, project_root: Path | None = None) -> "Settings":
        root = (project_root or Path.cwd()).resolve()
        _load_env_file(root / ".env")
        siliconflow_key = os.getenv("SILICONFLOW_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        data_dir = _resolve_from_root(root, os.getenv("APP_DATA_DIR", "./data"))
        log_dir = _resolve_from_root(root, os.getenv("APP_LOG_DIR", "./logs"))
        database_path = _resolve_from_root(
            root, os.getenv("APP_DATABASE_PATH", "./data/research_agent.db")
        )
        downloads_dir = _resolve_from_root(
            root, os.getenv("APP_DOWNLOADS_DIR", "./data/downloads")
        )
        return cls(
            app_name=os.getenv("APP_NAME", "砺知科研工作台"),
            app_env=os.getenv("APP_ENV", "development"),
            host=os.getenv("APP_HOST", "127.0.0.1"),
            port=int(os.getenv("APP_PORT", "8000")),
            data_dir=data_dir,
            log_dir=log_dir,
            database_path=database_path,
            downloads_dir=downloads_dir,
            permission_ttl_minutes=int(
                os.getenv("APP_PERMISSION_TTL_MINUTES", "15")
            ),
            project_root=root,
            openai_api_key=(
                openai_key or siliconflow_key
            ),
            openai_base_url=(
                os.getenv("OPENAI_BASE_URL", "").strip()
                or os.getenv("SILICONFLOW_BASE_URL", "").strip()
                or (
                    "https://api.siliconflow.cn/v1"
                    if siliconflow_key
                    else "https://api.openai.com/v1"
                )
            ),
            openai_model=(
                os.getenv("OPENAI_MODEL", "").strip()
                or os.getenv("SILICONFLOW_MODEL", "").strip()
                or (
                    "deepseek-ai/DeepSeek-V4-Flash"
                    if siliconflow_key
                    else ""
                )
            ),
            scholarly_contact_email=os.getenv(
                "SCHOLARLY_CONTACT_EMAIL", ""
            ).strip(),
            openalex_api_key=os.getenv("OPENALEX_API_KEY", "").strip(),
            admin_access_key=os.getenv(
                "RESEARCH_AGENT_ADMIN_KEY", ""
            ).strip(),
            evaluation_mode=_env_bool("APP_EVALUATION_MODE"),
            evaluation_profile=_evaluation_profile(),
            evaluation_access_code=os.getenv(
                "EVALUATION_ACCESS_CODE", ""
            ).strip(),
            evaluation_max_runs_per_participant=int(
                os.getenv("EVALUATION_MAX_RUNS_PER_PARTICIPANT", "20")
            ),
            model_query_expansion_enabled=_env_bool(
                "MODEL_QUERY_EXPANSION_ENABLED"
            ),
            sqlite_max_connections=max(
                1, int(os.getenv("APP_SQLITE_MAX_CONNECTIONS", "3"))
            ),
            sqlite_acquire_timeout_seconds=max(
                0.1,
                float(os.getenv("APP_SQLITE_ACQUIRE_TIMEOUT_SECONDS", "5")),
            ),
            sqlite_busy_timeout_ms=max(
                100, int(os.getenv("APP_SQLITE_BUSY_TIMEOUT_MS", "5000"))
            ),
            model_timeout_seconds=max(
                5.0, float(os.getenv("MODEL_TIMEOUT_SECONDS", "60"))
            ),
            model_max_retries=min(
                1, max(0, int(os.getenv("MODEL_MAX_RETRIES", "1")))
            ),
        )

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        for directory in ("raw", "parsed", "indexes"):
            (self.data_dir / directory).mkdir(parents=True, exist_ok=True)


def _resolve_from_root(root: Path, configured: str) -> Path:
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _env_bool(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _evaluation_profile() -> str:
    configured = os.getenv(
        "EVALUATION_PROFILE", "hosted_lan"
    ).strip().lower()
    return (
        configured
        if configured in {"hosted_lan", "personal_local"}
        else "hosted_lan"
    )
