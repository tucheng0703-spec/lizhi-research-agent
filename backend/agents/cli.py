from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from backend.agents.browser_adapter import EgoLiteBrowserAdapter
from backend.agents.library_manager import PersonalLibraryManager
from backend.agents.model_provider import ResponsesModelProvider
from backend.agents.research_agent import AgentDependencies, ResearchAgent
from backend.agents.tools import ResearchTools
from backend.config.settings import Settings
from backend.repositories.agent_repository import AgentRepository
from backend.repositories.document_repository import DocumentRepository
from backend.repositories.discovery_repository import DiscoveryRepository
from backend.repositories.permission_repository import PermissionRepository
from backend.repositories.task_repository import TaskRepository
from backend.services.audit_service import AuditService
from backend.services.document_parser import DocumentParser
from backend.services.discovery_service import ScholarlyDiscoveryService
from backend.services.library_service import LibraryService
from backend.services.literature_download_service import (
    LiteratureDownloadService,
)
from backend.services.permission_service import PermissionService
from backend.services.evaluation_service import EvaluationService
from backend.schemas.discovery import (
    DiscoverySearchRequest,
    DiscoverySource,
    OpenAccessDownloadCreate,
)
from backend.schemas.permission import (
    PermissionAction,
    PermissionRequestCreate,
)
from backend.schemas.task import ResearchTaskCreate, ResearchTaskType
from backend.agents.task_agent import (
    ResearchTaskAgent,
    TaskAgentDependencies,
)


def build_agent(project_root: Path | None = None) -> ResearchAgent:
    settings = Settings.from_env(project_root)
    settings.ensure_directories()
    repository = AgentRepository(settings.database_path)
    return ResearchAgent(
        AgentDependencies(
            repository=repository,
            tools=ResearchTools(repository),
            model=ResponsesModelProvider(
                settings.openai_api_key,
                settings.openai_base_url,
                settings.openai_model,
            ),
            audit=AuditService(settings.log_dir / "audit.jsonl"),
        )
    )


def build_library_manager(
    project_root: Path | None = None,
) -> PersonalLibraryManager:
    settings = Settings.from_env(project_root)
    settings.ensure_directories()
    audit = AuditService(settings.log_dir / "audit.jsonl")
    permissions = PermissionService(
        PermissionRepository(settings.database_path),
        audit,
        settings.permission_ttl_minutes,
    )
    documents = DocumentRepository(settings.database_path)
    return PersonalLibraryManager(
        documents=documents,
        permissions=permissions,
        library=LibraryService(
            documents,
            DocumentParser(),
            permissions,
            audit,
        ),
        agent_repository=AgentRepository(settings.database_path),
    )


@dataclass(slots=True)
class DiscoveryRuntime:
    service: ScholarlyDiscoveryService
    repository: DiscoveryRepository
    permissions: PermissionService
    downloader: LiteratureDownloadService
    browser: EgoLiteBrowserAdapter


@dataclass(slots=True)
class TaskRuntime:
    agent: ResearchTaskAgent
    evaluation: EvaluationService
    repository: TaskRepository


def build_discovery_runtime(
    project_root: Path | None = None,
) -> DiscoveryRuntime:
    settings = Settings.from_env(project_root)
    settings.ensure_directories()
    audit = AuditService(settings.log_dir / "audit.jsonl")
    permissions = PermissionService(
        PermissionRepository(settings.database_path),
        audit,
        settings.permission_ttl_minutes,
    )
    documents = DocumentRepository(settings.database_path)
    agent_repository = AgentRepository(settings.database_path)
    library = LibraryService(
        documents, DocumentParser(), permissions, audit
    )
    repository = DiscoveryRepository(settings.database_path)
    return DiscoveryRuntime(
        service=ScholarlyDiscoveryService(
            repository,
            audit,
            contact_email=settings.scholarly_contact_email,
            openalex_api_key=settings.openalex_api_key,
        ),
        repository=repository,
        permissions=permissions,
        downloader=LiteratureDownloadService(
            repository,
            permissions,
            library,
            agent_repository,
            audit,
            settings.downloads_dir,
        ),
        browser=EgoLiteBrowserAdapter(),
    )


