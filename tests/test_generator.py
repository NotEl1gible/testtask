"""Tests for the final compliance audit added in Action #3.

generator.generate runs the LLM + postprocess + fallback chain, then audits
the terminal meta against TZ §3 and logs every remaining violation. These
tests verify the audit catches each rule by stubbing the LLM client.
"""
from __future__ import annotations

import json
import logging

import generator
import validators as v


class _StubClient:
    """LLM stub: returns a fixed JSON meta for any prompt."""
    def __init__(self, h1, title, desc):
        self._payload = json.dumps({
            "h1": h1,
            "meta_title": title,
            "meta_description": desc,
        })

    def text(self, prompt, json_output=False, temperature=0.0):
        return self._payload


def test_audit_passes_on_clean_meta():
    client = _StubClient(
        h1="casino bonus guide",
        title="Casino Bonus With Fast Payouts And Top Offers",
        desc="Casino bonus options compared with payout speed and verified terms.",
    )
    meta = generator.generate("casino bonus", "en", [], client)
    issues = generator._audit_compliance(meta, "casino bonus", "en")
    assert issues == []


def test_audit_detects_short_title_on_exotic_language(caplog):
    """An LLM that returns a too-short Title on an unsupported language (ja)
    should be repaired by Action #2 padding — and the audit should agree."""
    client = _StubClient(
        h1="casino",
        title="Casino",
        desc="Casino bonus offers compared.",
    )
    with caplog.at_level(logging.WARNING, logger="generator"):
        meta = generator.generate("casino", "ja", [], client)
    # After Action #2 padding, Title must be in [40, 60].
    assert v.title_len_ok(meta.meta_title), (meta.meta_title, len(meta.meta_title))
    issues = generator._audit_compliance(meta, "casino", "ja")
    # Audit should now pass too (padding fixed the only issue).
    assert "§3.4 Title length" not in " ".join(issues), issues


def test_audit_logs_when_terminal_meta_still_violates():
    """If a violation survives postprocess + fallback (constructed corner case),
    the audit logs a warning. Construct a case where the keyword itself
    contains a stop-word so force_keyword_prefix re-injects it after
    remove_stop_words strips it."""
    bad_meta = v.GeneratedMeta(
        h1="experience casino fun",
        meta_title="Experience Casino Bonus With Fast Payouts For Every Player",
        meta_description="Experience the bonus comparison with fast payouts.",
    )
    # Keyword that begins with a stop-word — postprocess removes "experience"
    # then force_keyword_prefix puts it back. Final issues report this.
    issues = generator._audit_compliance(bad_meta, "experience casino", "en")
    # At least the stop-word violations should be visible.
    assert any("§3.2 stop-words" in i for i in issues), issues
