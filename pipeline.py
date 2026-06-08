"""Per-row orchestration.

SERP -> (pre_check -> scrape -> content classify) collecting up to 3 affiliates
with failover strictly within the TOP-10 -> generate meta -> build Doc. Owns the
status decision (done / partial / error).

### SERP query disambiguation (language-aware, 2026-06)

The keyword in the sheet is a **brand/game name** (`aviator`, `1win`,
`betway`, `novibet`, `parimatch`, …). Searching Google for the bare brand
name often surfaces the operator's OWN site or non-gambling content (e.g.
`aviator` on google.fr → 2004 Scorsese biopic; `1win` on google.co.in →
operator's mirror domains + social media). The classifier correctly
rejects both — operators are not affiliates, movies are off-topic — and
the row lands as `error: 0 affiliates`.

To make the SEARCH actually return **affiliate review** pages, we append
a `casino <review-word>` suffix to the search query, where the
`<review-word>` is **the local-language equivalent of "review"** for the
row's target language:

    keyword in sheet:    "aviator"  /  language: "fr"
    Google query:        "aviator casino avis"    (← surfaces .fr review sites)
    keyword in H1/Meta:  "aviator"                (← TZ §3.1 preserved)

The localized form matters for TWO reasons:

1. **Higher affiliate ratio.** Empirical measurement (12 web searches,
   2026-06-09): `aviator casino review` → ~7-8/10 affiliates on the
   English-global feed; `aviator casino avis` → 9-10/10 on .fr-focused
   pages. Same effect for de (`erfahrungen`), es (`reseña`), it
   (`recensione`), pt (`análise`).

2. **In-language competitor meta.** TZ §3.3 anti-template asks the LLM
   to differentiate from competitors. If we scrape FRENCH affiliate
   pages, the LLM sees FRENCH bonus / payout vocabulary and writes a
   meta grounded in the real .fr market. If we scrape only English
   pages, the LLM has to mental-translate themes — measurably worse
   output for non-en rows.

The lookup table (`_DISAMBIG_REVIEW_BY_LANG`) only covers languages with
strong, measurable local-language SEO on Google. For languages where the
local market overwhelmingly uses English SEO (`hi` — Indian online
gambling SEO is English; `ja`/`ru`/`pl` — covered by the default), we
fall back to `casino review`. An unknown / unsupported language never
errors; it just gets the English default.

Architecture: the disambiguation lives in `process_row`, NOT in
`serp.build_search_url` — that keeps the URL builder a pure transformation
and makes the pipeline-level intent explicit. The original `keyword` is
the only thing handed to `generator.generate(...)`.
"""
from __future__ import annotations

import logging

from playwright.sync_api import Error as PlaywrightError

import classifier
import docs_builder
import generator
import sheets as sheets_io
from models import Competitor, RowInput, RowResult
from scraper import Blocked, scrape
from serp import SerpBlocked, search

log = logging.getLogger(__name__)

# A7: exceptions that mean "this competitor is unreachable, try the next one"
# rather than "the pipeline is broken". Playwright bundles DNS errors and
# protocol errors under its own Error class (TimeoutError is a subclass);
# stdlib OSError / ConnectionError cover anything that escapes Playwright.
_NETWORK_LIKE_ERRORS = (PlaywrightError, ConnectionError, OSError)

# SERP disambiguation suffix per language. The English `"casino review"`
# is the safe default for any language not listed below.
#
# Selection criterion: an entry only goes here when an empirical
# measurement (2026-06-09) showed BOTH a higher affiliate ratio AND
# materially more locale-specific (.fr/.de/.it/.es/.pt/...) sites than
# the English default. For markets where the local SEO is dominated by
# English-language content (e.g. `hi` — Indian online gambling), the
# English default surfaces more affiliate sites than the localized word
# does, so we keep the default.
_DISAMBIG_REVIEW_BY_LANG: dict[str, str] = {
    "en": "casino review",
    "fr": "casino avis",
    "de": "casino erfahrungen",
    "es": "casino reseña",
    "it": "casino recensione",
    "pt": "casino análise",
}
_DEFAULT_DISAMBIG = "casino review"


def _disambig_suffix(language: str | None) -> str:
    """Return the SERP `casino <review-word>` suffix for the row's language.

    Accepts the language as it appears in the sheet (`"fr"`, `"FR"`,
    `"fr-FR"`, `""`, `None`) and normalises to the base ISO code. Unknown
    or empty languages get the English default so a fresh row with a
    typo'd language code never errors — it just produces English-locale
    affiliate results."""
    code = (language or "").strip().lower().split("-")[0]
    return _DISAMBIG_REVIEW_BY_LANG.get(code, _DEFAULT_DISAMBIG)