def build_task_runtime(
    project_root: Path | None = None,
) -> TaskRuntime:
    settings = Settings.from_env(project_root)
    settings.ensure_directories()
    audit = AuditService(settings.log_dir / "audit.jsonl")
    research_agent = build_agent(project_root)
    repository = TaskRepository(settings.database_path)
    return TaskRuntime(
        agent=ResearchTaskAgent(
            TaskAgentDependencies(
                repository=repository,
                research_agent=research_agent,
                audit=audit,
            )
        ),
        evaluation=EvaluationService(repository, research_agent, audit),
        repository=repository,
    )


def print_run(run) -> None:
    print(f"\n会话：{run.session_id}")
    print(f"运行：{run.id}")
    print(
        f"状态：{run.status.value} · 意图：{run.intent.value} "
        f"· 切换：{run.intent_transition.value} · 模式：{run.mode.value}"
    )
    if run.slots:
        print(f"词槽：{run.slots}")
    augmentation = next(
        (step for step in run.steps if step.step_type == "query_augmentation"),
        None,
    )
    if augmentation:
        print(f"增强 query：{augmentation.output['augmented_query']}")
    print(f"\n{run.answer}\n")
    if run.citations:
        print("引用证据")
        for citation in run.citations:
            doi = f" · DOI {citation.doi}" if citation.doi else ""
            print(
                f"〔{citation.marker}〕 {citation.title} · "
                f"p. {citation.page_number}{doi}"
            )
    print(f"\n停止原因：{run.stop_reason}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="砺知科研智能体：多轮理解 query，并基于本地文献回答与校验引用"
    )
    parser.add_argument("question", nargs="?", help="真实科研问题")
    parser.add_argument("--session", help="继续已有会话 ID")
    parser.add_argument(
        "--space-id", help="只在指定研究空间的文献中检索"
    )
    parser.add_argument(
        "--import-library",
        metavar="目录",
        help="导入任意用户明确授权的本地文献目录",
    )
    parser.add_argument(
        "--space-name", default="我的研究", help="导入文献所属研究空间"
    )
    parser.add_argument("--discipline", default="", help="学科或研究方向")
    parser.add_argument(
        "--research-question", default="", help="研究空间的长期问题"
    )
    parser.add_argument(
        "--no-recursive",
        action="store_true",
        help="只导入所选目录第一层",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="确认当前命令中明确给出的导入目录和解析操作",
    )
    parser.add_argument(
        "--list-spaces", action="store_true", help="列出可用研究空间"
    )
    parser.add_argument(
        "--discover",
        metavar="检索式",
        help="从合规公开元数据源发现线上候选文献",
    )
    parser.add_argument(
        "--discovery-source",
        action="append",
        choices=["crossref", "openalex"],
        help="发现来源，可重复指定；默认 Crossref + OpenAlex",
    )
    parser.add_argument(
        "--require-open-access",
        action="store_true",
        help="只显示有明确开放获取 PDF 的候选",
    )
    parser.add_argument(
        "--download-candidate",
        metavar="候选ID",
        help="确认并下载一个已验证为开放获取的候选",
    )
    parser.add_argument(
        "--browser-handoff",
        metavar="候选ID",
        help="为需要登录的候选生成 Egolite/人工浏览器接管说明",
    )
    parser.add_argument(
        "--max-evidence", type=int, default=8, choices=range(2, 21)
    )
    parser.add_argument(
        "--task",
        metavar="科研目标",
        help="执行一个有界科研任务，并保存步骤、子运行和成果包",
    )
    parser.add_argument(
        "--task-type",
        choices=[item.value for item in ResearchTaskType],
        default=ResearchTaskType.EVIDENCE_BRIEF.value,
        help="科研任务工作流类型",
    )
    parser.add_argument(
        "--list-tasks", action="store_true", help="列出最近的科研任务"
    )
    parser.add_argument(
        "--evaluate",
        metavar="数据集JSON",
        help="用版本化黄金问题集评测指定研究空间",
    )
    parser.add_argument(
        "--reindex", action="store_true", help="强制重建分页检索索引"
    )
    args = parser.parse_args()
    agent = build_agent()
    selected_space_id = args.space_id

    if args.list_tasks:
        runtime = build_task_runtime()
        for task in runtime.repository.list_tasks():
            print(
                f"{task.id} · {task.status.value} · "
                f"{task.task_type.value} · {task.goal}"
            )
        if not args.task and not args.question:
            return 0

    if args.evaluate:
        if not selected_space_id:
            print("评测必须提供 --space-id，避免跨研究空间污染结果。")
            return 2
        runtime = build_task_runtime()
        dataset_path = Path(args.evaluate).expanduser().resolve()
        dataset = runtime.evaluation.load_dataset(dataset_path)
        evaluation = runtime.evaluation.evaluate(
            dataset, space_id=selected_space_id
        )
        metrics = evaluation.metrics
        print(
            f"评测：{evaluation.id} · {evaluation.dataset_name} "
            f"v{evaluation.dataset_version}"
        )
        print(
            f"通过：{metrics.passed_cases}/{metrics.case_count} · "
            f"总分：{metrics.overall_score:.2%}"
        )
        print(
            f"意图：{metrics.intent_accuracy:.2%} · "
            f"状态：{metrics.status_accuracy:.2%} · "
            f"证据词召回：{metrics.evidence_term_recall:.2%} · "
            f"引用有效：{metrics.citation_validity_rate:.2%}"
        )
        for case in evaluation.cases:
            result = "PASS" if case.passed else "FAIL"
            detail = ",".join(case.failures) or "-"
            print(f"{result} · {case.case_id} · {detail}")
        if not args.task and not args.question:
            return 0 if metrics.pass_rate == 1.0 else 1

    if args.task:
        if not selected_space_id:
            print("科研任务必须提供 --space-id，确保只使用指定文献空间。")
            return 2
        runtime = build_task_runtime()
        task = runtime.agent.execute(
            ResearchTaskCreate(
                goal=args.task,
                task_type=ResearchTaskType(args.task_type),
                space_id=selected_space_id,
                max_evidence=args.max_evidence,
            )
        )
        print(
            f"科研任务：{task.id} · 状态：{task.status.value} · "
            f"类型：{task.task_type.value}"
        )
        for step in task.steps:
            print(
                f"{step.sequence}. {step.name} · {step.status.value} · "
                f"run={step.agent_run_id or '-'}"
            )
        print("\n" + task.artifact_markdown)
        if not args.question:
            return 0 if task.status.value in {"completed", "partial"} else 1

    if args.list_spaces:
        manager = build_library_manager()
        for space in manager.documents.list_spaces():
            print(
                f"{space.id} · {space.name}"
                + (f" · {space.discipline}" if space.discipline else "")
            )
        if not args.question and not args.import_library:
            return 0

    if args.discover:
        runtime = build_discovery_runtime()
        sources = [
            DiscoverySource(value)
            for value in (
                args.discovery_source or ["crossref", "openalex"]
            )
        ]
        result = runtime.service.search(
            DiscoverySearchRequest(
                query=args.discover,
                sources=sources,
                limit=10,
                require_open_access=args.require_open_access,
            )
        )
        print(f"发现任务：{result.search_id}")
        for warning in result.warnings:
            print(f"提醒：{warning}")
        for index, candidate in enumerate(result.candidates, start=1):
            doi = f" · DOI {candidate.doi}" if candidate.doi else ""
            print(
                f"{index}. [{candidate.access_route.value}] "
                f"{candidate.title}{doi}"
            )
            print(f"   候选ID：{candidate.id}")
            print(f"   来源：{candidate.source.value}")
        if not args.question:
            return 0

    if args.browser_handoff:
        runtime = build_discovery_runtime()
        candidate = runtime.repository.get_candidate(
            args.browser_handoff
        )
        if candidate is None:
            print("候选文献不存在")
            return 2
        handoff = runtime.browser.handoff(candidate)
        print(f"落地页：{handoff.landing_url}")
        print(
            f"浏览器适配器：{handoff.adapter.name} · "
            f"available={handoff.adapter.available}"
        )
        print(f"说明：{handoff.adapter.reason}")
        for instruction in handoff.instructions:
            print(f"- {instruction}")
        return 0 if handoff.adapter.available else 2

    if args.download_candidate:
        if not selected_space_id:
            print("下载后需要导入研究空间，请提供 --space-id")
            return 2
        runtime = build_discovery_runtime()
        candidate = runtime.repository.get_candidate(
            args.download_candidate
        )
        if candidate is None:
            print("候选文献不存在")
            return 2
        if not candidate.pdf_url or not candidate.is_open_access:
            handoff = runtime.browser.handoff(candidate)
            print("该候选不能由开放获取下载器处理。")
            print(f"落地页：{handoff.landing_url}")
            print(f"浏览器说明：{handoff.adapter.reason}")
            return 2
        permission = runtime.permissions.request(
            PermissionRequestCreate(
                action=PermissionAction.DOWNLOAD,
                target=candidate.pdf_url,
                reason="下载用户选择且元数据标记为开放获取的科研文献",
            )
        )
        print(f"准备下载：{candidate.title}")
        print(f"许可证：{candidate.license or '元数据未提供'}")
        print(f"权利依据：{candidate.rights_basis}")
        approved = args.yes or (
            input("输入 DOWNLOAD 确认该 URL：").strip() == "DOWNLOAD"
        )
        runtime.permissions.decide(permission.id, approved)
        if not approved:
            print("已取消下载。")
            return 2
        rights_attested = args.yes or (
            input(
                "输入 RIGHTS 确认仅作合法科研使用且不绕过访问控制："
            ).strip()
            == "RIGHTS"
        )
        job = runtime.downloader.download_open_access(
            OpenAccessDownloadCreate(
                candidate_id=candidate.id,
                permission_id=permission.id,
                space_id=selected_space_id,
                rights_attested=rights_attested,
            )
        )
        print(
            f"下载任务：{job.id} · 状态：{job.status.value}"
        )
        if job.local_path:
            print(f"本地文件：{job.local_path}")
        if job.error:
            print(f"错误：{job.error}")
        return 0 if job.status.value == "imported" else 1

    if args.import_library:
        manager = build_library_manager()
        folder = Path(args.import_library).expanduser().resolve()
        permission = manager.request_import(folder)
        print(f"准备授权目录：{folder}")
        for risk in permission.risks:
            print(f"- {risk}")
        approved = args.yes or (
            input("输入 IMPORT 确认只读取该目录：").strip() == "IMPORT"
        )
        manager.permissions.decide(permission.id, approved)
        if not approved:
            print("已取消，未读取文献目录。")
            return 2
        preview = manager.preview_approved(
            permission.id, folder, not args.no_recursive
        )
        print(
            f"预检：{preview.total_files} 个文件，其中 "
            f"{preview.supported_files} 个可解析；"
            f"正文尚未读取。"
        )
        if preview.supported_files == 0:
            print("没有可解析的 PDF、Markdown、TXT 或 HTML 文献。")
            return 2
        parse_approved = args.yes or (
            input(
                "输入 BUILD 确认解析并建立本地证据索引："
            ).strip()
            == "BUILD"
        )
        if not parse_approved:
            print("已取消解析，未建立索引。")
            return 2
        result = manager.import_approved(
            permission.id,
            folder,
            space_name=args.space_name,
            discipline=args.discipline,
            research_question=args.research_question,
            recursive=not args.no_recursive,
        )
        selected_space_id = result.space.id
        print(
            f"导入完成：空间“{result.space.name}” ({result.space.id})，"
            f"新增 {result.batch.imported}，重复 {result.batch.duplicates}，"
            f"失败 {result.batch.failed}，暂不支持 {result.batch.unsupported}。"
        )
        print(
            f"证据索引：{result.indexed_pages} 页，"
            f"{result.indexed_chunks} 个证据块。"
        )
        if not args.question:
            print(
                "现在可以运行 agent.cmd --space-id "
                f"\"{result.space.id}\" \"你的科研问题\""
            )
            return 0

    if args.reindex:
        stats = agent.repository.rebuild_index()
        print(
            f"索引完成：{stats.pages} 页，{stats.chunks} 个证据块，"
            f"{stats.text_characters} 个字符"
        )
        if not args.question:
            return 0

    if args.question:
        run = agent.run(
            args.question,
            session_id=args.session,
            space_id=selected_space_id,
            max_evidence=args.max_evidence,
        )
        print_run(run)
        return 0 if run.status.value in {
            "completed",
            "needs_clarification",
            "insufficient_evidence",
        } else 1

    print("进入多轮科研智能体会话。输入 /exit 退出。")
    session_id = args.session
    while True:
        question = input("\n你：").strip()
        if question.lower() in {"/exit", "/quit", "exit", "quit"}:
            return 0
        if not question:
            continue
        run = agent.run(
            question,
            session_id=session_id,
            space_id=selected_space_id,
            max_evidence=args.max_evidence,
        )
        session_id = run.session_id
        print_run(run)


if __name__ == "__main__":
    raise SystemExit(main())
