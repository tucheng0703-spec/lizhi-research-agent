from __future__ import annotations

from pathlib import Path


def request_permission(client, path: Path):
    return client.post(
        "/api/permissions/request",
        json={
            "action": "select_directory",
            "target": str(path),
            "reason": "检查测试资料类型",
        },
    )


def test_unapproved_permission_cannot_read_directory(client, tmp_path: Path):
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "paper.pdf").write_bytes(b"%PDF-test")

    requested = request_permission(client, papers)
    assert requested.status_code == 201

    inspected = client.post(
        "/api/files/inspect",
        json={"permission_id": requested.json()["id"], "path": str(papers)},
    )
    assert inspected.status_code == 403


def test_approved_scope_lists_only_first_level_metadata(client, tmp_path: Path):
    papers = tmp_path / "papers"
    nested = papers / "nested"
    nested.mkdir(parents=True)
    (papers / "paper.pdf").write_bytes(b"%PDF-test")
    (papers / "notes.md").write_text("# notes", encoding="utf-8")
    (papers / "image.png").write_bytes(b"png")
    (nested / "hidden.pdf").write_bytes(b"%PDF-hidden")

    requested = request_permission(client, papers).json()
    decision = client.post(
        f"/api/permissions/{requested['id']}/decision",
        json={"approved": True},
    )
    assert decision.status_code == 200

    inspected = client.post(
        "/api/files/inspect",
        json={"permission_id": requested["id"], "path": str(papers)},
    )
    assert inspected.status_code == 200
    body = inspected.json()
    assert [item["name"] for item in body["supported_files"]] == [
        "notes.md",
        "paper.pdf",
    ]
    assert body["recursive"] is False
    assert body["content_read"] is False
    assert body["skipped_count"] == 2


def test_sibling_directory_is_outside_authorized_scope(client, tmp_path: Path):
    allowed = tmp_path / "allowed"
    private = tmp_path / "private"
    allowed.mkdir()
    private.mkdir()
    (private / "secret.pdf").write_bytes(b"%PDF-secret")

    requested = request_permission(client, allowed).json()
    client.post(
        f"/api/permissions/{requested['id']}/decision",
        json={"approved": True},
    )
    inspected = client.post(
        "/api/files/inspect",
        json={"permission_id": requested["id"], "path": str(private)},
    )
    assert inspected.status_code == 403
    assert inspected.json()["detail"] == "目标超出已授权范围"


def test_disk_root_and_sensitive_directory_are_rejected(client, tmp_path: Path):
    root = Path(tmp_path.anchor)
    root_response = request_permission(client, root)
    assert root_response.status_code == 422

    sensitive = tmp_path / ".ssh"
    sensitive.mkdir()
    sensitive_response = request_permission(client, sensitive)
    assert sensitive_response.status_code == 422


def test_audit_log_redacts_original_path(client, project: Path, tmp_path: Path):
    papers = tmp_path / "private-research-papers"
    papers.mkdir()
    requested = request_permission(client, papers)
    assert requested.status_code == 201

    audit_text = (project / "logs" / "audit.jsonl").read_text(encoding="utf-8")
    assert str(papers) not in audit_text
    assert "[redacted:" in audit_text

