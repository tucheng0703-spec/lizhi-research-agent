from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.api.health import router as health_router
from backend.api.agent import router as agent_router
from backend.api.discovery import router as discovery_router
from backend.api.library import router as library_router
from backend.api.permissions import router as permissions_router
from backend.api.tasks import router as tasks_router
from backend.api.observability import router as observability_router
from backend.api.classification import router as classification_router
from backend.api.evaluation_feedback import (
    router as evaluation_feedback_router,
)
from backend.config.settings import Settings
from backend.connectors.local_files import LocalFileConnector
from backend.repositories.permission_repository import PermissionRepository
from backend.repositories.document_repository import DocumentRepository
from backend.services.audit_service import AuditService
from backend.services.document_parser import DocumentParser
from backend.services.library_service import LibraryService
from backend.services.permission_service import PermissionService
from backend.agents.model_provider import ResponsesModelProvider
from backend.agents.research_agent import AgentDependencies, ResearchAgent
from backend.agents.tools import ResearchTools
from backend.repositories.agent_repository import AgentRepository
from backend.repositories.discovery_repository import DiscoveryRepository
from backend.services.discovery_service import ScholarlyDiscoveryService
from backend.services.literature_download_service import (
    LiteratureDownloadService,
)
from backend.services.browser_automation_service import (
    BrowserAutomationService,
)
from backend.agents.browser_adapter import EgoLiteBrowserAdapter
from backend.agents.task_agent import (
    ResearchTaskAgent,
    TaskAgentDependencies,
)
from backend.repositories.task_repository import TaskRepository
from backend.services.evaluation_service import EvaluationService
from backend.services.observability_service import ObservabilityService
from backend.repositories.classification_repository import (
    ClassificationRepository,
)
from backend.services.classification_service import ClassificationService
from backend.repositories.feedback_repository import FeedbackRepository
from backend.security.evaluation import EvaluationAccessMiddleware


FRONTEND_VERSION = "2.2.0"


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings.from_env()
    resolved_settings.ensure_directories()

    repository = PermissionRepository(resolved_settings.database_path)
    document_repository = DocumentRepository(resolved_settings.database_path)
    agent_repository = AgentRepository(
        resolved_settings.database_path,
        max_connections=resolved_settings.sqlite_max_connections,
        acquire_timeout_seconds=(
            resolved_settings.sqlite_acquire_timeout_seconds
        ),
        busy_timeout_ms=resolved_settings.sqlite_busy_timeout_ms,
    )
    agent_repository.recover_interrupted_runs()
    task_repository = TaskRepository(resolved_settings.database_path)
    feedback_repository = FeedbackRepository(resolved_settings.database_path)
    discovery_repository = DiscoveryRepository(
        resolved_settings.database_path
    )
    audit = AuditService(resolved_settings.log_dir / "audit.jsonl")
    permission_service = PermissionService(
        repository,
        audit,
        resolved_settings.permission_ttl_minutes,
    )
    connector = LocalFileConnector(permission_service, audit)
    document_parser = DocumentParser()
    library_service = LibraryService(
        document_repository,
        document_parser,
        permission_service,
        audit,
    )
    research_tools = ResearchTools(agent_repository)
    model_provider = ResponsesModelProvider(
        resolved_settings.openai_api_key,
        resolved_settings.openai_base_url,
        resolved_settings.openai_model,
        timeout_seconds=resolved_settings.model_timeout_seconds,
        max_retries=resolved_settings.model_max_retries,
    )
    research_agent = ResearchAgent(
        AgentDependencies(
            repository=agent_repository,
            tools=research_tools,
            model=model_provider,
            audit=audit,
            evaluation_mode=resolved_settings.evaluation_mode,
            model_query_expansion_enabled=(
                resolved_settings.model_query_expansion_enabled
            ),
        )
    )
    browser_adapter = EgoLiteBrowserAdapter()
    discovery_service = ScholarlyDiscoveryService(
        discovery_repository,
        audit,
        contact_email=resolved_settings.scholarly_contact_email,
        openalex_api_key=resolved_settings.openalex_api_key,
    )
    literature_download_service = LiteratureDownloadService(
        discovery_repository,
        permission_service,
        library_service,
        agent_repository,
        audit,
        resolved_settings.downloads_dir,
    )
    browser_automation_service = BrowserAutomationService(
        discovery_repository,
        library_service,
        agent_repository,
        document_parser,
        audit,
        resolved_settings.data_dir,
        resolved_settings.downloads_dir,
        browser_adapter,
    )
    research_task_agent = ResearchTaskAgent(
        TaskAgentDependencies(
            repository=task_repository,
            research_agent=research_agent,
            audit=audit,
        )
    )
    evaluation_service = EvaluationService(
        task_repository, research_agent, audit
    )
    observability_service = ObservabilityService(
        resolved_settings.database_path
    )
    classification_repository = ClassificationRepository(
        resolved_settings.database_path
    )
    classification_service = ClassificationService(
        classification_repository
    )

    app = FastAPI(
        title=resolved_settings.app_name,
        version="0.6.0",
        description=(
            "本地优先科研智能体：科研任务、可校验引用与效果观测"
        ),
    )
    app.state.settings = resolved_settings
    app.state.permission_repository = repository
    app.state.document_repository = document_repository
    app.state.audit_service = audit
    app.state.permission_service = permission_service
    app.state.local_connector = connector
    app.state.document_parser = document_parser
    app.state.library_service = library_service
    app.state.agent_repository = agent_repository
    app.state.research_tools = research_tools
    app.state.model_provider = model_provider
    app.state.research_agent = research_agent
    app.state.discovery_repository = discovery_repository
    app.state.discovery_service = discovery_service
    app.state.browser_adapter = browser_adapter
    app.state.literature_download_service = literature_download_service
    app.state.browser_automation_service = browser_automation_service
    app.state.task_repository = task_repository
    app.state.feedback_repository = feedback_repository
    app.state.research_task_agent = research_task_agent
    app.state.evaluation_service = evaluation_service
    app.state.observability_service = observability_service
    app.state.classification_repository = classification_repository
    app.state.classification_service = classification_service
    app.state.frontend_version = FRONTEND_VERSION

    @app.middleware("http")
    async def frontend_cache_control(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path in {"/", "/admin"} or path.endswith(".html"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path.startswith("/assets/"):
            response.headers["Cache-Control"] = (
                "no-cache, max-age=0, must-revalidate"
            )
        if path in {"/", "/admin"} or path.startswith("/assets/"):
            response.headers["X-Research-Agent-Frontend-Version"] = (
                FRONTEND_VERSION
            )
        return response

    app.include_router(health_router, prefix="/api")
    app.include_router(permissions_router, prefix="/api")
    app.include_router(library_router, prefix="/api")
    app.include_router(agent_router, prefix="/api")
    app.include_router(discovery_router, prefix="/api")
    app.include_router(tasks_router, prefix="/api")
    app.include_router(observability_router, prefix="/api")
    app.include_router(classification_router, prefix="/api")
    app.include_router(evaluation_feedback_router, prefix="/api")
    app.add_middleware(EvaluationAccessMiddleware)

    frontend_dir = resolved_settings.project_root / "frontend"
    assets_dir = frontend_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(frontend_dir / "index.html")

    @app.get("/admin", include_in_schema=False)
    def admin() -> FileResponse:
        return FileResponse(frontend_dir / "admin.html")

    return app


app = create_app()
