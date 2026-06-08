"""Affiliate-vs-operator classification.

Two phases, matching the chosen strategy "heuristic -> scrape candidate ->
content filter -> LLM for the ambiguous":

  * pre_check(serp)            cheap URL/domain/title gate (hard-excludes)
  * is_affiliate(scraped, ...) content-level decision, the LLM as tiebreaker
    (Gemini or Claude, whichever `AI_PROVIDER` selects via llm.py)

`_domain_signals` is pure (no I/O) and is the main unit-test target.
"""
from __future__ import annotations

import json
import re

from config import (
    AFFILIATE_LINK_MARKERS,
    AFFILIATE_TOKENS,
    AFFILIATE_TOKENS_STRONG,
    AFFILIATE_TOKENS_WEAK,
    CASINO_RELEVANCE_TOKENS,
    EXCLUDE_DOMAINS,
    EXCLUDE_TOKENS,
    OPERATOR_TOKENS,
    OPERATOR_URL_PATTERNS,
)
from models import ScrapedPage, SerpResult

_LISTICLE_WORDS = (
    "review", "reviews", "best", "top", "comparison", "ranking",
    "comparatif", "classement", "mejores", "migliori", "melhores", "vergleich",
    # Multi-language expansion (Action F7 follow-up): listicle markers in
    # the same languages the operator-tokens cover, so we can detect "10
    # migliori" / "Top Bewertungen" / "comparativa mejores" too.
    "recensione", "recensioni", "classifica", "confronto",
    "bewertung", "bewertungen", "test", "testbericht",
    "avis", "comparatif", "comparatifs", "meilleurs",
    "opiniones", "reseñas", "ranking",
    "melhores", "análise", "avaliação",
    "beste", "besten",
)


def _words(*parts: str) -> set[str]:
    """Lowercased word set (letters incl. accents) drawn from the given strings."""
    hay = " ".join(p or "" for p in parts).lower()
    return set(re.findall(r"[a-zà-ÿ]+", hay))


def _domain_signals(domain: str, url: str, title: str = "") -> dict:
    d = (domain or "").lower()
    u = (url or "").lower()
    words = _words(url, title)
    return {
        "excluded": any(x in d for x in EXCLUDE_DOMAINS) or any(x in u for x in EXCLUDE_TOKENS),
        "affiliate_token": any(tok in words for tok in AFFILIATE_TOKENS),
    }


def pre_check(serp: SerpResult) -> tuple[bool, str]:
    """Cheap gate before scraping. Hard-excludes obvious non-competitors; lets
    everything else through to be confirmed by content."""
    sig = _domain_signals(serp.domain, serp.url, serp.title)
    if sig["excluded"]:
        return False, "excluded (wiki/news/forum/social/store/regulator)"
    return True, "candidate"


_CASINO_TOKEN_RE = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in CASINO_RELEVANCE_TOKENS) + r")\b",
    re.IGNORECASE,
)
# A single ambiguous hit ("bonus" on a DVD page, "slot" as a time slot,
# "poker face" in a film review) used to trip the gate. We now require at
# least this many *distinct* casino tokens. Real casino reviews use
# vocabulary densely (casino + bonus + slots + roulette ...); movie /
# news pages almost never field two such words together.
_CASINO_TOKEN_MIN_DISTINCT = 2


def _is_casino_relevant(scraped: ScrapedPage) -> bool:
    """Does the scraped page actually look like a casino review?

    TZ §2.2 requires affiliates to be CASINO reviews. Without this gate the
    heuristic picks up movie-review or news pages whose tracking URLs hit
    affiliate-marker patterns (e.g. AlloCiné, SFR Actus, Telerama on the
    keyword "aviator"). We word-boundary-match a multilingual casino vocab
    against the scraped text + H1 + meta_title + meta_description and
    require at least `_CASINO_TOKEN_MIN_DISTINCT` *distinct* tokens — one
    accidental "bonus DVD" mention no longer counts."""
    blob = " ".join(
        s for s in (
            scraped.text or "",
            scraped.h1 or "",
            scraped.meta_title or "",
            scraped.meta_description or "",
        )
    )
    distinct = {m.group(1).lower() for m in _CASINO_TOKEN_RE.finditer(blob)}
    return len(distinct) >= _CASINO_TOKEN_MIN_DISTINCT


def _has_operator_url_pattern(url: str) -> bool:
    """Strong operator signal: URL path contains login/register/cashier/etc.

    These are funnel paths a review site never owns — only the operator
    itself routes users to /login, /cashier, /deposit (B2/B6 fix)."""
    u = (url or "").lower()
    return any(pat in u for pat in OPERATOR_URL_PATTERNS)


