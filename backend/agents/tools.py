from __future__ import annotations

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from time import monotonic
from typing import Callable

from backend.repositories.agent_repository import (
    AgentRepository,
    RepositoryBusyError,
)
from backend.schemas.agent import (
    AgentCitation,
    DocumentCandidate,
    EvidenceItem,
)

_UNSET = object()


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    version: str
    read_only: bool
    allowed_agents: frozenset[str]
    timeout_seconds: float
    result_limit: int


@dataclass(frozen=True, slots=True)
class ToolInvocationResult:
    tool_name: str
    tool_version: str
    duration_ms: int
    output: object


class ToolInvocationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        attempts: int = 1,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.attempts = attempts
        self.timed_out = timed_out


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec]) -> None:
        self._specs = {spec.name: spec for spec in specs}

    def require(self, name: str, caller: str) -> ToolSpec:
        spec = self._specs.get(name)
        if spec is None:
            raise ToolInvocationError(f"未注册工具：{name}")
        if caller not in spec.allowed_agents:
            raise ToolInvocationError(f"{caller} 无权调用工具 {name}")
        return spec

    def describe(self) -> list[ToolSpec]:
        return list(self._specs.values())


class ResearchTools:
    def __init__(self, repository: AgentRepository) -> None:
        self.repository = repository
        self._executor = ThreadPoolExecutor(
            max_workers=3,
            thread_name_prefix="sqlite-tool",
        )
        readers = frozenset({"literature_researcher", "research_coordinator"})
        validators = frozenset({"research_analyst", "research_coordinator"})
        self.registry = ToolRegistry(
            [
                ToolSpec("search_local_literature", "1.0.0", True, readers, 30, 100),
                ToolSpec("locate_relevant_documents", "1.0.0", True, readers, 30, 100),
                ToolSpec("deep_read_documents", "1.0.0", True, readers, 45, 30),
                ToolSpec("read_document_metadata", "1.0.0", True, readers, 10, 1),
                ToolSpec("validate_citations", "1.0.0", True, validators, 30, 100),
            ]
        )

    def invoke(
        self,
        name: str,
        *,
        caller: str,
        operation: Callable[[], object],
    ) -> ToolInvocationResult:
        spec = self.registry.require(name, caller)
        started = monotonic()
        output: object = _UNSET
        attempts = 0
        for attempt in range(2):
            attempts = attempt + 1
            future = self._executor.submit(operation)
            try:
                output = future.result(timeout=spec.timeout_seconds)
                break
            except FutureTimeout as exc:
                future.cancel()
                if attempt == 0:
                    continue
                raise ToolInvocationError(
                    f"工具 {name} 两次执行均超过 {spec.timeout_seconds:g} 秒预算",
                    retryable=True,
                    attempts=attempts,
                    timed_out=True,
                ) from exc
            except (RepositoryBusyError, sqlite3.OperationalError) as exc:
                message = str(exc).casefold()
                retryable = isinstance(exc, RepositoryBusyError) or any(
                    marker in message
                    for marker in ("locked", "busy", "timeout", "interrupted")
                )
                if retryable and attempt == 0:
                    continue
                raise ToolInvocationError(
                    f"工具 {name} 的本地数据库暂时不可用：{type(exc).__name__}",
                    retryable=retryable,
                    attempts=attempts,
                ) from exc
        if output is _UNSET:
            raise ToolInvocationError(
                f"工具 {name} 未返回结果",
                retryable=True,
                attempts=attempts,
            )
        elapsed = monotonic() - started
        if isinstance(output, list) and len(output) > spec.result_limit:
            output = output[: spec.result_limit]
        return ToolInvocationResult(
            tool_name=spec.name,
            tool_version=spec.version,
            duration_ms=round(elapsed * 1000),
            output=output,
        )

    def search_local_literature(
        self,
        query: str,
        *,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[EvidenceItem]:
        def execute() -> list[EvidenceItem]:
            self.repository.ensure_index()
            return self.repository.search(query, limit=limit, space_id=space_id)

        result = self.invoke(
            "search_local_literature",
            caller="literature_researcher",
            operation=execute,
        )
        return result.output  # type: ignore[return-value]

    def validate_citations(
        self, answer: str, citations: list[AgentCitation]
    ) -> tuple[bool, list[str]]:
        return self.invoke(
            "validate_citations",
            caller="research_analyst",
            operation=lambda: self._validate_citations(answer, citations),
        ).output  # type: ignore[return-value]

    def _validate_citations(
        self, answer: str, citations: list[AgentCitation]
    ) -> tuple[bool, list[str]]:
        errors: list[str] = []
        defined = {citation.marker for citation in citations}
        used = {int(value) for value in re.findall(r"〔(\d+)〕", answer)}
        missing = sorted(used - defined)
        if missing:
            errors.append(f"答案使用了未定义引用：{missing}")
        unused = sorted(defined - used)
        if unused:
            errors.append(f"引用未在答案中使用：{unused}")
        if not used:
            errors.append("答案没有引用标记")
        for citation in citations:
            if not self.repository.page_contains_quote(
                citation.document_id,
                citation.page_number,
                citation.quote,
            ):
                errors.append(
                    f"[{citation.marker}] 原文片段不属于对应页码"
                )
        return not errors, errors

    def locate_relevant_documents(
        self,
        query: str,
        *,
        limit: int = 8,
        space_id: str | None = None,
    ) -> list[DocumentCandidate]:
        return self.invoke(
            "locate_relevant_documents",
            caller="literature_researcher",
            operation=lambda: self.repository.locate_documents(
                query, limit=limit, space_id=space_id
            ),
        ).output  # type: ignore[return-value]

    def deep_read_documents(
        self,
        query: str,
        document_ids: list[str],
        *,
        limit: int = 10,
    ) -> list[EvidenceItem]:
        return self.invoke(
            "deep_read_documents",
            caller="literature_researcher",
            operation=lambda: self.repository.deep_read_documents(
                query, document_ids, limit=limit
            ),
        ).output  # type: ignore[return-value]

    def read_document_metadata(
        self,
        document_id: str,
    ) -> EvidenceItem | None:
        return self.invoke(
            "read_document_metadata",
            caller="literature_researcher",
            operation=lambda: self.repository.document_metadata_evidence(
                document_id
            ),
        ).output  # type: ignore[return-value]
