"""CLI entrypoint: read pending rows, run the pipeline per row, write results."""
from __future__ import annotations

import argparse
import logging
import random
import sys
import time

from playwright.sync_api import sync_playwright

import config
import google_auth
import serp_nodriver
import sheets
from llm import make_client
from models import RowResult
from pipeline import process_row


def _setup_logging() -> None:
    for stream in (sys.stdout, sys.stderr):  # avoid UnicodeEncodeError on Windows consoles
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler("run.log", encoding="utf-8"),
        ],
    )


def _make_context(playwright, headful: bool):
    browser = playwright.chromium.launch(headless=not headful)
    context = browser.new_context(
        user_agent=config.USER_AGENT,
        viewport=config.VIEWPORT,
        locale="en-US",
        proxy=config.PROXY,  # None disables; single proxy injection point
    )
    # Cover both navigations (`page.goto`) AND action timeouts (page.content(),
    # waits, etc.). Without the second call any non-navigation method would
    # use Playwright's default 30 s, ignoring our 25 s per-site budget (F11).
    context.set_default_navigation_timeout(config.NAV_TIMEOUT_MS)
    context.set_default_timeout(config.PER_SITE_TIMEOUT_MS)
    return browser, context


def main() -> None:
    ap = argparse.ArgumentParser(description="SEO meta generator (Google SERP -> AI meta -> Google Doc)")
    ap.add_argument("--row", type=int, help="process only this 1-based sheet row")
    ap.add_argument("--limit", type=int, help="process at most N rows")
    ap.add_argument(
        "--headful",
        action="store_true",
        help="show the Playwright Chromium window used for competitor scraping "
             "(no effect on the default nodriver SERP backend — that is governed "
             "by NODRIVER_OFFSCREEN)",
    )
    args = ap.parse_args()

    _setup_logging()
    log = logging.getLogger("main")

    if not config.SHEET_ID:
        raise SystemExit("SHEET_ID is not set (copy .env.example to .env and fill it).")

    sheets_svc, docs_svc, drive_svc = google_auth.get_services()
    client = make_client()

    rows = sheets.read_pending_rows(sheets_svc)
    if args.row:
        rows = [r for r in rows if r.row_index == args.row]
    if args.limit:
        rows = rows[: args.limit]

    log.info("%d row(s) to process", len(rows))
    if not rows:
        return

    headful = args.headful or not config.HEADLESS
    with sync_playwright() as playwright:
        browser, context = _make_context(playwright, headful)
        try:
            for i, row in enumerate(rows):
                log.info("=== row %d: %r | %s | %s ===",
                         row.row_index, row.keyword, row.geo, row.language)
                try:
                    result = process_row(
                        row, context, client, docs_svc, drive_svc, sheets_svc=sheets_svc
                    )
                except Exception as err:  # isolate: one bad row must not stop the run
                    log.exception("row %d crashed", row.row_index)
                    # F19: include exception type so the sheet's error column
                    # is self-explanatory without grepping run.log.
                    result = RowResult(
                        status="error",
                        error=f"unexpected: {type(err).__name__}: {err}",
                    )

                sheets.write_result(sheets_svc, row, result)
                log.info("row %d -> %s %s", row.row_index, result.status, result.doc_url or result.error or "")
                for label, reason in result.failure_reasons:
                    log.info("   failure %s: %s", label, reason)

                # MAIN-001: skip the inter-row pause on the very last row —
                # there's no next row whose rate-limit window we're protecting.
                if i + 1 < len(rows):
                    delay = random.uniform(
                        config.INTER_ROW_DELAY_MIN_S, config.INTER_ROW_DELAY_MAX_S
                    )
                    log.info("sleeping %.0fs before next row", delay)
                    time.sleep(delay)
        finally:
            # A4: shut nodriver Chrome down explicitly BEFORE Playwright's
            # context close — releases the user_data_dir SingletonLock so the
            # next run doesn't fail to start. atexit covers process-exit paths
            # we don't reach here, but on a clean shutdown we want to be the
            # ones doing it.
            try:
                serp_nodriver.shutdown()
            except Exception:
                log.exception("nodriver shutdown failed (non-fatal)")
            context.close()
            browser.close()


if __name__ == "__main__":
    main()
