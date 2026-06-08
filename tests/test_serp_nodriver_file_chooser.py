"""Tests for the CDP-level file-chooser dialog suppression.

The fix (added after a user report on 2026-06-08 of an OS file-picker
popping up ~2 s into `python main.py`) routes every `<input type=file>`
click through `Page.setInterceptFileChooserDialog` instead of letting
Chrome render the native dialog. These tests verify the wire-up at
import / call level — actually exercising the CDP round-trip needs a
live Chrome and is covered by the manual smoke run.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

import serp_nodriver


# --- import / shape ------------------------------------------------------

def test_helper_is_exported_and_async():
    """The fix is only useful if the helper exists and is a coroutine — a
    sync stub would be silently ignored by `await`."""
    fn = getattr(serp_nodriver, "_suppress_native_file_chooser", None)
    assert fn is not None, "_suppress_native_file_chooser must be exported"
    assert inspect.iscoroutinefunction(fn), "helper must be async"


def test_cdp_command_is_importable():
    """Guards against a future nodriver upgrade silently renaming or moving
    `set_intercept_file_chooser_dialog`. If this breaks, our helper would
    raise on every page load and the symptom returns."""
    from nodriver import cdp
    assert hasattr(cdp.page, "set_intercept_file_chooser_dialog")


# --- behavioural ---------------------------------------------------------

class _FakePage:
    """Minimal stand-in for a nodriver Tab — only what the helper uses."""
    def __init__(self, *, raise_on_send: Exception | None = None):
        self.sent = []
        self._raise = raise_on_send

    async def send(self, command):
        self.sent.append(command)
        if self._raise is not None:
            raise self._raise


def test_helper_sends_intercept_true():
    """Happy path: helper must issue ONE CDP send with enabled=True. The
    intercept command itself is a CDP generator object whose payload we
    verify by re-creating it and comparing the first yielded dict."""
    page = _FakePage()
    asyncio.run(serp_nodriver._suppress_native_file_chooser(page))
    assert len(page.sent) == 1, "helper should send exactly one CDP command"

    # The CDP `set_intercept_file_chooser_dialog` is a generator; the first
    # yield is the command dict. Both our sent value and a fresh
    # invocation should produce the same dict.
    from nodriver import cdp
    expected_gen = cdp.page.set_intercept_file_chooser_dialog(enabled=True)
    expected_cmd = next(expected_gen)

    sent_gen = page.sent[0]
    sent_cmd = next(sent_gen)

    assert sent_cmd == expected_cmd
    assert sent_cmd["method"] == "Page.setInterceptFileChooserDialog"
    assert sent_cmd["params"]["enabled"] is True


def test_helper_swallows_send_errors_non_fatal():
    """If the CDP send raises (closed tab, version skew, network blip) the
    helper must NOT propagate — a SERP run shouldn't crash just because
    intercept setup failed. The worst case is the original symptom
    reappears, never a hard error."""
    page = _FakePage(raise_on_send=RuntimeError("tab closed"))
    # Should not raise:
    asyncio.run(serp_nodriver._suppress_native_file_chooser(page))


def test_helper_is_called_in_ensure_warmed_and_search(monkeypatch):
    """Belt + suspenders — verify the helper is referenced inside the two
    call-sites we patched (_ensure_warmed + _do_search). This catches a
    future refactor that accidentally drops the call."""
    import inspect as _inspect
    src_warmed = _inspect.getsource(serp_nodriver._BrowserWorker._ensure_warmed)
    src_search = _inspect.getsource(serp_nodriver._do_search)
    assert "_suppress_native_file_chooser" in src_warmed, (
        "helper call missing from _ensure_warmed — warmup tab will leak dialog"
    )
    assert "_suppress_native_file_chooser" in src_search, (
        "helper call missing from _do_search — search tab will leak dialog"
    )


def test_helper_is_called_in_start_browser_pre_navigation():
    """The 2026-06-08 follow-up fix: per-page intercept fires AFTER
    `browser.get()` waits for DOM settle — too late if the page's own JS
    synthesises an `<input type=file>` click during that wait. The
    `_start_browser` path now must apply intercept to every tab as soon
    as `uc.start()` returns, BEFORE any navigation. Regression test:
    catches a future refactor that accidentally drops this early hook."""
    import inspect as _inspect
    src_start = _inspect.getsource(serp_nodriver._BrowserWorker._start_browser)
    assert "_suppress_native_file_chooser" in src_start, (
        "early-launch intercept missing — initial main_tab (chrome://welcome) "
        "will leak dialog before _ensure_warmed runs"
    )
    # Must iterate browser.tabs, not just main_tab — nodriver may open
    # multiple targets on fresh profile (welcome + newtab).
    assert "browser.tabs" in src_start or "self._browser.tabs" in src_start, (
        "early-launch hook should iterate ALL tabs at launch, not just main_tab"
    )
