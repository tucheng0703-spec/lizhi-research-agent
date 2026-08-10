from __future__ import annotations

import time
from pathlib import Path


def _approve_and_import(client, library: Path, space_id: str) -> None:
    permission = client.post(
        "/api/permissions/request",
        json={
            "action": "import",
            "target": str(library),
            "reason": "验证中英文文献统一分类",
        },
    )
    permission_id = permission.json()["id"]
    approved = client.post(
        f"/api/permissions/{permission_id}/decision",
        json={"approved": True},
    )
    assert approved.status_code == 200
    started = client.post(
        "/api/library/import",
        json={
            "permission_id": permission_id,
            "path": str(library),
            "space_id": space_id,
            "recursive": True,
        },
    )
    assert started.status_code == 202
    for _ in range(100):
        batch = client.get(
            f"/api/imports/{started.json()['id']}"
        ).json()
        if batch["status"] in {"completed", "failed"}:
            assert batch["status"] == "completed"
            assert batch["imported"] == 2
            return
        time.sleep(0.03)
    raise AssertionError("import batch did not finish")


def test_bilingual_documents_share_one_taxonomy(client, tmp_path: Path):
    library = tmp_path / "bilingual-library"
    library.mkdir()
    (library / "医生团队加入与平台绩效.txt").write_text(
        (
            "医生团队加入行为会影响在线医疗平台中的医生服务绩效。"
            "本研究分析医疗团队、医生协作与患者服务。"
        ),
        encoding="utf-8",
    )
    (library / "physician-team-performance.txt").write_text(
        (
            "Does physicians' medical team joining behavior affect their "
            "performance on an online healthcare platform? This study "
            "examines physician teams, team joining and collaboration."
        ),
        encoding="utf-8",
    )
    space_id = client.get("/api/spaces").json()[0]["id"]
    _approve_and_import(client, library, space_id)

    unauthorized = client.post(
        "/api/admin/classification/rebuild",
        json={"space_id": space_id},
    )
    assert unauthorized.status_code == 401
    rebuilt = client.post(
        "/api/admin/classification/rebuild",
        headers={"X-Admin-Key": "test-admin-key"},
        json={"space_id": space_id},
    )
    assert rebuilt.status_code == 200
    result = rebuilt.json()
    assert result["classified_documents"] == 2
    assert result["language_counts"]["zh"] == 1
    assert result["language_counts"]["en"] == 1

    tree = client.get(
        "/api/classification/tree",
        params={"space_id": space_id},
    )
    assert tree.status_code == 200
    root = tree.json()
    assert root["classified_documents"] == 2
    assert all(node["name_zh"] and node["name_en"] for node in root["nodes"])

    documents = client.get("/api/documents").json()
    paths = []
    for document in documents:
        response = client.get(
            f"/api/documents/{document['id']}/classification",
            params={"space_id": space_id},
        )
        assert response.status_code == 200
        classification = response.json()
        assert len(classification["path_zh"]) == 3
        assert len(classification["path_en"]) == 3
        paths.append(classification["path_en"])

    assert paths[0] == paths[1]
    assert paths[0][-1] == "Physician Teams & Collaboration"

    classified_documents = client.get(
        "/api/classification/nodes/H-ONLINE-TEAM/documents",
        params={"space_id": space_id},
    )
    assert classified_documents.status_code == 200
    items = classified_documents.json()
    assert len(items) == 2
    assert {item["language"] for item in items} == {"zh", "en"}
