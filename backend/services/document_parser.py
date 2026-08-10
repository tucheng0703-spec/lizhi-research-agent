from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from pypdf import PdfReader


DOI_PATTERN = re.compile(r"10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
YEAR_PATTERN = re.compile(r"\b(19\d{2}|20\d{2})\b")
SOURCE_SUFFIX_PATTERN = re.compile(
    r"\s*[\(\[]?(科研通-ablesci\.com|ablesci\.com|researchgate)[\)\]]?\s*$",
    re.IGNORECASE,
)
GENERIC_TITLES = {
    "untitled",
    "microsoft word",
    "document",
    "article",
    "april-june",
    "pdf",
}
MIME_TYPES = {
    ".pdf": "application/pdf",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".caj": "application/x-caj",
}


@dataclass(slots=True)
class ParsedDocument:
    title: str
    normalized_title: str
    authors: list[str]
    year: int | None
    doi: str | None
    abstract: str
    journal: str
    language: str
    sources: dict[str, str]
    pages: list[tuple[int, str]]


class DocumentParser:
    supported_extensions = {".pdf", ".md", ".txt", ".html", ".htm"}
    known_extensions = supported_extensions | {".caj"}

    def parse(self, path: Path) -> ParsedDocument:
        extension = path.suffix.lower()
        if extension == ".pdf":
            return self._parse_pdf(path)
        if extension in {".md", ".txt"}:
            return self._parse_text(path)
        if extension in {".html", ".htm"}:
            return self._parse_html(path)
        raise UnsupportedDocumentError(f"暂不支持 {extension or '无扩展名'} 文件")

    def _parse_pdf(self, path: Path) -> ParsedDocument:
        reader = PdfReader(str(path), strict=False)
        metadata = reader.metadata or {}
        pages: list[tuple[int, str]] = []
        page_errors = 0
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
                page_errors += 1
            pages.append((number, self._normalize_text(text)))

        combined_head = "\n".join(text for _, text in pages[:5])
        title, title_source = self._choose_title(
            path.stem,
            str(metadata.get("/Title") or ""),
            combined_head,
        )
        author_raw = str(metadata.get("/Author") or "").strip()
        metadata_authors = self._split_authors(author_raw)
        page_authors = self._extract_first_page_authors(
            pages[0][1] if pages else "",
            title,
        )
        authors = (
            page_authors
            if len(page_authors) > len(metadata_authors)
            else metadata_authors
        )
        doi = self._extract_doi(
            "\n".join(
                [
                    str(metadata.get("/Subject") or ""),
                    str(metadata.get("/Keywords") or ""),
                    combined_head,
                ]
            )
        )
        year = self._extract_year(
            "\n".join(
                [
                    str(metadata.get("/CreationDate") or ""),
                    combined_head[:6000],
                    path.name,
                ]
            )
        )
        abstract = self._extract_abstract(combined_head)
        journal = self._infer_journal(combined_head)
        sources = {
            "title": title_source,
            "authors": (
                "first_page_author_block"
                if authors == page_authors and page_authors
                else "pdf_metadata" if authors else "unavailable"
            ),
            "doi": "first_five_pages" if doi else "unavailable",
            "year": "first_five_pages_or_metadata" if year else "unavailable",
            "abstract": "first_five_pages" if abstract else "unavailable",
        }
        if page_errors:
            sources["page_text_warning"] = f"{page_errors}_page_extraction_errors"
        return ParsedDocument(
            title=title,
            normalized_title=self.normalize_title(title),
            authors=authors,
            year=year,
            doi=doi,
            abstract=abstract,
            journal=journal,
            language=self._detect_language(combined_head),
            sources=sources,
            pages=pages,
        )

    def _parse_text(self, path: Path) -> ParsedDocument:
        text = self._read_text(path)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        title = ""
        title_source = "filename"
        if path.suffix.lower() == ".md":
            heading = next(
                (line.lstrip("#").strip() for line in lines if line.startswith("#")),
                "",
            )
            if heading:
                title = heading
                title_source = "markdown_heading"
        if not title:
            title = self.clean_filename(path.stem)
        doi = self._extract_doi(text[:20000])
        year = self._extract_year(text[:10000] + " " + path.name)
        return ParsedDocument(
            title=title,
            normalized_title=self.normalize_title(title),
            authors=[],
            year=year,
            doi=doi,
            abstract=self._extract_abstract(text[:20000]),
            journal="",
            language=self._detect_language(text[:10000]),
            sources={
                "title": title_source,
                "authors": "unavailable",
                "doi": "document_text" if doi else "unavailable",
                "year": "document_text_or_filename" if year else "unavailable",
                "abstract": "document_text",
            },
            pages=[(1, self._normalize_text(text))],
        )

    def _parse_html(self, path: Path) -> ParsedDocument:
        raw = self._read_text(path)
        parser = _VisibleTextParser()
        parser.feed(raw)
        text = self._normalize_text(html.unescape(parser.text))
        title = parser.title.strip() or self.clean_filename(path.stem)
        title_source = "html_title" if parser.title.strip() else "filename"
        doi = self._extract_doi(text[:20000])
        year = self._extract_year(text[:10000] + " " + path.name)
        return ParsedDocument(
            title=title,
            normalized_title=self.normalize_title(title),
            authors=[],
            year=year,
            doi=doi,
            abstract=self._extract_abstract(text[:20000]),
            journal="",
            language=self._detect_language(text[:10000]),
            sources={
                "title": title_source,
                "authors": "unavailable",
                "doi": "html_text" if doi else "unavailable",
                "year": "html_text_or_filename" if year else "unavailable",
                "abstract": "html_text",
            },
            pages=[(1, text)],
        )

    @staticmethod
    def mime_type(path: Path) -> str:
        return MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")

    @staticmethod
    def clean_filename(stem: str) -> str:
        cleaned = SOURCE_SUFFIX_PATTERN.sub("", stem).strip(" ._-")
        cleaned = re.sub(r"[_-]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned)
        return cleaned or stem

    @staticmethod
    def normalize_title(title: str) -> str:
        title = SOURCE_SUFFIX_PATTERN.sub("", title)
        return re.sub(r"[\W_]+", "", title, flags=re.UNICODE).lower()

    def _choose_title(
        self, filename_stem: str, metadata_title: str, first_pages: str
    ) -> tuple[str, str]:
        filename = self.clean_filename(filename_stem)
        metadata = self._clean_candidate_title(metadata_title)
        inferred = self._infer_first_page_title(first_pages)
        filename_is_generic = bool(re.fullmatch(r"[\d._-]+", filename_stem))

        if filename_is_generic and inferred:
            return inferred, "first_page"
        if metadata and len(metadata) >= 12:
            return metadata, "pdf_metadata"
        if filename and not filename_is_generic:
            return filename, "filename"
        if inferred:
            return inferred, "first_page"
        return filename or "未命名文献", "filename"

    @staticmethod
    def _clean_candidate_title(value: str) -> str:
        value = DocumentParser._safe_unicode(value)
        cleaned = re.sub(r"\s+", " ", value).strip()
        lower = cleaned.lower()
        if not cleaned or lower in GENERIC_TITLES:
            return ""
        if any(lower.startswith(prefix) for prefix in ("microsoft word", "untitled")):
            return ""
        return cleaned[:600]

    @staticmethod
    def _infer_first_page_title(text: str) -> str:
        lines = [
            re.sub(r"\s+", " ", line).strip()
            for line in text.splitlines()
            if line.strip()
        ]
        ignored = (
            "contents lists available",
            "journal homepage",
            "http://",
            "https://",
            "doi:",
            "abstract",
            "摘要",
            "article",
        )
        for line in lines[:35]:
            lower = line.lower()
            if any(lower.startswith(prefix) for prefix in ignored):
                continue
            if DOI_PATTERN.search(line):
                continue
            if 18 <= len(line) <= 260 and len(line.split()) >= 3:
                return line
        return ""

    @staticmethod
    def _split_authors(value: str) -> list[str]:
        if not value or value.upper() in {"CNKI", "ADMIN", "COMPUTER-1"}:
            return []
        parts = re.split(r"\s*(?:;|,|\band\b)\s*", value)
        return [part for part in parts if 2 <= len(part) <= 120][:30]

    @staticmethod
    def _extract_first_page_authors(
        text: str,
        title: str,
    ) -> list[str]:
        """Extract an English author block located below the article title."""
        lines = [
            re.sub(r"\s+", " ", line).strip()
            for line in text.splitlines()
            if line.strip()
        ]
        title_terms = {
            term.casefold()
            for term in re.findall(r"[A-Za-z]{4,}", title)
        }
        if not title_terms:
            return []
        title_index = -1
        best_overlap = 0
        for index, line in enumerate(lines[:45]):
            overlap = len(
                title_terms
                & {
                    term.casefold()
                    for term in re.findall(r"[A-Za-z]{4,}", line)
                }
            )
            if overlap > best_overlap:
                title_index = index
                best_overlap = overlap
        if title_index < 0 or best_overlap < 2:
            return []

        name_pattern = re.compile(
            r"^[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’.-]+"
            r"(?:\s+[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’.-]+){1,3}$"
        )
        excluded = {
            "available", "article", "contents", "information", "management",
            "journal", "online", "community", "performance", "university",
            "school", "college", "department", "institute", "abstract",
            "keywords", "elsevier", "received", "accepted",
        }
        authors: list[str] = []
        for raw_line in lines[title_index + 1 : title_index + 30]:
            lower = raw_line.casefold()
            if any(
                marker in lower
                for marker in (
                    "school of", "college of", "department of",
                    "university", "institute for", "article info",
                    "abstract", "keywords",
                )
            ):
                break
            candidate = re.sub(
                r"\s*,\s*\*$",
                "",
                raw_line,
            ).strip(" ,;*")
            words = {
                word.casefold()
                for word in re.findall(r"[A-Za-z]+", candidate)
            }
            if (
                name_pattern.fullmatch(candidate)
                and not words.intersection(excluded)
                and candidate not in authors
            ):
                authors.append(candidate)
        return authors[:30]

    @staticmethod
    def _extract_doi(text: str) -> str | None:
        match = DOI_PATTERN.search(text)
        if not match:
            return None
        return match.group(0).rstrip(".,;)]}").lower()

    @staticmethod
    def _extract_year(text: str) -> int | None:
        years = [int(value) for value in YEAR_PATTERN.findall(text)]
        plausible = [year for year in years if 1900 <= year <= 2100]
        return plausible[0] if plausible else None

    @staticmethod
    def _extract_abstract(text: str) -> str:
        patterns = [
            r"(?:^|\n)\s*abstract\s*[:：]?\s*(.{120,3000}?)(?=\n\s*(?:keywords?|introduction|1[\.\s]))",
            r"(?:^|\n)\s*摘要\s*[:：]?\s*(.{80,2500}?)(?=\n\s*(?:关键词|关键字|一、|1[\.\s]))",
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
            if match:
                return re.sub(r"\s+", " ", match.group(1)).strip()[:3000]
        return ""

    @staticmethod
    def _infer_journal(text: str) -> str:
        lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
        for line in lines[:20]:
            lower = line.lower()
            if "journal" in lower and 8 <= len(line) <= 180:
                return line[:240]
            if "管理世界" in line:
                return "管理世界"
        return ""

    @staticmethod
    def _detect_language(text: str) -> str:
        sample = text[:10000]
        letters = [character for character in sample if character.isalpha()]
        if not letters:
            return "unknown"
        cjk = sum("\u4e00" <= character <= "\u9fff" for character in letters)
        return "zh" if cjk / len(letters) >= 0.2 else "en"

    @staticmethod
    def _normalize_text(text: str) -> str:
        text = DocumentParser._safe_unicode(text)
        text = text.replace("\x00", "")
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{4,}", "\n\n\n", text)
        return text.strip()

    @staticmethod
    def _safe_unicode(text: str) -> str:
        return re.sub(r"[\ud800-\udfff]", "\ufffd", text)

    @staticmethod
    def _read_text(path: Path) -> str:
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return path.read_text(encoding=encoding)
            except UnicodeDecodeError:
                continue
        return path.read_text(encoding="utf-8", errors="replace")


class UnsupportedDocumentError(ValueError):
    pass


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._title_chunks: list[str] = []
        self._hidden_depth = 0
        self._in_title = False

    @property
    def text(self) -> str:
        return "\n".join(self._chunks)

    @property
    def title(self) -> str:
        return " ".join(self._title_chunks)

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag in {"script", "style", "noscript"}:
            self._hidden_depth += 1
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._hidden_depth:
            self._hidden_depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._hidden_depth:
            return
        stripped = data.strip()
        if stripped:
            self._chunks.append(stripped)
            if self._in_title:
                self._title_chunks.append(stripped)
