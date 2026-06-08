"""Tests for the language-aware SERP disambiguation (2026-06).

The pipeline appends `casino <review-word>` to every Google search where
`<review-word>` is the LOCAL-language equivalent of "review" for the
row's target language:

    fr → avis
    de → erfahrungen
    es → reseña
    it → recensione
    pt → análise
    en (and any unlisted language) → review

The original keyword is what reaches `generator.generate(...)`, so TZ
§3.1 (H1 / Meta Title must start with the literal sheet keyword) is
preserved.

These tests stub `search`, `scrape`, `classifier.*` and the sheet/docs
services so they exercise pure pipeline logic, no network.
"""
from __future__ import annotations

import logging

import pytest

import pipeline
from models import GeneratedMeta, RowInput, ScrapedPage, SerpResult, SiteStructure


# --- fixtures --------------------------------------------------------------

@pytest.fixture(autouse=True)
def patch_docs_builder(monkeypatch):
    """Stub the Docs API surface so no real Doc is created."""
    monkeypatch.setattr(
        pipeline.docs_builder, "create_skeleton",
        lambda kw, geo, docs, drive: ("doc-id-x", "https://docs.google.com/x/edit"),
    )
    monkeypatch.setattr(pipeline.docs_builder, "populate", lambda *a, **kw: None)
    monkeypatch.setattr(pipeline.sheets_io, "write_doc_url_early", lambda *a, **kw: None)


def _row(keyword="aviator", geo="FR", lang="fr"):
    return RowInput(
        row_index=2, keyword=keyword, geo=geo, language=lang,
        result="", status="pending",
    )


def _scraped(domain):
    return ScrapedPage(
        url=f"https://{domain}/", domain=domain, html="", text="",
        h1=f"{domain} H1", meta_title=f"{domain} title",
        meta_description="desc", structure=SiteStructure(),
    )


# --- pure suffix lookup ---------------------------------------------------

@pytest.mark.parametrize("lang, expected", [
    ("en", "casino review"),
    ("EN", "casino review"),         # case-insensitive
    ("en-US", "casino review"),      # locale tag normalised to base
    ("fr", "casino avis"),
    ("FR", "casino avis"),
    ("fr-FR", "casino avis"),
    ("fr-CA", "casino avis"),        # French-Canadian still hits "fr"
    ("de", "casino erfahrungen"),
    ("DE", "casino erfahrungen"),
    ("es", "casino reseña"),
    ("it", "casino recensione"),
    ("pt", "casino análise"),
    ("pt-BR", "casino análise"),
    # Unsupported / unknown / empty all fall back to English:
    ("hi", "casino review"),         # Hindi market uses English SEO
    ("ja", "casino review"),
    ("ru", "casino review"),
    ("pl", "casino review"),
    ("xx", "casino review"),
    ("", "casino review"),
    (None, "casino review"),
    ("   ", "casino review"),
])
def test_disambig_suffix_for_language(lang, expected):
    assert pipeline._disambig_suffix(lang) == expected


def test_disambig_table_has_expected_languages():
    """Sanity: the table must contain the 6 measured languages and the
    default must be the English form. Catches an accidental removal."""
    assert pipeline._DEFAULT_DISAMBIG == "casino review"
    for code in ("en", "fr", "de", "es", "it", "pt"):
        assert code in pipeline._DISAMBIG_REVIEW_BY_LANG, f"missing: {code}"


# --- behavioural tests ----------------------------------------------------

