from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from datetime import UTC, datetime
import json

import httpx
from pypdf import PdfWriter

from backend.agents.browser_adapter import EgoLiteBrowserAdapter
from backend.repositories.discovery_repository import DiscoveryRepository
from backend.schemas.discovery import (
    AccessRoute,
    DiscoverySearchRequest,
    DiscoverySource,
    DownloadStatus,
    OpenAccessDownloadCreate,
)
from backend.schemas.permission import (
    PermissionAction,
    PermissionRequestCreate,
)
from backend.services.discovery_service import ScholarlyDiscoveryService
from backend.services.literature_download_service import (
    LiteratureDownloadService,
)


def test_crossref_discovery_is_metadata_only(client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.crossref.org"
        return httpx.Response(
            200,
            json={
                "message": {
                    "items": [
                        {
                            "DOI": "10.1234/example",
                            "title": ["Risk Stratification in Care"],
                            "author": [
                                {"given": "Ada", "family": "Researcher"}
                            ],
                            "published-online": {
                                "date-parts": [[2025, 1, 2]]
                            },
                            "container-title": ["Example Journal"],
                            "URL": "https://doi.org/10.1234/example",
                        }
                    ]
                }
            },
        )

    service = ScholarlyDiscoveryService(
        client.app.state.discovery_repository,
        client.app.state.audit_service,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = service.search(
        DiscoverySearchRequest(
            query="risk stratification",
            sources=[DiscoverySource.CROSSREF],
            limit=5,
        )
    )
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.doi == "10.1234/example"
    assert candidate.access_route == AccessRoute.METADATA_ONLY
    assert candidate.pdf_url is None
    assert candidate.rights_basis == "crossref_metadata_only"


def test_crossref_filters_peer_review_records(client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message": {
                    "items": [
                        {
                            "DOI": "10.1/paper/v1/review1",
                            "title": ["Review for \"A Real Paper\""],
                            "type": "peer-review",
                            "URL": "https://doi.org/10.1/paper/v1/review1",
                        },
                        {
                            "DOI": "10.1/paper",
                            "title": ["A Real Research Paper"],
                            "type": "journal-article",
                            "URL": "https://doi.org/10.1/paper",
                        },
                    ]
                }
            },
        )

    service = ScholarlyDiscoveryService(
        client.app.state.discovery_repository,
        client.app.state.audit_service,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = service.search(
        DiscoverySearchRequest(
            query="real paper",
            sources=[DiscoverySource.CROSSREF],
        )
    )
    assert [item.title for item in result.candidates] == [
        "A Real Research Paper"
    ]


def test_openalex_without_key_is_skipped_with_warning(client):
    service = ScholarlyDiscoveryService(
        client.app.state.discovery_repository,
        client.app.state.audit_service,
        openalex_api_key="",
    )
    result = service.search(
        DiscoverySearchRequest(
            query="online peer support",
            sources=[DiscoverySource.OPENALEX],
        )
    )
    assert result.candidates == []
    assert "OpenAlex 未配置 API Key" in result.warnings[0]


def test_browser_handoff_never_claims_to_bypass_access_controls(client):
    repository = client.app.state.discovery_repository
    search_id = repository.create_search("test", ["crossref"], {})
    candidate = repository.save_candidates(
        search_id,
        [
            {
                "source": DiscoverySource.CROSSREF,
                "external_id": "10.1/paywalled",
                "doi": "10.1/paywalled",
                "title": "Authenticated Paper",
                "authors": [],
                "year": 2025,
                "venue": "Journal",
                "abstract": "",
                "landing_url": "https://example.org/paper",
                "pdf_url": None,
                "access_route": AccessRoute.AUTHENTICATED,
                "is_open_access": False,
                "license": None,
                "rights_basis": "publisher_auth_required",
            }
        ],
    )[0]
    handoff = EgoLiteBrowserAdapter().handoff(candidate)
    assert handoff.requires_user_action is True
    assert any("验证码" in item for item in handoff.prohibited_actions)
    assert any("Cookie" in item for item in handoff.prohibited_actions)


def test_browser_session_requires_account_rights_confirmation(client):
    repository = client.app.state.discovery_repository
    search_id = repository.create_search("test", ["crossref"], {})
    candidate = repository.save_candidates(
        search_id,
        [
            {
                "source": DiscoverySource.CROSSREF,
                "external_id": "10.1/account",
                "doi": "10.1/account",
                "title": "Account Access Paper",
                "authors": [],
                "year": 2025,
                "venue": "Journal",
                "abstract": "",
                "landing_url": "https://example.org/paper",
                "pdf_url": None,
                "access_route": AccessRoute.AUTHENTICATED,
                "is_open_access": False,
                "license": None,
                "rights_basis": "publisher_auth_required",
            }
        ],
    )[0]
    response = client.post(
        "/api/discovery/browser-sessions",
        json={
            "candidate_id": candidate.id,
            "account_rights_confirmed": False,
        },
    )
    assert response.status_code == 422
    assert "本人账号" in response.json()["detail"]


def test_authenticated_browser_download_is_verified_and_imported(client):
    repository = client.app.state.discovery_repository
    search_id = repository.create_search("account paper", ["crossref"], {})
    candidate = repository.save_candidates(
        search_id,
        [
            {
                "source": DiscoverySource.CROSSREF,
                "external_id": "account-paper",
                "doi": None,
                "title": "Authenticated Research Paper",
                "authors": [],
                "year": 2025,
                "venue": "Journal",
                "abstract": "",
                "landing_url": "https://example.org/paper",
                "pdf_url": None,
                "access_route": AccessRoute.AUTHENTICATED,
                "is_open_access": False,
                "license": None,
                "rights_basis": "publisher_auth_required",
            }
        ],
    )[0]
    service = client.app.state.browser_automation_service
    session_id = "11111111-1111-1111-1111-111111111111"
    session_dir = service.sessions_dir / session_id
    staging = service.staging_dir / session_id
    session_dir.mkdir(parents=True)
    staging.mkdir(parents=True)
    pdf_path = staging / "paper.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    writer.add_metadata({"/Title": "Authenticated Research Paper"})
    with pdf_path.open("wb") as handle:
        writer.write(handle)
    now = datetime.now(UTC).isoformat()
    state = {
        "id": session_id,
        "candidate_id": candidate.id,
        "status": "download_detected",
        "landing_url": candidate.landing_url,
        "current_url": candidate.landing_url,
        "downloads": [
            {
                "file_name": pdf_path.name,
                "local_path": str(pdf_path),
                "source_url": "https://example.org/download.pdf",
                "size_bytes": pdf_path.stat().st_size,
                "detected_at": now,
            }
        ],
        "error": "",
        "started_at": now,
        "updated_at": now,
    }
    (session_dir / "state.json").write_text(
        json.dumps(state), encoding="utf-8"
    )
    space_id = client.get("/api/spaces").json()[0]["id"]
    response = client.post(
        "/api/discovery/authenticated-imports",
        json={
            "session_id": session_id,
            "candidate_id": candidate.id,
            "space_id": space_id,
            "rights_attested": True,
            "intended_use": "personal_research",
        },
    )
    assert response.status_code == 201
    assert response.json()["status"] == "imported"
    assert response.json()["rights_basis"] == (
        "user_authenticated_subscription_attested"
    )


def test_approved_open_access_pdf_is_hashed_and_imported(
    client, tmp_path: Path, monkeypatch
):
    repository: DiscoveryRepository = (
        client.app.state.discovery_repository
    )
    search_id = repository.create_search("open paper", ["openalex"], {})
    candidate = repository.save_candidates(
        search_id,
        [
            {
                "source": DiscoverySource.OPENALEX,
                "external_id": "W123",
                "doi": "10.1234/open",
                "title": "Open Access Test Paper",
                "authors": ["Ada Researcher"],
                "year": 2025,
                "venue": "Repository",
                "abstract": "",
                "landing_url": "https://papers.example/item",
                "pdf_url": "https://papers.example/item.pdf",
                "access_route": AccessRoute.OPEN_ACCESS,
                "is_open_access": True,
                "license": "cc-by",
                "rights_basis": "openalex_best_oa_location",
            }
        ],
    )[0]
    permission = client.app.state.permission_service.request(
        PermissionRequestCreate(
            action=PermissionAction.DOWNLOAD,
            target=candidate.pdf_url or "",
            reason="测试开放获取下载",
        )
    )
    client.app.state.permission_service.decide(permission.id, True)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=b"%PDF-1.4\nstage4 fixture\n%%EOF",
        )

    class FakeLibrary:
        def import_downloaded_file(self, path: Path, space_id: str):
            assert path.read_bytes().startswith(b"%PDF-")
            assert space_id == "space-1"
            return SimpleNamespace(failed=0)

    class FakeAgentRepository:
        def rebuild_index(self):
            return None

    service = LiteratureDownloadService(
        repository,
        client.app.state.permission_service,
        FakeLibrary(),
        FakeAgentRepository(),
        client.app.state.audit_service,
        tmp_path / "downloads",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(service, "_validate_remote_url", lambda url: None)
    job = service.download_open_access(
        OpenAccessDownloadCreate(
            candidate_id=candidate.id,
            permission_id=permission.id,
            space_id="space-1",
            rights_attested=True,
        )
    )
    assert job.status == DownloadStatus.IMPORTED
    assert len(job.sha256) == 64
    assert Path(job.local_path).exists()


def test_download_rejects_candidate_without_open_access(client):
    repository = client.app.state.discovery_repository
    search_id = repository.create_search("closed", ["crossref"], {})
    candidate = repository.save_candidates(
        search_id,
        [
            {
                "source": DiscoverySource.CROSSREF,
                "external_id": "closed-1",
                "doi": None,
                "title": "Closed Paper",
                "authors": [],
                "year": None,
                "venue": "",
                "abstract": "",
                "landing_url": "https://example.org/closed",
                "pdf_url": None,
                "access_route": AccessRoute.AUTHENTICATED,
                "is_open_access": False,
                "license": None,
                "rights_basis": "publisher_auth_required",
            }
        ],
    )[0]
    service = client.app.state.literature_download_service
    try:
        service.download_open_access(
            OpenAccessDownloadCreate(
                candidate_id=candidate.id,
                permission_id="missing",
                space_id="space",
                rights_attested=True,
            )
        )
    except ValueError as exc:
        assert "开放获取" in str(exc)
    else:
        raise AssertionError("closed candidate must be rejected")
