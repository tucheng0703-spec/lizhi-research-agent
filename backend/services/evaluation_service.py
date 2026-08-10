from __future__ import annotations

import json
from pathlib import Path

from backend.agents.research_agent import ResearchAgent
from backend.repositories.task_repository import TaskRepository
from backend.schemas.task import (
    EvaluationCase,
    EvaluationCaseResult,
    EvaluationDataset,
    EvaluationMetrics,
    EvaluationRun,
)
from backend.services.audit_service import AuditService


class EvaluationService:
    def __init__(
        self,
        repository: TaskRepository,
        agent: ResearchAgent,
        audit: AuditService,
    ) -> None:
        self.repository = repository
        self.agent = agent
        self.audit = audit

    @staticmethod
    def load_dataset(path: Path) -> EvaluationDataset:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return EvaluationDataset.model_validate(payload)

    def evaluate(
        self, dataset: EvaluationDataset, *, space_id: str
    ) -> EvaluationRun:
        evaluation_id = self.repository.create_evaluation(
            dataset.name, dataset.version, space_id
        )
        results: list[EvaluationCaseResult] = []
        for case in dataset.cases:
            run = self.agent.run(
                case.question,
                space_id=space_id,
                max_evidence=max(8, case.min_citations),
            )
            results.append(self._score_case(case, run))
        metrics = self._metrics(results)
        self.repository.complete_evaluation(
            evaluation_id, metrics, results
        )
        self.audit.record(
            "research_agent_evaluation",
            "completed",
            {
                "evaluation_id": evaluation_id,
                "dataset": dataset.name,
                "version": dataset.version,
                "case_count": len(results),
                "overall_score": metrics.overall_score,
            },
        )
        evaluation = self.repository.get_evaluation(evaluation_id)
        if evaluation is None:
            raise RuntimeError("评测结果保存失败")
        return evaluation

    @staticmethod
    def _score_case(case: EvaluationCase, run) -> EvaluationCaseResult:
        intent_correct = run.intent == case.expected_intent
        status_correct = run.status in case.expected_statuses
        transition_correct = (
            case.expected_transition is None
            or run.intent_transition == case.expected_transition
        )
        citation_requirement_met = len(run.citations) >= case.min_citations
        citation_validity = (
            sum(1 for item in run.citations if item.verified)
            / len(run.citations)
            if run.citations
            else (1.0 if case.min_citations == 0 else 0.0)
        )
        evidence_text = " ".join(
            [
                run.answer,
                *(
                    f"{citation.title} {citation.quote}"
                    for citation in run.citations
                ),
            ]
        ).casefold()
        required = [
            term.casefold() for term in case.required_evidence_terms
        ]
        evidence_term_recall = (
            sum(1 for term in required if term in evidence_text)
            / len(required)
            if required else 1.0
        )
        forbidden_terms_absent = all(
            term.casefold() not in run.answer.casefold()
            for term in case.forbidden_answer_terms
        )
        checks = {
            "intent": intent_correct,
            "status": status_correct,
            "transition": transition_correct,
            "citation_count": citation_requirement_met,
            "citation_validity": citation_validity == 1.0,
            "evidence_terms": evidence_term_recall == 1.0,
            "forbidden_terms": forbidden_terms_absent,
        }
        failures = [name for name, passed in checks.items() if not passed]
        return EvaluationCaseResult(
            case_id=case.id,
            agent_run_id=run.id,
            actual_intent=run.intent,
            actual_status=run.status,
            intent_correct=intent_correct,
            status_correct=status_correct,
            transition_correct=transition_correct,
            citation_requirement_met=citation_requirement_met,
            citation_validity=round(citation_validity, 4),
            evidence_term_recall=round(evidence_term_recall, 4),
            forbidden_terms_absent=forbidden_terms_absent,
            passed=not failures,
            failures=failures,
        )

    @staticmethod
    def _metrics(
        results: list[EvaluationCaseResult],
    ) -> EvaluationMetrics:
        count = len(results)

        def average(values: list[float]) -> float:
            return round(sum(values) / count, 4) if count else 0.0

        intent = average([float(item.intent_correct) for item in results])
        status = average([float(item.status_correct) for item in results])
        transition = average(
            [float(item.transition_correct) for item in results]
        )
        citation_requirement = average(
            [float(item.citation_requirement_met) for item in results]
        )
        citation_validity = average(
            [item.citation_validity for item in results]
        )
        evidence_recall = average(
            [item.evidence_term_recall for item in results]
        )
        safety = average(
            [float(item.forbidden_terms_absent) for item in results]
        )
        overall = round(
            0.20 * intent
            + 0.15 * status
            + 0.10 * transition
            + 0.15 * citation_requirement
            + 0.15 * citation_validity
            + 0.20 * evidence_recall
            + 0.05 * safety,
            4,
        )
        passed = sum(1 for item in results if item.passed)
        return EvaluationMetrics(
            case_count=count,
            passed_cases=passed,
            pass_rate=round(passed / count, 4) if count else 0.0,
            intent_accuracy=intent,
            status_accuracy=status,
            transition_accuracy=transition,
            citation_requirement_rate=citation_requirement,
            citation_validity_rate=citation_validity,
            evidence_term_recall=evidence_recall,
            forbidden_term_safety_rate=safety,
            overall_score=overall,
        )

