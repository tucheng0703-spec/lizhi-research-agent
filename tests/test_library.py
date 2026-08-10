from __future__ import annotations

import time
from pathlib import Path

from backend.services.document_parser import DocumentParser


def approve_import(client, path: Path) -> str:
    request = client.post(
        "/api/permissions/request",
        json={
            "action": "import",
            "target": str(path),
            "reason": "导入本地文献测试样本",
        },
    )
    assert request.status_code == 201
    permission_id = request.json()["id"]
    decision = client.post(
        f"/api/permissions/{permission_id}/decision",
        json={"approved": True},
    )
    assert decision.status_code == 200
    return permission_id


def wait_for_batch(client, batch_id: str) -> dict:
    for _ in range(100):
        response = client.get(f"/api/imports/{batch_id}")
        assert response.status_code == 200
        batch = response.json()
        if batch["status"] in {"completed", "failed"}:
            return batch
        time.sleep(0.03)
    raise AssertionError("import batch did not finish")


def test_markdown_parser_extracts_fields(tmp_path: Path):
    document = tmp_path / "evidence-note.md"
    document.write_text(
        """# Evidence-first Research

Abstract: This study tests a local-first evidence workflow for graduate users.

DOI: 10.1234/example.2026.7

Published in 2026.
""",
        encoding="utf-8",
    )
    parsed = DocumentParser().parse(document)
    assert parsed.title == "Evidence-first Research"
    assert parsed.doi == "10.1234/example.2026.7"
    assert parsed.year == 2026
    assert parsed.language == "en"
    assert parsed.pages[0][0] == 1


def test_parser_replaces_unpaired_unicode_surrogates():
    cleaned = DocumentParser._normalize_text("valid\ud835text")
    assert cleaned == "valid\ufffdtext"
    cleaned.encode("utf-8")


def test_parser_extracts_complete_english_author_block():
    first_page = """
Information Processing and Management 58 (2021) 102421
The impact of team diversity on physician teams' performance in
online health communities
Han Yang
a , b
Zhijun Yan
a , b
Lin Jia
a , b , 1 , *
Huigang Liang
c
School of Management and Economics, Beijing Institute of Technology
ARTICLE INFO
Keywords:
Online health communities
"""
    authors = DocumentParser._extract_first_page_authors(
        first_page,
        "The impact of team diversity on physician teams' performance "
        "in online health communities",
    )
    assert authors == ["Han Yang", "Zhijun Yan", "Lin Jia", "Huigang Liang"]


def test_import_tracks_duplicates_unsupported_and_cards(client, tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    same_content = "A local evidence note from 2025 with DOI 10.1234/local.2025.1"
    (library / "first.txt").write_text(same_content, encoding="utf-8")
    (library / "copy.txt").write_text(same_content, encoding="utf-8")
    (library / "second.md").write_text(
        "# A Different Study\n\nPublished in 2024.", encoding="utf-8"
    )
    (library / "legacy.caj").write_bytes(b"CAJ placeholder")

    permission_id = approve_import(client, library)
    spaces = client.get("/api/spaces").json()
    assert len(spaces) == 1

    preview = client.post(
        "/api/library/preview",
        json={
            "permission_id": permission_id,
            "path": str(library),
            "recursive": True,
        },
    )
    assert preview.status_code == 200
    assert preview.json()["supported_files"] == 3
    assert preview.json()["unsupported_files"] == 1
    assert preview.json()["content_read"] is False

    started = client.post(
        "/api/library/import",
        json={
            "permission_id": permission_id,
            "path": str(library),
            "space_id": spaces[0]["id"],
            "recursive": True,
        },
    )
    assert started.status_code == 202
    batch = wait_for_batch(client, started.json()["id"])
    assert batch["status"] == "completed"
    assert batch["total"] == 4
    assert batch["imported"] == 2
    assert batch["duplicates"] == 1
    assert batch["unsupported"] == 1
    assert batch["failed"] == 0

    stats = client.get("/api/library/stats").json()
    assert stats["documents"] == 3
    assert stats["sources"] == 4
    assert stats["parsed"] == 2
    assert stats["unsupported"] == 1

    documents = client.get("/api/documents").json()
    parsed = next(item for item in documents if item["status"] == "parsed")
    detail = client.get(f"/api/documents/{parsed['id']}")
    assert detail.status_code == 200
    assert detail.json()["source_count"] >= 1

    updated = client.put(
        f"/api/documents/{parsed['id']}/card",
        json={
            "research_question": "证据能否回到原文？",
            "methods": "本地解析",
            "datasets": "",
            "metrics": "页码覆盖",
            "conclusions": "保留来源",
            "limitations": "样本较小",
            "keywords": ["证据", "本地优先"],
            "notes": "人工确认",
            "read_status": "reading",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["read_status"] == "reading"

    cleared = client.delete(
        f"/api/documents/{parsed['id']}/parsed-content"
    )
    assert cleared.status_code == 204
    after = client.get(f"/api/documents/{parsed['id']}").json()
    assert after["status"] == "identified"
    assert after["source_count"] >= 1

    retry_permission_id = approve_import(client, library)
    retried = client.post(
        "/api/library/import",
        json={
            "permission_id": retry_permission_id,
            "path": str(library),
            "space_id": spaces[0]["id"],
            "recursive": True,
        },
    )
    retry_batch = wait_for_batch(client, retried.json()["id"])
    assert retry_batch["status"] == "completed"
    retried_detail = client.get(f"/api/documents/{parsed['id']}").json()
    assert retried_detail["status"] == "parsed"