def _structural_review_signal(scraped: ScrapedPage, serp: SerpResult,
                              outbound_aff_links: int, listicle: bool) -> tuple[bool, str]:
    """Independent check: does the page show STRUCTURAL evidence of being a
    review/comparison site? (Action #1 — purity gate for LLM verdicts.)

    A real affiliate has at least one of:
    - `listicle == True` (URL/title contains "review", "best", "ranking",
      "comparatif", "migliori" or other multi-lingual listicle markers);
    - >=3 outbound affiliate-link markers (review sites link out to operators);
    - a STRONG affiliate token (`review`, `avis`, `comparatif`, `recensione`,
      `vergleich`, `análise`) in the meta_title / H1 / SERP title.

    Without any of these, a page that the LLM labels "affiliate" is most
    likely an operator homepage with marketing copy, a sports-news article,
    or a research page that uses casino vocabulary in another context."""
    if listicle:
        return True, "listicle"
    if outbound_aff_links >= 3:
        return True, f"outbound={outbound_aff_links}"
    # Word-boundary match for strong tokens in titles/H1 — these phrases
    # describe review content explicitly and almost never appear as ambient
    # marketing copy on an operator page.
    blob = " ".join([
        (scraped.h1 or "").lower(),
        (scraped.meta_title or "").lower(),
        (serp.title or "").lower(),
    ])
    for tok in AFFILIATE_TOKENS_STRONG:
        if re.search(r"\b" + re.escape(tok) + r"\b", blob):
            return True, f"strong-token:{tok}"
    return False, "no review structure"


def is_affiliate(scraped: ScrapedPage, serp: SerpResult, client=None) -> tuple[bool, str]:
    """Content-level decision. Returns (is_affiliate, reason).

    Pipeline:
      1. Off-topic gate (no casino vocab → reject).
      2. Operator URL/funnel pattern (login/cashier/deposit → reject).
      3. Fast-path heuristic for very-confident wins on either side.
      4. LLM 4-category classification (affiliate / operator / news / other).
      5. **Structural purity verification** of any LLM "affiliate" verdict —
         the LLM must agree with at least one of: listicle URL, >=3 outbound
         affiliate markers, or a STRONG review-token in title/H1 (Action #1).

    Without step 5 the LLM was accepting `ephpp.ca` (health research),
    `livescore.com` (live scores), `transfermarkt.com` (football stats),
    `esportsinsider.com` (esports news) and `augsburger-allgemeine.de`
    (German tabloid) as "affiliate" — verified by the ultrareview report."""
    # Off-topic gate first: pages with no casino vocabulary at all cannot
    # be casino reviews no matter what tracking markers their HTML has.
    if not _is_casino_relevant(scraped):
        return False, "off-topic (page is not about casinos)"

    text = (scraped.text or "").lower()
    html = (scraped.html or "").lower()
    words = _words(serp.url, serp.title, scraped.h1, scraped.meta_title)

    # STRONG/WEAK affiliate scoring (Action F7): strong tokens count double.
    strong_hits = sum(1 for tok in AFFILIATE_TOKENS_STRONG if tok in words)
    weak_hits = sum(1 for tok in AFFILIATE_TOKENS_WEAK if tok in words)
    outbound_aff_links = sum(html.count(m) for m in AFFILIATE_LINK_MARKERS)
    operator_hits = sum(1 for tok in OPERATOR_TOKENS if tok in text)
    listicle = any(w in words for w in _LISTICLE_WORDS)
    op_url = _has_operator_url_pattern(serp.url)

    # Outbound threshold raised from 3 to 6 (B4): newspapers routinely have
    # 3-5 tracked outbound links. Strong tokens count for 2 each (weighting
    # `review`/`avis`/`comparatif` above generic `best`/`top`/`bonus`).
    aff_score = (
        strong_hits * 2
        + weak_hits
        + (2 if outbound_aff_links >= 6 else 0)
        + (2 if listicle else 0)
    )
    op_score = operator_hits + (3 if op_url else 0)  # URL pattern decisive

    # Fast-path strong operators — short-circuit before paying for an LLM call.
    if op_url and operator_hits >= 2:
        return False, f"operator (URL pattern + tokens, op={op_score})"

    # LLM-primary path: when a client is available, route every non-trivial
    # case through the 4-category prompt. Only skip the LLM for cases the
    # heuristic is extremely confident about.
    if client is not None:
        # Cheap-and-confident affiliate fast path. Tightened (Action #1):
        # now also requires outbound_aff_links >= 5 — operator homepages
        # with promo copy can trip aff_score >= 5 + listicle, but they
        # don't link OUT to other casinos like review sites do.
        if (
            aff_score >= 5
            and op_score <= 1
            and not op_url
            and listicle
            and outbound_aff_links >= 5
        ):
            return True, (
                f"affiliate (strong heuristic: aff={aff_score}, op={op_score}, "
                f"outbound={outbound_aff_links})"
            )
        # Cheap-and-confident operator fast path
        if op_score >= 6 and aff_score <= 1:
            return False, f"operator (strong heuristic: op={op_score}, aff={aff_score})"
        # Everything else — let the LLM categorize, then verify structurally.
        is_aff, reason = _ask_client(scraped, serp, client)
        if not is_aff:
            return is_aff, reason
        # LLM said "affiliate" — purity verification (Action #1).
        has_signal, signal_reason = _structural_review_signal(
            scraped, serp, outbound_aff_links, listicle,
        )
        if has_signal:
            return True, f"client: affiliate ({signal_reason})"
        return False, (
            f"client: affiliate but no review structure "
            f"(listicle={listicle}, outbound={outbound_aff_links}, no strong-token)"
        )

    # Fallback heuristic when no LLM client is configured.
    if op_url:
        return False, "operator (URL pattern, no LLM)"
    if aff_score >= 3 and aff_score > op_score:
        return True, (
            f"affiliate (aff={aff_score} strong={strong_hits} weak={weak_hits}, op={op_score})"
        )
    if op_score >= 3 and op_score > aff_score:
        return False, f"operator (op={op_score}, aff={aff_score})"
    if aff_score >= 1:
        return True, f"affiliate (weak, aff={aff_score})"
    return False, "ambiguous, excluded (no LLM client)"