def test_french_row_uses_avis_suffix(monkeypatch, caplog):
    serp_calls = []

    def fake_search(query, geo, context):
        serp_calls.append(query)
        return [SerpResult(position=1, url="https://aff.fr/", domain="aff.fr", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.fr"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(
        pipeline.generator, "generate",
        lambda kw, lang, comps, client: GeneratedMeta(
            h1=kw, meta_title=kw.title() + " " * 35, meta_description="d" * 50,
        ),
    )

    pipeline.process_row(
        _row(keyword="aviator", geo="FR", lang="fr"),
        context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert serp_calls == ["aviator casino avis"]


def test_german_row_uses_erfahrungen_suffix(monkeypatch):
    serp_calls = []

    def fake_search(query, geo, context):
        serp_calls.append(query)
        return [SerpResult(position=1, url="https://aff.de/", domain="aff.de", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.de"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(
        pipeline.generator, "generate",
        lambda kw, lang, comps, client: GeneratedMeta(
            h1=kw, meta_title=kw.title() + " " * 35, meta_description="d" * 50,
        ),
    )

    pipeline.process_row(
        _row(keyword="betway", geo="DE", lang="de"),
        context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert serp_calls == ["betway casino erfahrungen"]


@pytest.mark.parametrize("lang, brand, expected_query", [
    ("es", "betway", "betway casino reseña"),
    ("it", "betway", "betway casino recensione"),
    ("pt", "betway", "betway casino análise"),
    ("en", "1win",   "1win casino review"),
    ("hi", "parimatch", "parimatch casino review"),   # Hindi falls back to English
])
def test_other_languages_use_their_localized_suffix(
    monkeypatch, lang, brand, expected_query,
):
    serp_calls = []

    def fake_search(query, geo, context):
        serp_calls.append(query)
        return [SerpResult(position=1, url="https://aff.com/", domain="aff.com", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.com"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(
        pipeline.generator, "generate",
        lambda kw, lang, comps, client: GeneratedMeta(
            h1=kw, meta_title=kw.title() + " " * 35, meta_description="d" * 50,
        ),
    )

    pipeline.process_row(
        _row(keyword=brand, geo="XX", lang=lang),
        context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert serp_calls == [expected_query]


def test_unknown_language_falls_back_to_english_review(monkeypatch):
    """A typo'd or unsupported language code must never crash — falls
    back to `casino review` so the row still produces results."""
    serp_calls = []

    def fake_search(query, geo, context):
        serp_calls.append(query)
        return [SerpResult(position=1, url="https://aff.com/", domain="aff.com", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.com"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(
        pipeline.generator, "generate",
        lambda kw, lang, comps, client: GeneratedMeta(
            h1=kw, meta_title=kw.title() + " " * 35, meta_description="d" * 50,
        ),
    )

    pipeline.process_row(
        _row(keyword="aviator", geo="XX", lang="ja"),
        context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert serp_calls == ["aviator casino review"]


def test_meta_generator_receives_original_keyword_not_disambiguated(monkeypatch):
    """TZ §3.1: H1 / Meta Title must start with the *sheet* keyword. The
    disambig suffix is for Google ONLY — the generator must NOT see it,
    otherwise H1 would land as `aviator casino avis` instead of `aviator`."""
    captured = {}

    def fake_search(query, geo, context):
        return [SerpResult(position=1, url="https://aff.com/", domain="aff.com", title="x")]

    def fake_generate(keyword, language, competitors, client):
        captured["keyword"] = keyword
        captured["language"] = language
        return GeneratedMeta(
            h1=keyword, meta_title=keyword.title() + " " * 35,
            meta_description="d" * 50,
        )

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.com"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(pipeline.generator, "generate", fake_generate)

    pipeline.process_row(
        _row(keyword="aviator", lang="fr"),
        context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert captured["keyword"] == "aviator", (
        f"generator received {captured.get('keyword')!r} — TZ §3.1 violated. "
        f"The disambig suffix MUST stay in the SERP call only."
    )
    assert captured["language"] == "fr"


def test_zero_affiliates_returns_error_no_second_attempt(monkeypatch):
    """One SERP call per row — no retry. (Earlier design tried a fallback
    with bare keyword on 0 affiliates; removed in favour of always-append
    after the user reviewed both options.)"""
    serp_calls = []

    def fake_search(query, geo, context):
        serp_calls.append(query)
        return [SerpResult(position=1, url="https://offtopic.com/", domain="offtopic.com", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("offtopic.com"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (False, "off-topic"),
    )

    res = pipeline.process_row(
        _row(), context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert len(serp_calls) == 1
    assert res.status == "error"
    assert "0 affiliates" in (res.error or "")


def test_serp_blocked_returns_error(monkeypatch):
    """SerpBlocked exception → row marked as error."""
    def fake_search(query, geo, context):
        raise pipeline.SerpBlocked("captcha")

    monkeypatch.setattr(pipeline, "search", fake_search)

    res = pipeline.process_row(
        _row(), context=None, client=None, docs=None, drive=None, sheets_svc=None,
    )
    assert res.status == "error"
    assert "SERP blocked" in (res.error or "")


def test_search_query_in_log_shows_localized_suffix(monkeypatch, caplog):
    """Operator reading run.log should see exactly what was sent to
    Google, including the localized review word."""
    def fake_search(query, geo, context):
        return [SerpResult(position=1, url="https://aff.com/", domain="aff.com", title="x")]

    monkeypatch.setattr(pipeline, "search", fake_search)
    monkeypatch.setattr(pipeline, "scrape", lambda u, c: _scraped("aff.com"))
    monkeypatch.setattr(pipeline.classifier, "pre_check", lambda r: (True, "ok"))
    monkeypatch.setattr(
        pipeline.classifier, "is_affiliate",
        lambda data, r, client: (True, "tokens"),
    )
    monkeypatch.setattr(
        pipeline.generator, "generate",
        lambda kw, lang, comps, client: GeneratedMeta(
            h1=kw, meta_title=kw.title() + " " * 35, meta_description="d" * 50,
        ),
    )

    with caplog.at_level(logging.INFO, logger="pipeline"):
        pipeline.process_row(
            _row(keyword="betway", geo="DE", lang="de"),
            context=None, client=None, docs=None, drive=None, sheets_svc=None,
        )
    assert "betway casino erfahrungen" in caplog.text, (
        f"log should mention the localized query, got: {caplog.text[:500]!r}"
    )


def test_disambig_referenced_in_process_row():
    """Sanity guard: catches a refactor that drops the suffix call from
    process_row (would silently revert to bare-keyword search)."""
    import inspect as _inspect
    src = _inspect.getsource(pipeline.process_row)
    assert "_disambig_suffix" in src, (
        "process_row must reference _disambig_suffix — "
        "otherwise the disambiguation is dead code"
    )