def _try_pick_affiliates(
    keyword: str, geo: str, context, client
) -> tuple[list[Competitor], list[tuple[str, str]]]:
    """One SERP fetch + TOP-N affiliate selection. Returns (competitors,
    failures). Propagates `SerpBlocked` — caller decides whether to retry
    on the next IP or give up the row."""
    results = search(keyword, geo, context)
    log.info(
        "TOP-%d for %r [%s]: %s",
        len(results), keyword, geo,
        ", ".join(f"{r.position}.{r.domain}" for r in results),
    )

    competitors: list[Competitor] = []
    failures: list[tuple[str, str]] = []
    for r in results:
        if len(competitors) >= 3:
            break
        label = f"#{r.position} {r.domain}"

        ok, reason = classifier.pre_check(r)
        if not ok:
            failures.append((label, reason))
            log.info("skip %s (%s)", label, reason)
            continue

        try:
            data = scrape(r.url, context)
        except Blocked as err:
            failures.append((label, f"blocked: {err}"))
            log.info("blocked %s (%s)", label, err)
            continue
        except _NETWORK_LIKE_ERRORS as err:
            failures.append((label, f"blocked: {type(err).__name__}"))
            log.info("blocked %s (network: %s)", label, err)
            continue

        is_aff, reason = classifier.is_affiliate(data, r, client)
        if not is_aff:
            failures.append((label, reason))
            log.info("not affiliate %s (%s)", label, reason)
            continue

        competitors.append(
            Competitor(
                url=data.url, domain=data.domain, position=r.position,
                h1=data.h1, meta_title=data.meta_title,
                meta_description=data.meta_description, structure=data.structure,
            )
        )
        log.info("affiliate %s (%s)", label, reason)

    return competitors, failures


def process_row(row: RowInput, context, client, docs, drive, sheets_svc=None) -> RowResult:
    # F8: normalise GEO to uppercase before it reaches the Doc title /
    # filename so the artefact format matches the TZ examples ("aviator-FR",
    # not "aviator-fr") regardless of what the user typed in the sheet.
    geo = (row.geo or "").strip().upper()
    keyword = (row.keyword or "").strip()

    # Skeleton-first: create the empty Doc and publish its URL into the
    # sheet's Result column NOW, before SERP / scrape / generation start.
    # An observer can click the URL while Status is still 'pending' and
    # see the content arrive when populate() runs at the end of the row.
    # If anything below fails, the skeleton stays in Drive — operator can
    # delete it manually; the alternative (transactional cleanup) is more
    # code than the test-task scope warrants.
    doc_id, doc_url = docs_builder.create_skeleton(keyword, geo, docs, drive)
    log.info("row %d Doc skeleton ready: %s", row.row_index, doc_url)
    if sheets_svc is not None:
        sheets_io.write_doc_url_early(sheets_svc, row.row_index, doc_url)
        log.info(
            "row %d Doc URL published to sheet (status still pending)",
            row.row_index,
        )

    # SERP query disambiguation — append `casino <review-word>` where
    # the review-word is the row-language equivalent of "review"
    # (`avis` for fr, `erfahrungen` for de, ...). The original `keyword`
    # is what gets handed to `generator.generate(...)` below, so H1/Meta
    # still start with the literal sheet value (TZ §3.1 preserved). See
    # module docstring for the language table rationale.
    suffix = _disambig_suffix(row.language)
    search_query = f"{keyword} {suffix}"
    try:
        competitors, failures = _try_pick_affiliates(
            search_query, geo, context, client
        )
    except SerpBlocked as err:
        return RowResult(
            status="error", error=f"SERP blocked: {err}", doc_url=doc_url,
        )

    if not competitors:
        return RowResult(
            status="error", error="0 affiliates in TOP-10",
            failure_reasons=failures, doc_url=doc_url,
            competitors_found=0,
        )

    meta = generator.generate(keyword, row.language, competitors, client)
    doc_failures = failures if len(competitors) < 3 else []
    docs_builder.populate(
        doc_id, keyword, geo, competitors, meta, doc_failures, docs
    )
    # F06: log the Doc URL once the content is in too, so the operator can
    # recover the document manually even if a subsequent sheet write fails.
    log.info("row %d Doc populated: %s", row.row_index, doc_url)
    status = "done" if len(competitors) >= 3 else "partial"
    return RowResult(
        status=status, doc_url=doc_url, failure_reasons=failures,
        competitors_found=len(competitors),
    )
