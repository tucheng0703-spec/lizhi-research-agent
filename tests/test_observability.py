from __future__ import annotations

import time
from pathlib import Path


def seed_observability_evidence(client, tmp_path: Path) -> str:
    library = tmp_path / "observability-evidence"
    library.mkdir()
    (library / "peer-support.txt").write_text(
        "在线同伴通过情绪支持帮助慢性病患者缓解健康恐惧。"
        "研究使用问卷样本和回归模型，局限是样本来自单一社区。",
        encoding="utf-8",
    )
    permission = client.post(
        "/api/permissions/request",
        json={
            "action": "import",
            "target": str(library),
            "reason": "建立阶段 6 指标测试证据库",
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


def test_observability_explains_when_evaluation_data_is_missing(client):
    response = client.get(
        "/api/observability/overview?days=30",
        headers={"X-Admin-Key": "test-admin-key"},
    )
    assert response.status_code == 200
    overview = response.json()
    assert overview["overall_judgement"] == "no_data"
    assert "不能证明回答正确" in overview["overall_summary"]
    assert overview["latest_evaluation"] is None
    assert all(metric["definition"] for metric in overview["metrics"])
    assert all(metric["how_to_read"] for metric in overview["metrics"])


def test_observability_aggregates_real_runs_citations_and_evaluation(
    client, tmp_path: Path
):
    space_id = seed_observability_evidence(client, tmp_path)
    completed = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者缓解健康恐惧？",
            "space_id": space_id,
        },
    ).json()
    assert completed["status"] == "completed"
    client.post(
        "/api/agent/runs",
        json={
            "question": "量子引力如何改变黑洞事件视界？",
            "space_id": space_id,
        },
    )
    client.post(
        "/api/evaluations",
        json={
            "space_id": space_id,
            "dataset": {
                "name": "阶段6观测测试",
                "version": "1.0",
                "cases": [
                    {
                        "id": "grounded",
                        "question": "在线同伴如何帮助慢性病患者缓解健康恐惧？",
                        "expected_intent": "mechanism_analysis",
                        "expected_statuses": ["completed"],
                        "min_citations": 1,
                        "required_evidence_terms": ["健康恐惧"],
                    }
                ],
            },
        },
    )
    overview = client.get(
        "/api/observability/overview?days=30",
        headers={"X-Admin-Key": "test-admin-key"},
    ).json()
    metrics = {item["key"]: item for item in overview["metrics"]}
    assert metrics["evaluation_pass_rate"]["value"] == 1
    assert metrics["citation_validity_rate"]["value"] == 1
    assert metrics["grounded_completion_rate"]["value"] == 1
    assert metrics["safe_stop_count"]["value"] >= 1
    assert overview["latest_evaluation"]["dataset_name"] == "阶段6观测测试"
    assert overview["recent_runs"]


def test_observability_rejects_non_admin_users(client):
    response = client.get("/api/observability/overview?days=30")
    assert response.status_code == 401
