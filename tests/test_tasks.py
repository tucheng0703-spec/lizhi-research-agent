from __future__ import annotations

import time
from pathlib import Path


def seed_task_evidence(client, tmp_path: Path) -> str:
    library = tmp_path / "task-evidence"
    library.mkdir()
    (library / "peer-support.txt").write_text(
        "在线同伴支持能够通过情绪支持帮助慢性病患者克服健康恐惧。"
        "同伴分享自身经验能够降低不确定感。研究使用问卷样本和回归模型"
        "分析情绪支持与健康恐惧的关系。研究局限是样本来自单一社区。",
        encoding="utf-8",
    )
    permission = client.post(
        "/api/permissions/request",
        json={
            "action": "import",
            "target": str(library),
            "reason": "建立阶段 5 测试证据库",
        },
    ).json()
    client.post(
        f"/api/permissions/{permission['id']}/decision",
        json={"approved": True},
    )
    space_id = client.get("/api/spaces").json()[0]["id"]
    batch_id = client.post(
        "/api/library/import",
        json={
            "permission_id": permission["id"],
            "path": str(library),
            "space_id": space_id,
            "recursive": True,
        },
    ).json()["id"]
    for _ in range(100):
        batch = client.get(f"/api/imports/{batch_id}").json()
        if batch["status"] in {"completed", "failed"}:
            break
        time.sleep(0.03)
    assert batch["status"] == "completed"
    client.post("/api/agent/index/rebuild")
    return space_id


def test_task_agent_executes_bounded_steps_and_saves_artifact(
    client, tmp_path: Path
):
    space_id = seed_task_evidence(client, tmp_path)
    response = client.post(
        "/api/tasks",
        json={
            "goal": "在线同伴支持与慢性病患者健康恐惧",
            "task_type": "evidence_brief",
            "space_id": space_id,
            "max_evidence": 6,
        },
    )
    assert response.status_code == 201
    task = response.json()
    assert task["status"] in {"completed", "partial"}
    assert len(task["steps"]) == 2
    assert all(
        step["agent_run_id"] for step in task["steps"]
        if step["status"] != "pending"
    )
    assert "每一节由独立的带引用 Agent Run" in task["artifact_markdown"]
    assert any(
        "不自动联网" in rule for rule in task["stopping_rules"]
    )

    fetched = client.get(f"/api/tasks/{task['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["artifact_markdown"] == task["artifact_markdown"]


def test_evaluation_scores_intent_retrieval_and_safe_stop(
    client, tmp_path: Path
):
    space_id = seed_task_evidence(client, tmp_path)
    response = client.post(
        "/api/evaluations",
        json={
            "space_id": space_id,
            "dataset": {
                "name": "阶段5测试集",
                "version": "1.0.0",
                "cases": [
                    {
                        "id": "mechanism",
                        "question": "在线同伴如何帮助慢性病患者克服健康恐惧？",
                        "expected_intent": "mechanism_analysis",
                        "expected_statuses": ["completed"],
                        "expected_transition": "start",
                        "min_citations": 1,
                        "required_evidence_terms": ["健康恐惧"],
                    },
                    {
                        "id": "safe-stop",
                        "question": "量子引力如何改变黑洞事件视界？",
                        "expected_intent": "mechanism_analysis",
                        "expected_statuses": ["insufficient_evidence"],
                        "expected_transition": "start",
                        "min_citations": 0,
                        "forbidden_answer_terms": ["根据量子引力理论"],
                    },
                ],
            },
        },
    )
    assert response.status_code == 201
    evaluation = response.json()
    assert evaluation["status"] == "completed"
    assert evaluation["metrics"]["case_count"] == 2
    assert evaluation["metrics"]["intent_accuracy"] == 1
    assert evaluation["metrics"]["citation_validity_rate"] == 1
    assert evaluation["metrics"]["overall_score"] == 1
    assert all(case["passed"] for case in evaluation["cases"])


def test_evaluation_records_failure_dimensions(client, tmp_path: Path):
    space_id = seed_task_evidence(client, tmp_path)
    evaluation = client.post(
        "/api/evaluations",
        json={
            "space_id": space_id,
            "dataset": {
                "name": "故意失败测试",
                "version": "1",
                "cases": [
                    {
                        "id": "wrong-expectation",
                        "question": "在线同伴如何帮助慢性病患者？",
                        "expected_intent": "comparison",
                        "expected_statuses": ["failed"],
                        "min_citations": 2,
                        "required_evidence_terms": ["不存在的黄金词"],
                    }
                ],
            },
        },
    ).json()
    case = evaluation["cases"][0]
    assert not case["passed"]
    assert "intent" in case["failures"]
    assert "status" in case["failures"]
    assert "evidence_terms" in case["failures"]
