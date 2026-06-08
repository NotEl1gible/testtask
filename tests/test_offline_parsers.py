"""Offline tests for the brittle parsers and the Docs request builder.

These never hit the network: SERP HTML parsing, page meta/schema extraction, and
a self-consistency check of the Docs API index math.
"""
import docs_builder
import scraper
import serp
from bs4 import BeautifulSoup
from models import Competitor, GeneratedMeta, SiteStructure


def test_parse_organic_cleans_dedupes_and_excludes_google():
    html = """
    <html><body>
      <div><a href="/url?q=https://affiliate1.com/best&sa=U"><h3>Best Casinos</h3></a></div>
      <div><a href="https://affiliate2.com/review"><h3>Casino Reviews</h3></a></div>
      <div><a href="https://support.google.com/foo"><h3>Google Help</h3></a></div>
      <div><a href="https://affiliate1.com/other"><h3>Duplicate domain</h3></a></div>
    </body></html>
    """
    results = serp.parse_organic(html)
    assert [r.domain for r in results] == ["affiliate1.com", "affiliate2.com"]
    assert results[0].url == "https://affiliate1.com/best"
    assert results[0].position == 1 and results[1].position == 2


def test_extract_meta():
    html = """
    <html><head><title>My Title</title>
    <meta name="description" content="My Desc"></head>
    <body><h1>My H1</h1></body></html>
    """
    h1, title, desc = scraper._extract_meta(BeautifulSoup(html, "lxml"))
    assert (h1, title, desc) == ("My H1", "My Title", "My Desc")


def test_extract_meta_falls_back_to_og_description():
    html = '<html><head><meta property="og:description" content="OG"></head><body></body></html>'
    _, _, desc = scraper._extract_meta(BeautifulSoup(html, "lxml"))
    assert desc == "OG"


def test_extract_schema_types_nested():
    html = """
    <script type="application/ld+json">
    {"@type":"Casino","name":"x","review":{"@type":"Review"}}
    </script>
    """
    types = scraper._extract_schema_types(BeautifulSoup(html, "lxml"))
    assert "Casino" in types and "Review" in types


def test_extract_nav_and_sections():
    html = """
    <nav><a href="/">Home</a><a href="/casinos">Casinos</a></nav>
    <section aria-label="Intro">...</section>
    """
    soup = BeautifulSoup(html, "lxml")
    assert scraper._extract_nav(soup) == ["Home", "Casinos"]
    assert scraper._extract_sections(soup) == ["Intro"]


def test_docs_build_requests_have_consistent_indices():
    comp = Competitor(
        url="https://a.com/x", domain="a.com", position=1,
        h1="H", meta_title="T", meta_description="D",
        structure=SiteStructure(
            headings=[(1, "Top"), (2, "Sub")], nav=["Home", "Casinos"],
            sections=["Intro"], sitemap_urls=["https://a.com/1", "https://a.com/2"],
            schema_types=["Casino"],
        ),
    )
    meta = GeneratedMeta(h1="kw h1", meta_title="Kw Title", meta_description="Kw desc.")
    reqs = docs_builder._build_requests(
        "kw", "FR", [comp], meta, [("#2 b.com", "blocked: HTTP 403")]
    )
    assert reqs and "insertText" in reqs[0]
    assert reqs[0]["insertText"]["location"]["index"] == 1

    cur = 1
    for req in reqs:
        if "insertText" in req:
            assert req["insertText"]["location"]["index"] == cur
            cur += docs_builder._utf16_len(req["insertText"]["text"])
        else:
            key = "updateParagraphStyle" if "updateParagraphStyle" in req else "updateTextStyle"
            rng = req[key]["range"]
            assert 1 <= rng["startIndex"] < rng["endIndex"] <= cur


def test_utf16_len_counts_emoji_as_two():
    # Single emoji: Python sees 1 codepoint, Docs API sees 2 UTF-16 units.
    assert docs_builder._utf16_len("🎰") == 2
    assert docs_builder._utf16_len("a") == 1
    assert docs_builder._utf16_len("aa🎰") == 4
    assert docs_builder._utf16_len("") == 0


def test_docs_build_requests_indices_correct_with_emoji_in_competitor_h1():
    # Emoji in competitor H1 used to silently shift every subsequent
    # index by 1 per emoji. After DOCS-001 the cursor advances by UTF-16
    # units, matching what the Docs API computes server-side.
    comp = Competitor(
        url="https://a.com/x", domain="a.com", position=1,
        h1="🎰 Casino Top", meta_title="T", meta_description="D",
        structure=SiteStructure(
            headings=[(1, "Top")], nav=[], sections=[],
            sitemap_urls=[], schema_types=[],
        ),
    )
    meta = GeneratedMeta(h1="kw h1", meta_title="Kw Title", meta_description="Kw desc.")
    reqs = docs_builder._build_requests("kw", "FR", [comp], meta, [])

    cur = 1
    for req in reqs:
        if "insertText" in req:
            assert req["insertText"]["location"]["index"] == cur
            cur += docs_builder._utf16_len(req["insertText"]["text"])
        else:
            key = "updateParagraphStyle" if "updateParagraphStyle" in req else "updateTextStyle"
            rng = req[key]["range"]
            assert 1 <= rng["startIndex"] < rng["endIndex"] <= cur
