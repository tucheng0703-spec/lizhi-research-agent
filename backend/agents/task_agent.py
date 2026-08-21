from __future__ import annotations

from dataclasses import dataclass

from backend.agents.research_agent import ResearchAgent
from backend.repositories.task_repository import TaskRepository
from backend.schemas.agent import AgentRunStatus
from backend.schemas.task import (
    ResearchTask,
    ResearchTaskCreate,
    ResearchTaskStatus,
    ResearchTaskStepStatus,
    ResearchTaskType,
)
from backend.services.audit_service import AuditService


@dataclass(slots=True)
class TaskAgentDependencies:
    repository: TaskRepository
    research_agent: ResearchAgent
    audit: AuditService


class ResearchTaskAgent:
    """Runs bounded, auditable research workflows over the local evidence tool."""

    def __init__(self, dependencies: TaskAgentDependencies) -> None:
        self.repository = dependencies.repository
        self.research_agent = dependencies.research_agent
        self.audit = dependencies.audit

    def execute(self, request: ResearchTaskCreate) -> ResearchTask:
        plan = self._plan(request.task_type, request.goal)
        task_id = self.repository.create_task(
            goal=request.goal.strip(),
            task_type=request.task_type,
            space_id=request.space_id,
            plan_rationale=plan["rationale"],
            success_criteria=[
                "每个结论来自指定研究空间的本地证据",
                "每个子任务保存独立 Agent Run 与已校验引用",
                "证据不足时保留缺口，不用模型常识补齐",
            ],
            stopping_rules=[
                "任一步需要用户补充关键信息时停止后续步骤",
                "连续步骤均无本地证据时停止",
                "不自动联网、登录或下载文献",
                "引用校验失败的子任务不得进入成果包",
            ],
            steps=plan["steps"],
        )
        self.repository.update_task(task_id, ResearchTaskStatus.RUNNING)
        task = self._require_task(task_id)
        completed = 0
        insufficient = 0
        for step in task.steps:
            self.repository.update_step(
                step.id, ResearchTaskStepStatus.RUNNING
            )
            run = self.research_agent.run(
                step.question,
                space_id=request.space_id,
                max_evidence=request.max_evidence,
            )
            step_status = self._step_status(run.status)
            summary = run.answer.strip()
            self.repository.update_step(
                step.id,
                step_status,
                agent_run_id=run.id,
                result_summary=summary,
                completed=True,
            )
            if step_status == ResearchTaskStepStatus.COMPLETED:
                completed += 1
            elif step_status == ResearchTaskStepStatus.INSUFFICIENT_EVIDENCE:
                insufficient += 1
            elif step_status == ResearchTaskStepStatus.NEEDS_CLARIFICATION:
                self.repository.update_task(
                    task_id,
                    ResearchTaskStatus.NEEDS_CLARIFICATION,
                    artifact_markdown=self._artifact(task_id),
                    stop_reason="child_run_needs_clarification",
                    completed=True,
                )
                return self._require_task(task_id)
            elif step_status == ResearchTaskStepStatus.RECOVERABLE_ERROR:
                self.repository.update_task(
                    task_id,
                    ResearchTaskStatus.PARTIAL,
                    artifact_markdown=self._artifact(task_id),
                    stop_reason="child_run_recoverable_error",
                    completed=True,
                )
                return self._require_task(task_id)
            else:
                self.repository.update_task(
                    task_id,
                    ResearchTaskStatus.PARTIAL if completed else ResearchTaskStatus.FAILED,
                    artifact_markdown=self._artifact(task_id),
                    stop_reason="child_run_failed",
                    completed=True,
                )
                return self._require_task(task_id)
            if insufficient >= 2 and completed == 0:
                break

        status = (
            ResearchTaskStatus.COMPLETED
            if completed == len(task.steps)
            else ResearchTaskStatus.PARTIAL
        )
        stop_reason = (
            "all_planned_steps_completed"
            if status == ResearchTaskStatus.COMPLETED
            else "local_evidence_gap"
        )
        self.repository.update_task(
            task_id,
            status,
            artifact_markdown=self._artifact(task_id),
            stop_reason=stop_reason,
            completed=True,
        )
        self.audit.record(
            "research_task_agent",
            status.value,
            {
                "task_id": task_id,
                "task_type": request.task_type.value,
                "step_count": len(task.steps),
                "completed_steps": completed,
            },
        )
        return self._require_task(task_id)

    @staticmethod
    def _plan(
        task_type: ResearchTaskType, goal: str
    ) -> dict[str, object]:
        templates: dict[
            ResearchTaskType, tuple[str, list[tuple[str, str]]]
        ] = {
            ResearchTaskType.EVIDENCE_BRIEF: (
                "先定位直接证据，再识别证据边界，形成可核验简报。",
                [
                    ("核心证据", f"围绕“{goal}”，本地文献有哪些直接证据和结论？"),
                    ("证据边界", f"围绕“{goal}”，现有证据有哪些局限与不能支持的结论？"),
                ],
            ),
            ResearchTaskType.LITERATURE_REVIEW: (
                "按主题结论、研究方法和争议空白三个维度组织小型综述。",
                [
                    ("主题与结论", f"围绕“{goal}”，现有文献主要有哪些主题和结论？"),
                    ("研究方法", f"围绕“{goal}”，现有文献使用了哪些研究方法、样本和变量？"),
                    ("争议与空白", f"围绕“{goal}”，现有文献有哪些局限、争议和未来研究方向？"),
                ],
            ),
            ResearchTaskType.METHOD_REVIEW: (
                "专门审查研究设计，不把主题性论述误当成方法证据。",
                [
                    ("方法识别", f"围绕“{goal}”，文献采用了哪些研究方法、数据和样本？"),
                    ("测量与变量", f"围绕“{goal}”，核心变量如何测量，分析模型如何设置？"),
                    ("方法局限", f"围绕“{goal}”，研究方法有哪些局限与改进方向？"),
                ],
            ),
            ResearchTaskType.RESEARCH_GAP: (
                "先总结已有共识，再寻找被证据支持的局限，避免凭空制造研究空白。",
                [
                    ("已有覆盖", f"围绕“{goal}”，现有文献已经回答了哪些问题？"),
                    ("明确局限", f"围绕“{goal}”，文献明确报告了哪些局限或不足？"),
                    ("空白候选", f"围绕“{goal}”，基于已有局限可以提出哪些未来研究方向？"),
                ],
            ),
        }
        rationale, steps = templates[task_type]
        return {"rationale": rationale, "steps": steps}

    @staticmethod
    def _step_status(status: AgentRunStatus) -> ResearchTaskStepStatus:
        return {
            AgentRunStatus.COMPLETED: ResearchTaskStepStatus.COMPLETED,
            AgentRunStatus.INSUFFICIENT_EVIDENCE:
                ResearchTaskStepStatus.INSUFFICIENT_EVIDENCE,
            AgentRunStatus.NEEDS_CLARIFICATION:
                ResearchTaskStepStatus.NEEDS_CLARIFICATION,
            AgentRunStatus.RECOVERABLE_ERROR:
                ResearchTaskStepStatus.RECOVERABLE_ERROR,
        }.get(status, ResearchTaskStepStatus.FAILED)

    def _artifact(self, task_id: str) -> str:
        task = self._require_task(task_id)
        lines = [
            f"# 科研任务成果包：{task.goal}",
            "",
            f"- 任务 ID：`{task.id}`",
            f"- 任务类型：`{task.task_type.value}`",
            f"- 研究空间：`{task.space_id}`",
            "",
            "> 每一节由独立的带引用 Agent Run 生成。引用编号只在该节内有效，"
            "请通过对应运行 ID 回看文献、页码和原文。",
        ]
        for step in task.steps:
            lines.extend(
                [
                    "",
                    f"## {step.sequence}. {step.name}",
                    "",
                    f"- 状态：`{step.status.value}`",
                    f"- 子运行：`{step.agent_run_id or '尚未执行'}`",
                    "",
                    step.result_summary or "尚无结果。",
                ]
            )
        lines.extend(
            [
                "",
                "## 证据边界",
                "",
                "- 本成果包只汇总指定研究空间中的本地证据。",
                "- `insufficient_evidence` 表示文献缺口，不代表现实中没有相关研究。",
                "- 成果包是研究辅助材料，不能替代作者核读原文与学术判断。",
            ]
        )
        return "\n".join(lines)

    def _require_task(self, task_id: str) -> ResearchTask:
        task = self.repository.get_task(task_id)
        if task is None:
            raise RuntimeError("科研任务记录丢失")
        return task

