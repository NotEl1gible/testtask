"""Typed data carriers passed between pipeline stages."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RowInput:
    row_index: int          # 1-based sheet row number (header is row 1)
    keyword: str
    geo: str
    language: str
    result: str
    status: str


@dataclass
class SerpResult:
    position: int           # 1-based rank within the organic top-10
    url: str
    domain: str
    title: str              # SERP snippet title


@dataclass
class SiteStructure:
    headings: list[tuple[int, str]] = field(default_factory=list)  # (level, text)
    nav: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    sitemap_urls: list[str] = field(default_factory=list)
    schema_types: list[str] = field(default_factory=list)


@dataclass
class ScrapedPage:
    """Rich output of scraper.scrape — includes text for content classification."""
    url: str
    domain: str
    html: str
    text: str
    h1: str
    meta_title: str
    meta_description: str
    structure: SiteStructure


@dataclass
class Competitor:
    """A confirmed affiliate competitor, ready for the Doc report."""
    url: str
    domain: str
    position: int
    h1: str
    meta_title: str
    meta_description: str
    structure: SiteStructure


@dataclass
class GeneratedMeta:
    h1: str
    meta_title: str
    meta_description: str


@dataclass
class RowResult:
    status: str                       # "done" | "partial" | "error"
    doc_url: str | None = None
    error: str | None = None
    # (label, reason) for slots that could not be filled within the top-10.
    failure_reasons: list[tuple[str, str]] = field(default_factory=list)
    # How many affiliate slots actually got filled (0-3). Used by the sheet
    # writer to render "partial (1/3)" / "partial (2/3)" so an operator can
    # see at a glance how far the row got without opening run.log.
    competitors_found: int = 0
