from __future__ import annotations

from fastapi.testclient import TestClient

from backend.config.settings import Settings
from backend.main import create_app


def _headers(participant: str) -> dict[str, str]:
    return {
        "X-Evaluation-Key": "invite-2468",
        "X-Evaluation-Participant": participant,
    }


def test_small_group_evaluation_is_gated_isolated_and_read_only(
    project,
):
    settings = Settings(
        app_name="Evaluation Research Agent",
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
        evaluation_mode=True,
        evaluation_access_code="invite-2468",
    )
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/evaluation/config")
        assert config.status_code == 200
        assert config.json()["evaluation_mode"] is True

        assert client.get("/api/spaces").status_code == 401
        wrong = client.post(
            "/api/evaluation/access",
            json={
                "access_code": "wrong",
                "participant_id": "participant_a",
            },
        )
        assert wrong.status_code == 401
        allowed = client.post(
            "/api/evaluation/access",
            json={
                "access_code": "invite-2468",
                "participant_id": "participant_a",
            },
        )
        assert allowed.status_code == 200

        admin_headers = {"X-Admin-Key": "test-admin-key"}
        space = client.post(
            "/api/spaces",
            headers=admin_headers,
            json={
                "name": "评测空间",
                "discipline": "medical management",
                "research_question": "test",
            },
        ).json()

        assert client.get(
            "/api/spaces",
            headers=_headers("participant_a"),
        ).status_code == 200
        assert client.post(
            "/api/permissions/request",
            headers=_headers("participant_a"),
            json={
                "action": "import",
                "target": "D:\\参考文献",
                "reason": "test",
            },
        ).status_code == 403
        assert client.post(
            "/api/tasks",
            headers=_headers("participant_a"),
            json={
                "goal": "生成一份文献综述",
                "task_type": "literature_review",
                "space_id": space["id"],
            },
        ).status_code == 403

        run_a = client.post(
            "/api/agent/runs",
            headers=_headers("participant_a"),
            json={
                "question": "查找在线健康社区相关文献",
                "space_id": space["id"],
            },
        ).json()
        run_b = client.post(
            "/api/agent/runs",
            headers=_headers("participant_b"),
            json={
                "question": "分析医生团队绩效",
                "space_id": space["id"],
            },
        ).json()
        sessions_a = client.get(
            "/api/agent/sessions",
            headers=_headers("participant_a"),
        ).json()
        sessions_b = client.get(
            "/api/agent/sessions",
            headers=_headers("participant_b"),
        ).json()
        assert [item["id"] for item in sessions_a] == [run_a["session_id"]]
        assert [item["id"] for item in sessions_b] == [run_b["session_id"]]
        assert client.get(
            f"/api/agent/sessions/{run_b['session_id']}",
            headers=_headers("participant_a"),
        ).status_code == 404

        feedback = client.post(
            "/api/evaluation/feedback",
            headers=_headers("participant_a"),
            json={
                "participant_name": "同学 A",
                "session_id": run_a["session_id"],
                "run_id": run_a["id"],
                "task_kind": "find_literature",
                "task_success": "partial",
                "helpfulness": 4,
                "evidence_trust": 5,
                "ease_of_use": 3,
                "would_use_again": True,
                "comment": "希望检索更快。",
            },
        )
        assert feedback.status_code == 201
        summary = client.get(
            "/api/evaluation/feedback/summary",
            headers=admin_headers,
        ).json()
        assert summary["response_count"] == 1
        assert summary["partial_success_count"] == 1
        assert summary["average_evidence_trust"] == 5


def test_personal_local_evaluation_uses_own_library_and_exports_safe_feedback(
    project,
):
    papers = project / "my-papers"
    papers.mkdir()
    (papers / "sample.txt").write_text(
        "Local research evidence for this participant.",
        encoding="utf-8",
    )
    settings = Settings(
        app_name="Personal Research Agent",
        app_env="test",
        host="127.0.0.1",
        port=8000,
        data_dir=project / "data",
        log_dir=project / "logs",
        database_path=project / "data" / "personal.db",
        downloads_dir=project / "data" / "downloads",
        permission_ttl_minutes=15,
        project_root=project,
        evaluation_mode=True,
        evaluation_profile="personal_local",
    )
    participant_headers = {
        "X-Evaluation-Participant": "personal_browser_001",
    }
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/evaluation/config").json()
        assert config["evaluation_profile"] == "personal_local"
        assert config["requires_access_code"] is False
        assert config["local_library_enabled"] is True
        assert config["feedback_export_enabled"] is True

        space_response = client.post(
            "/api/spaces",
            json={
                "name": "我的研究空间",
                "discipline": "information systems",
                "research_question": "How does a team affect performance?",
            },
        )
        assert space_response.status_code == 201

        permission = client.post(
            "/api/permissions/request",
            json={
                "action": "import",
                "target": str(papers),
                "reason": "import my own literature",
            },
        )
        assert permission.status_code == 201
        decision = client.post(
            f"/api/permissions/{permission.json()['id']}/decision",
            json={"approved": True},
        )
        assert decision.status_code == 200
        preview = client.post(
            "/api/library/preview",
            json={
                "permission_id": decision.json()["id"],
                "path": str(papers),
                "recursive": True,
            },
        )
        assert preview.status_code == 200
        assert preview.json()["supported_files"] == 1

        assert client.post(
            "/api/tasks",
            json={
                "goal": "batch task",
                "task_type": "literature_review",
                "space_id": space_response.json()["id"],
            },
        ).status_code == 403

        feedback = client.post(
            "/api/evaluation/feedback",
            headers=participant_headers,
            json={
                "participant_name": "Tester B",
                "task_kind": "find_literature",
                "task_success": "yes",
                "helpfulness": 4,
                "evidence_trust": 4,
                "ease_of_use": 3,
                "would_use_again": True,
                "comment": "Imported my own folder.",
            },
        )
        assert feedback.status_code == 201
        exported = client.get(
            "/api/evaluation/feedback/export",
            headers=participant_headers,
        )
        assert exported.status_code == 200
        exported_text = exported.text
        assert str(papers) not in exported_text
        assert "Local research evidence" not in exported_text
        assert exported.json()["feedback"]["response_count"] == 1