_CLASSIFY_PROMPT = """You are classifying a website from Google's casino search results.

Categorize the page as ONE of these four labels:

- "affiliate": A casino REVIEW or COMPARISON site. Lists multiple casinos, \
provides ratings / pros & cons / bonus comparisons, links OUT to operators \
with referral / tracking parameters. Examples: askgamblers.com, casino.org, \
casinomeister.com, gambling.com, oddschecker.com, casinos.com.
- "operator": THE casino itself — the brand where users register, deposit \
and play. Has login / signup / cashier / banking funnels, brand-only \
navigation, single-brand promotions. Examples: betvictor.com, partycasino.com, \
unibet.ie, 1xbet.com, betmgm.com, novibet.gr.
- "news": A general newspaper, magazine, tabloid or sports-news site that \
happens to publish a casino article or sponsored content. The site's primary \
identity is news / journalism, not gambling. Examples: bild.de, gazzetta.it, \
marca.com, metropoles.com, nationalpost.com, augsburger-allgemeine.de.
- "other": Anything else — health / research / regulator / blog / tutorial / \
educational / government / forum content that isn't about reviewing or \
operating casinos. Examples: gov regulators, addiction-research orgs, generic \
gambling-policy reports, recipe blogs.

Page details:
Domain: {domain}
URL: {url}
SERP title: {serp_title}
Page H1: {h1}
Meta title: {meta_title}
Meta description: {meta_description}

Text excerpt (first ~1500 chars):
{excerpt}

Decision guidance:
- If the page is about comparing multiple casino brands → "affiliate".
- If the page is a single casino's own funnel (login / cashier / deposit / play) → "operator".
- If the site's brand identity is general news / media → "news" (even when the article is about gambling).
- If you're unsure but the page mentions gambling-related research / harm \
reduction / regulator topics → "other".

Reply with STRICT JSON only: {{"category": "affiliate"|"operator"|"news"|"other"}}"""


def _ask_client(scraped: ScrapedPage, serp: SerpResult, client) -> tuple[bool, str]:
    """Ask the LLM to pick one of 4 categories. Only `affiliate` counts."""
    excerpt = (scraped.text or "")[:1500]
    prompt = _CLASSIFY_PROMPT.format(
        domain=serp.domain or "",
        url=serp.url or "",
        serp_title=serp.title or "",
        h1=scraped.h1 or "",
        meta_title=scraped.meta_title or "",
        meta_description=(scraped.meta_description or "")[:300],
        excerpt=excerpt,
    )
    try:
        data = json.loads(client.text(prompt, json_output=True, temperature=0.0))
        category = str(data.get("category", "")).lower().strip()
    except Exception as err:  # on any error, exclude (don't risk picking an operator)
        return False, f"client error, excluded ({err})"
    if category == "affiliate":
        return True, "client: affiliate"
    if category in ("operator", "news", "other"):
        return False, f"client: {category}"
    return False, f"client: unknown category {category!r}"
