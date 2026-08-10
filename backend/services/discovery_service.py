from __future__ import annotations

import html
import re
from typing import Any

import httpx

from backend.repositories.discovery_repository import DiscoveryRepository
from backend.schemas.discovery import (
    AccessRoute,
    DiscoverySearchRequest,
    DiscoverySearchResponse,
    DiscoverySource,
)
from backend.services.audit_service import AuditService


class ScholarlyDiscoveryService:
    def __init__(
        self,
        repository: DiscoveryRepository,
        audit: AuditService,
        *,
        contact_email: str = "",
        openalex_api_key: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        self.repository = repository
        self.audit = audit
        self.contact_email = contact_email
        self.openalex_api_key = openalex_api_key
        self.client = client or httpx.Client(
            timeout=30,
            headers={
                "User-Agent": (
                    "LizhiResearchAgent/0.4 "
                    f"(mailto:{contact_email})"
                    if contact_email
                    else "LizhiResearchAgent/0.4"
                )
            },
        )

    def search(
        self, request: DiscoverySearchRequest
    ) -> DiscoverySearchResponse:
        search_id = self.repository.create_search(
            request.query,
            [source.value for source in request.sources],
            {
                "limit": request.limit,
                "year_from": request.year_from,
                "year_to": request.year_to,
                "require_open_access": request.require_open_access,
            },
        )
        warnings: list[str] = []
        raw: list[dict[str, object]] = []
        for source in request.sources:
            try:
                if source == DiscoverySource.CROSSREF:
                    raw.extend(self._search_crossref(request))
                elif source == DiscoverySource.OPENALEX:
                    if not self.openalex_api_key:
                        warnings.append(
                            "OpenAlex 未配置 API Key，本轮跳过；"
                            "可设置 OPENALEX_API_KEY。"
                        )
                    else:
                        raw.extend(self._search_openalex(request))
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                warnings.append(
                    f"{source.value} 发现失败：{type(exc).__name__}"
                )
        candidates = self._deduplicate(raw)
        if request.require_open_access:
            candidates = [
                item for item in candidates if item["is_open_access"]
            ]
        saved = self.repository.save_candidates(
            search_id, candidates[: request.limit]
        )
        self.repository.update_search_warnings(search_id, warnings)
        self.audit.record(
            "scholarly_discovery",
            "completed",
            {
                "search_id": search_id,
                "sources": [item.value for item in request.sources],
                "candidates": len(saved),
                "warnings": len(warnings),
            },
        )
        return DiscoverySearchResponse(
            search_id=search_id,
            query=request.query,
            candidates=saved,
            warnings=warnings,
        )

    def _search_crossref(
        self, request: DiscoverySearchRequest
    ) -> list[dict[str, object]]:
        params: dict[str, str | int] = {
            "query.bibliographic": request.query,
            "rows": min(request.limit * 2, 50),
        }
        filters: list[str] = []
        if request.year_from:
            filters.append(
                f"from-pub-date:{request.year_from}-01-01"
            )
        if request.year_to:
            filters.append(f"until-pub-date:{request.year_to}-12-31")
        if filters:
            params["filter"] = ",".join(filters)
        if self.contact_email:
            params["mailto"] = self.contact_email
        response = self.client.get(
            "https://api.crossref.org/works", params=params
        )
        response.raise_for_status()
        items = response.json().get("message", {}).get("items", [])
        output: list[dict[str, object]] = []
        for item in items:
            title = self._first(item.get("title"))
            if not title:
                continue
            doi = self._normalize_doi(item.get("DOI"))
            item_type = str(item.get("type", ""))
            allowed_types = {
                "",
                "journal-article",
                "posted-content",
                "proceedings-article",
                "book-chapter",
                "dissertation",
                "report",
            }
            lowered_title = title.casefold()
            lowered_doi = (doi or "").casefold()
            if (
                item_type not in allowed_types
                or lowered_title.startswith("review for ")
                or lowered_title.startswith("decision letter")
                or "/review" in lowered_doi
                or "/decision" in lowered_doi
            ):
                continue
            authors = [
                " ".join(
                    part
                    for part in (
                        author.get("given", ""),
                        author.get("family", ""),
                    )
                    if part
                )
                for author in item.get("author", [])
            ]
            output.append(
                {
                    "source": DiscoverySource.CROSSREF,
                    "external_id": doi or item.get("URL", title),
                    "doi": doi,
                    "title": html.unescape(title),
                    "authors": [name for name in authors if name],
                    "year": self._crossref_year(item),
                    "venue": self._first(item.get("container-title")),
                    "abstract": self._clean_markup(
                        item.get("abstract", "")
                    ),
                    "landing_url": item.get("URL", "")
                    or (f"https://doi.org/{doi}" if doi else ""),
                    "pdf_url": None,
                    "access_route": AccessRoute.METADATA_ONLY,
                    "is_open_access": False,
                    "license": None,
                    "rights_basis": "crossref_metadata_only",
                }
            )
        return output

    def _search_openalex(
        self, request: DiscoverySearchRequest
    ) -> list[dict[str, object]]:
        params: dict[str, str | int] = {
            "search": request.query,
            "per-page": min(request.limit * 2, 50),
            "api_key": self.openalex_api_key,
        }
        filters: list[str] = []
        if request.year_from:
            filters.append(
                f"from_publication_date:{request.year_from}-01-01"
            )
        if request.year_to:
            filters.append(
                f"to_publication_date:{request.year_to}-12-31"
            )
        if request.require_open_access:
            filters.append("is_oa:true")
        if filters:
            params["filter"] = ",".join(filters)
        response = self.client.get(
            "https://api.openalex.org/works", params=params
        )
        response.raise_for_status()
        output: list[dict[str, object]] = []
        for item in response.json().get("results", []):
            title = item.get("display_name") or item.get("title") or ""
            if not title:
                continue
            best = item.get("best_oa_location") or {}
            open_access = item.get("open_access") or {}
            pdf_url = best.get("pdf_url")
            is_oa = bool(open_access.get("is_oa") and pdf_url)
            doi = self._normalize_doi(item.get("doi"))
            primary = item.get("primary_location") or {}
            source = primary.get("source") or {}
            output.append(
                {
                    "source": DiscoverySource.OPENALEX,
                    "external_id": item.get("id", doi or title),
                    "doi": doi,
                    "title": html.unescape(title),
                    "authors": [
                        entry.get("author", {}).get("display_name", "")
                        for entry in item.get("authorships", [])
                        if entry.get("author", {}).get("display_name")
                    ],
                    "year": item.get("publication_year"),
                    "venue": source.get("display_name", ""),
                    "abstract": self._openalex_abstract(
                        item.get("abstract_inverted_index")
                    ),
                    "landing_url": (
                        best.get("landing_page_url")
                        or primary.get("landing_page_url")
                        or (f"https://doi.org/{doi}" if doi else "")
                    ),
                    "pdf_url": pdf_url if is_oa else None,
                    "access_route": (
                        AccessRoute.OPEN_ACCESS
                        if is_oa
                        else AccessRoute.AUTHENTICATED
                    ),
                    "is_open_access": is_oa,
                    "license": best.get("license"),
                    "rights_basis": (
                        "openalex_best_oa_location"
                        if is_oa
                        else "publisher_or_repository_auth_required"
                    ),
                }
            )
        return output

    @staticmethod
    def _deduplicate(
        items: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        selected: dict[str, dict[str, object]] = {}
        for item in items:
            key = str(item.get("doi") or "").casefold()
            if not key:
                key = re.sub(
                    r"\W+", "", str(item.get("title", "")).casefold()
                )
            current = selected.get(key)
            if current is None or (
                bool(item.get("is_open_access"))
                and not bool(current.get("is_open_access"))
            ):
                selected[key] = item
        return sorted(
            selected.values(),
            key=lambda item: (
                bool(item.get("is_open_access")),
                item.get("year") or 0,
            ),
            reverse=True,
        )

    @staticmethod
    def _first(value: Any) -> str:
        if isinstance(value, list) and value:
            return str(value[0])
        return str(value or "")

    @staticmethod
    def _normalize_doi(value: Any) -> str | None:
        if not value:
            return None
        doi = str(value).strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
        return doi.lower() or None

    @staticmethod
    def _crossref_year(item: dict[str, Any]) -> int | None:
        for key in ("published-print", "published-online", "issued"):
            parts = item.get(key, {}).get("date-parts", [])
            if parts and parts[0]:
                return int(parts[0][0])
        return None

    @staticmethod
    def _clean_markup(value: Any) -> str:
        text = re.sub(r"<[^>]+>", " ", str(value or ""))
        return re.sub(r"\s+", " ", html.unescape(text)).strip()

    @staticmethod
    def _openalex_abstract(
        inverted: dict[str, list[int]] | None,
    ) -> str:
        if not inverted:
            return ""
        positions = [
            (position, word)
            for word, indexes in inverted.items()
            for position in indexes
        ]
        return " ".join(word for _, word in sorted(positions))
