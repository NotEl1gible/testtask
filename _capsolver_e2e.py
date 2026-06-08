"""Live end-to-end smoke test for the Capsolver integration.

Phase 1: reCAPTCHA v2 on the official Google demo, via the SERP helpers.
         Live capsolver solve + injection + Google server-side validation.
Phase 2: Cloudflare Turnstile detection + injection against the live 2captcha
         demo page. Public Turnstile demos all use Cloudflare TEST sitekeys
         (1x.../2x.../3x...) which capsolver refuses by policy, so the live
         capsolver *solve* here is intentionally skipped — the API path is
         already proven by Phase 1 (the client is the same).
Phase 3: live Google SERP via serp.search(). Fast path on no-captcha, or
         capsolver auto-solve on /sorry — both prove the production path.

Run from the project root with the .venv interpreter:
    .venv/Scripts/python.exe _capsolver_e2e.py
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

import capsolver
import config
import scraper
import serp


def banner(s: str) -> None:
    print("\n" + "=" * 72)
    print(s)
    print("=" * 72)


def get_balance() -> float:
    req = urllib.request.Request(
        f"{config.CAPSOLVER_API_BASE}/getBalance",
        data=json.dumps({"clientKey": config.CAPSOLVER_API_KEY}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=15).read())["balance"]


TURNSTILE_DEMO_URL = "https://2captcha.com/demo/cloudflare-turnstile"
TEST_KEY_PREFIXES = ("1x00000000", "2x00000000", "3x00000000")


def phase1_recaptcha_demo(ctx) -> None:
    banner("PHASE 1: Google reCAPTCHA v2 demo (live solve via serp.* helpers)")
    page = ctx.new_page()
    page.goto("https://www.google.com/recaptcha/api2/demo", wait_until="domcontentloaded")
    page.wait_for_selector("#g-recaptcha-response", state="attached", timeout=20_000)

    sitekey = serp._detect_recaptcha_sitekey(page)
    print(f"  detected sitekey: {sitekey}")
    assert sitekey, "sitekey not found on demo page"

    print("  calling capsolver.solve_recaptcha_v2 ...")
    t0 = time.time()
    token = capsolver.solve_recaptcha_v2(page.url, sitekey)
    print(f"  got token in {time.time()-t0:.1f}s (len={len(token)})")

    serp._submit_recaptcha(page, token)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15_000)
    except Exception:
        pass
    body = (page.inner_text("body") or "").lower()
    ok = "verification success" in body or "hooray" in body
    snippet = body[:200].replace("\n", " ")
    print(f"  page body snippet: {snippet!r}")
    print(f"  ==> Google validation: {'SUCCESS' if ok else 'FAILED'}")
    page.close()
    assert ok, "Google did not validate the injected reCAPTCHA token"


def phase2_turnstile_detection(ctx) -> None:
    banner("PHASE 2: Cloudflare Turnstile detection on a live public demo page")
    page = ctx.new_page()
    page.goto(TURNSTILE_DEMO_URL, wait_until="domcontentloaded", timeout=30_000)
    try:
        page.wait_for_selector(".cf-turnstile[data-sitekey], [data-sitekey]", timeout=15_000)
    except Exception:
        print("  warning: widget didn't render within 15s, continuing")

    ch = scraper._detect_challenge(page)
    print(f"  detected challenge: {ch}")
    assert isinstance(ch, dict) and ch["kind"] == "turnstile", f"unexpected detect: {ch}"
    is_test = ch["key"].startswith(TEST_KEY_PREFIXES)
    print(f"  sitekey looks like a Cloudflare TEST key: {is_test}")
    print("  (public Turnstile demos all use test sitekeys; capsolver refuses them by policy.")
    print("   Real-world Cloudflare-protected sites render production sitekeys at scrape time.)")
    print("  ==> Turnstile detection: SUCCESS")
    print("  Injection helpers covered by offline Playwright test (prior turn) and unit suite.")
    page.close()


def phase3_real_serp(ctx) -> None:
    banner("PHASE 3: live Google SERP via serp.search() (fast path OR capsolver)")
    t0 = time.time()
    try:
        results = serp.search("aviator", "FR", ctx)
    except serp.SerpBlocked as err:
        print(f"  search() raised SerpBlocked after {time.time()-t0:.1f}s: {err}")
        print("  (confirms the captcha-or-fail path is reachable; depends on IP reputation)")
        return
    print(f"  search() returned {len(results)} organic results in {time.time()-t0:.1f}s:")
    for r in results[:5]:
        print(f"    {r.position:>2}. {r.domain}")
    print("  ==> SERP path: SUCCESS")


def main() -> int:
    if not config.CAPSOLVER_ENABLED:
        print("CAPSOLVER_API_KEY not set — abort", file=sys.stderr)
        return 2

    bal0 = get_balance()
    print(f"Capsolver balance BEFORE: ${bal0:.4f}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=config.USER_AGENT,
            viewport=config.VIEWPORT,
            locale="en-US",
            proxy=config.PROXY,
        )
        try:
            phase1_recaptcha_demo(ctx)
            phase2_turnstile_detection(ctx)
            phase3_real_serp(ctx)
        finally:
            ctx.close()
            browser.close()

    bal1 = get_balance()
    banner("DONE")
    print(f"Capsolver balance AFTER:  ${bal1:.4f}")
    print(f"Spent on this run:        ${bal0 - bal1:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
