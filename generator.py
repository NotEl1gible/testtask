"""Generate optimized meta with the LLM, then enforce the rules deterministically.

The LLM (Gemini or Claude, selected via `AI_PROVIDER`) writes the creative
text; validators.py guarantees the hard rules. The revise loop re-prompts for
length and anti-template (rule 3.4) problems; emojis, stop-words,
keyword-prefix and casing are fixed in code every iteration.
validators.fallback guarantees termination. A final `is_compliant` check
audits the terminal meta so a quiet violation (e.g. stop-word re-injected by
`force_keyword_prefix`, or Title under 40 on a language without curated
BENEFIT_PHRASES) is logged loudly instead of slipping into the Doc.
"""
from __future__ import annotations

import json
import logging

import config
import validators as v
from models import GeneratedMeta

log = logging.getLogger(__name__)

_RULES = (
    "RULES (all must hold):\n"
    "1. KEYWORD FIRST: H1 and Meta Title must START with the exact keyword.\n"
    "2. NO emojis. NEVER use these stop-words: Discover, Thrilling, Enjoy, "
    "Excitement, Dive into, Experience. Avoid clichés in any language.\n"
    "3. Anti-template: do NOT copy the competitors; differentiate by emphasizing "
    "bonuses or payout speed.\n"
    "4. Meta Title must be 40-60 characters. Meta Description under 160 characters.\n"
)


def _audit_compliance(meta: GeneratedMeta, keyword: str, language: str) -> list[str]:
    """Catalog every TZ §3 rule violation in the terminal meta (Action #3).

    Mirrors what `validators.is_compliant` checks plus the §3.5 capitalization
    check that `is_compliant` does not cover. Returns an empty list when the
    meta satisfies §3 in full."""
    issues: list[str] = []
    fields = (meta.h1, meta.meta_title, meta.meta_description)
    # §3.1 KEYWORD FIRST
    if not v.starts_with_keyword(meta.h1, keyword):
        issues.append(f"§3.1 H1 missing keyword prefix: {meta.h1[:50]!r}")
    if not v.starts_with_keyword(meta.meta_title, keyword, title_case_keyword=True):
        issues.append(f"§3.1 Title missing keyword prefix: {meta.meta_title[:50]!r}")
    # §3.2 emoji + stop-words
    if any(v.has_emoji(f) for f in fields):
        issues.append("§3.2 emoji present somewhere in the meta")
    for label, text in (("H1", meta.h1), ("Title", meta.meta_title),
                        ("Description", meta.meta_description)):
        found = v.find_stop_words(text)
        if found:
            issues.append(f"§3.2 stop-words in {label}: {found}")
    # §3.4 length limits
    n = len(meta.meta_title)
    if not v.title_len_ok(meta.meta_title):
        issues.append(f"§3.4 Title length {n} outside {v.TITLE_MIN}-{v.TITLE_MAX}")
    d = len(meta.meta_description)
    if not v.desc_len_ok(meta.meta_description):
        issues.append(f"§3.4 Description length {d} >= {v.DESC_MAX}")
    # §3.5 every Title word capitalized — recompute and compare.
    if v.to_title_case(meta.meta_title) != meta.meta_title:
        issues.append("§3.5 Title is not Title-Cased word-by-word")
    return issues


def generate(keyword: str, language: str, competitors: list, client) -> GeneratedMeta:
    draft = _client_generate(keyword, language, competitors, client)
    meta = v.postprocess(draft, keyword, language)

    for _ in range(config.MAX_GEN_ITERATIONS):
        problems = v.collect_problems(meta, language)
        if not problems:
            break
        draft = _client_revise(meta, problems, keyword, language, client)
        meta = v.postprocess(draft, keyword, language)

    # Loop exhausted while still non-compliant -> deterministic, terminal fix.
    if v.collect_problems(meta, language):
        meta = v.fallback(meta, keyword, language)

    # Action #3: final safety-net audit. The fallback should bring the meta
    # into §3 compliance for every supported language, but if it does not
    # (e.g. keyword itself contains a stop-word and `remove_stop_words` then
    # `force_keyword_prefix` re-injected it, or the language is exotic and
    # the neutral padding still couldn't reach 40 chars without overflowing)
    # we surface the gap loudly instead of letting it land in the Doc silently.
    issues = _audit_compliance(meta, keyword, language)
    if issues:
        log.warning(
            "generator: terminal meta for %r [%s] still violates TZ §3: %s",
            keyword, language, "; ".join(issues),
        )
    return meta


def _competitor_block(competitors: list) -> str:
    if not competitors:
        return "(no competitor data available)"
    lines = []
    for i, c in enumerate(competitors, 1):
        lines.append(
            f"{i}. {c.domain} (rank {c.position})\n"
            f"   H1: {c.h1}\n   Title: {c.meta_title}\n   Description: {c.meta_description}"
        )
    return "\n".join(lines)


def _prompt(keyword: str, language: str, competitors: list) -> str:
    return (
        "You are an SEO specialist writing meta for an online-casino review page.\n\n"
        f'Target keyword: "{keyword}"\n'
        f"Write ALL output strictly in this language (ISO code): {language}\n\n"
        "Competitor meta (for differentiation only, do NOT copy):\n"
        f"{_competitor_block(competitors)}\n\n"
        f"{_RULES}\n"
        'Return strict JSON only: '
        '{"h1": "...", "meta_title": "...", "meta_description": "..."}'
    )


def _client_generate(keyword, language, competitors, client) -> GeneratedMeta:
    raw = client.text(_prompt(keyword, language, competitors), json_output=True, temperature=0.8)
    return _parse(raw)


def _client_revise(meta, problems, keyword, language, client) -> GeneratedMeta:
    prompt = (
        "Revise the meta below. Keep the keyword first, keep the language, keep all "
        "rules, but FIX these problems:\n- " + "\n- ".join(problems) + "\n\n"
        f"Current H1: {meta.h1}\n"
        f"Current Meta Title: {meta.meta_title}\n"
        f"Current Meta Description: {meta.meta_description}\n\n"
        f'Target keyword: "{keyword}"   Language (ISO): {language}\n'
        'Return strict JSON only: '
        '{"h1": "...", "meta_title": "...", "meta_description": "..."}'
    )
    return _parse(client.text(prompt, json_output=True, temperature=0.5))


def _parse(raw: str) -> GeneratedMeta:
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    return GeneratedMeta(
        h1=str(data.get("h1", "")).strip(),
        meta_title=str(data.get("meta_title", "")).strip(),
        meta_description=str(data.get("meta_description", "")).strip(),
    )
