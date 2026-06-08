"""nodriver-based SERP backend (replaces the Playwright path for Google).

Google's modern SERP (2024+) serves a JavaScript shell to the initial GET,
then the page's own JS fetches and renders the organic results. Stock
Playwright (even with stealth + real Chrome) gets fingerprinted by that
shell's anti-bot probe and is redirected via `?sei=...` to `/sorry/index`,
which the same IP has rate-limited (429) — so the captcha submission step
fails even when capsolver returns a valid token.

`nodriver` (the modern successor to undetected-chromedriver) connects to
Chrome via the DevTools Protocol without the `navigator.webdriver=true`
marker and other Playwright/Selenium tells. With Chrome running in offscreen
headful mode (`--window-position=-2000,0`), the shell's probe lets the
results render normally and we parse the same HTML the user would see.

### Request economy

Naive "browser-per-query" burns ~3 google.com requests per try (warmup +
search + maybe captcha). Multiplied by retries that hammers Google's per-IP
rate-limit window in seconds. This module keeps ONE persistent nodriver
browser alive in a dedicated worker thread (`_BrowserWorker`) for the whole
program run, amortising the warmup cost across all rows. CONSENT cookie is
pre-set so the EU consent wall doesn't add a second navigation. Retries on
`/sorry` are capped low (default 3) and spaced out (default 30 s) instead of
spamming attempts back-to-back.

### IP rotation

Google's `/sorry` rate-limit is per-(client_ip, edge_ip). When the current
edge starts 429-ing us we tear the browser down, pick the next IP from the
pool returned by system DNS (typically ~8), and launch a fresh browser
forced at that edge via `--host-resolver-rules`. capsolver remains wired as
a last-resort fallback for the rare /sorry that slips through.
"""
from __future__ import annotations

import asyncio
import atexit
import itertools
import logging
import os
import socket
import threading
import time

import nodriver as uc
from nodriver import cdp

import capsolver
import config
import serp
from models import SerpResult

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- file-chooser dialog suppression

async def _suppress_native_file_chooser(page) -> None:
    """Stop Chrome from popping the OS file-picker dialog when a page
    fires `<input type=file>.click()`.

    Symptom (2026-06): on a warm `.nodriver_profile`, Google's signed-in
    onboarding (or Image Search "Search by image") synthesises a click on
    an upload widget within ~2 s of the page loading. Even though our
    Chrome is offscreen at `-2000,0`, the *native* file-picker dialog
    rendered by Windows is visible on the user's screen, blocking their
    desktop until they dismiss it.

    CLI flags alone don't suppress this — the dialog is a downstream
    consequence of legitimate page JS. The fix is at the CDP layer:
    `Page.setInterceptFileChooserDialog(true)` re-routes the open into a
    `Page.fileChooserOpened` event that we simply ignore. No dialog ever
    renders. The page's JS proceeds as if no file was selected, which is
    exactly the behaviour we want for SERP scraping.

    Idempotent + best-effort: if the CDP send fails for any reason
    (closed tab, version skew) we log at DEBUG and continue — the worst
    case is that the original symptom re-appears, never a crash."""
    try:
        await page.send(cdp.page.set_intercept_file_chooser_dialog(enabled=True))
    except Exception as err:
        log.debug("file-chooser intercept failed (non-fatal): %s", err)


# ---------------------------------------------------------------- IP rotation

_IP_ROTATOR_LOCK = threading.Lock()
_IP_ROTATOR: dict = {"ips": [], "cycle": None, "refreshed_at": 0.0}


def _next_google_edge_ip() -> str | None:
    """Round-robin a fresh Google frontend IPv4 per call."""
    if not config.NODRIVER_DNS_ROTATION:
        return None
    with _IP_ROTATOR_LOCK:
        if (time.monotonic() - _IP_ROTATOR["refreshed_at"]
                > config.NODRIVER_DNS_REFRESH_S):
            try:
                addrs = socket.getaddrinfo("www.google.com", 443, socket.AF_INET)
                ips = list(dict.fromkeys(a[4][0] for a in addrs))
            except Exception as err:
                log.warning("dns refresh failed: %s", err)
                ips = []
            if ips:
                _IP_ROTATOR["ips"] = ips
                _IP_ROTATOR["cycle"] = itertools.cycle(ips)
                _IP_ROTATOR["refreshed_at"] = time.monotonic()
                log.info("dns rotator refreshed: %d edge IPs", len(ips))
        cyc = _IP_ROTATOR.get("cycle")
        return next(cyc) if cyc else None


def _host_resolver_arg(ip: str) -> str:
    domains = ["www.google.com", "google.com"] + list(config.GEO_DOMAIN.values())
    rules = ", ".join(f"MAP {d} {ip}" for d in sorted(set(domains)))
    return f"--host-resolver-rules={rules}"


CONSENT_LABELS = (
    "Accept all", "Tout accepter", "Alle akzeptieren",
    "Aceptar todo", "Accetta tutto", "I agree", "Accept",
)


async def _is_blocked(page) -> bool:
    try:
        href = await page.evaluate("location.href") or ""
    except Exception:
        href = ""
    if "/sorry" in href.lower():
        return True
    try:
        body = (await page.evaluate("document.body ? document.body.innerText : ''") or "").lower()
    except Exception:
        body = ""
    return any(m in body for m in ("unusual traffic", "not a robot", "detected unusual"))


async def _click_consent(page) -> None:
    for label in CONSENT_LABELS:
        try:
            btn = await page.find(label, best_match=True, timeout=2)
            if btn:
                await btn.click()
                await page.wait(1)
                return
        except Exception:
            continue


async def _solve_via_capsolver(page) -> bool:
    if not config.CAPSOLVER_ENABLED:
        return False
    sitekey = await page.evaluate(
        """(() => { const el = document.querySelector('.g-recaptcha[data-sitekey], [data-sitekey]');
                    return el ? el.getAttribute('data-sitekey') : null; })()"""
    )
    if not sitekey:
        log.info("nodriver /sorry: no sitekey found, skipping capsolver")
        return False
    try:
        page_url = await page.evaluate("location.href") or ""
    except Exception:
        page_url = page.url or ""
    if not page_url:
        log.warning("nodriver /sorry: empty page url, cannot solve via capsolver")
        return False
    log.info("nodriver /sorry: solving reCAPTCHA via capsolver (url=%s)", page_url[:120])
    loop = asyncio.get_event_loop()
    try:
        token = await loop.run_in_executor(
            None, capsolver.solve_recaptcha_v2, page_url, sitekey
        )
    except capsolver.CapsolverError as err:
        log.warning("capsolver failed: %s", err)
        return False
    await page.evaluate(
        f"""(() => {{
            const ta = document.getElementById('g-recaptcha-response')
                    || document.querySelector('textarea[name="g-recaptcha-response"]');
            if (ta) {{ ta.value = {token!r}; ta.innerHTML = {token!r}; ta.style.display = ''; }}
            const form = (ta && ta.closest('form'))
                      || document.querySelector('form#captcha-form')
                      || document.forms[0];
            if (form) {{ form.submit(); }}
        }})()"""
    )
    await page.wait(4)
    return True


# ---------------------------------------------------------------- Persistent browser

class _BrowserWorker:
    """One nodriver browser + asyncio loop pinned to a dedicated thread.

    Keeps the browser alive across `search()` calls so we don't burn a
    warmup request every time. Only rebuilds the browser when a different
    forced edge IP is requested (or after Chrome dies).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._browser = None
        self._current_ip: str | None = None
        self._warmed = False

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None:
                return

            def run_loop() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._ready.set()
                loop.run_forever()

            self._thread = threading.Thread(target=run_loop, daemon=True, name="serp-nodriver")
            self._thread.start()
            self._ready.wait()

    def submit(self, coro_factory):
        """Run `coro_factory()` on the dedicated loop; block for the result.

        On TimeoutError we cancel the in-flight coroutine threadsafely
        (NODRIVER-003) — otherwise it keeps mutating shared state (_browser,
        _current_ip) and races the next submit()."""
        self._ensure_started()
        assert self._loop is not None
        fut = asyncio.run_coroutine_threadsafe(coro_factory(), self._loop)
        try:
            return fut.result(timeout=config.NODRIVER_SUBMIT_TIMEOUT_S)
        except TimeoutError:
            fut.cancel()
            raise

    async def get_browser(self, forced_ip: str | None):
        # If IP rotation requires a different edge, tear down + restart.
        if self._browser is not None and self._current_ip != forced_ip:
            log.info("edge changed (%s -> %s) — restarting browser",
                     self._current_ip, forced_ip)
            await self._stop_browser()
        if self._browser is None:
            await self._start_browser(forced_ip)
        # Warmup is retried until it succeeds — a transient network blip on
        # the first call to google.com used to leave CONSENT unset for the
        # rest of the run (NODRIVER-002).
        await self._ensure_warmed()
        return self._browser

    async def _start_browser(self, forced_ip: str | None) -> None:
        # Anti-noise flag set. The first three were always present; the rest
        # were added after a user report (2026-06) of Chrome popping up a
        # native file-picker dialog ~2 s into `python main.py`. The trigger
        # is Chrome's onboarding for a warm `.nodriver_profile` (sign-in
        # prompt, profile-picture upload, "Save password" toast, "What's
        # new" banner, etc.) — any of which can synthesise an `<input
        # type=file>` click. We turn off every Chrome subsystem that can
        # surface unsolicited UI:
        args = [
            "--no-default-browser-check",
            "--no-first-run",
            "--disable-blink-features=AutomationControlled",
            "--disable-sync",                           # no Chrome Sync onboarding / "Turn on sync" prompt
            "--disable-default-apps",                   # no built-in app onboarding
            "--disable-background-networking",          # no metrics, no GCM, no update pings
            "--disable-component-update",               # no silent component fetches mid-run
            "--disable-client-side-phishing-detection", # no Safe Browsing onboarding
            "--disable-prompt-on-repost",               # no "resubmit form?" dialog
            "--disable-features=Translate,MediaRouter,DialMediaRouteProvider,"
            "ChromeWhatsNewUI,InterestFeedContentSuggestions,GlobalMediaControls,"
            "AcceptCHFrame,AvoidUnnecessaryBeforeUnloadCheckSync",
            "--no-pings",                               # no <a ping> beacons
            "--metrics-recording-only",                 # no metrics upload UI
            "--password-store=basic",                   # no system-keychain prompts
            "--use-mock-keychain",                      # macOS-only flag, harmless on Win/Linux
        ]
        if config.NODRIVER_OFFSCREEN:
            args += ["--window-position=-2000,0", "--window-size=1366,768"]
        if forced_ip:
            args.append(_host_resolver_arg(forced_ip))
            log.info("starting browser pinned to edge IP %s", forced_ip)
        else:
            log.info("starting browser (system DNS)")
        # Persistent profile = cookies (NID/CONSENT/SOCS) survive between
        # browser restarts within the same session; makes us look like a
        # returning visitor instead of a fresh-incognito-each-time bot.
        kwargs = {"headless": False, "browser_args": args}
        if config.NODRIVER_USER_DATA_DIR:
            os.makedirs(config.NODRIVER_USER_DATA_DIR, exist_ok=True)
            kwargs["user_data_dir"] = config.NODRIVER_USER_DATA_DIR
        self._browser = await uc.start(**kwargs)
        # ----------------------------------------------------------------
        # File-chooser intercept — round 3 (2026-06-08, after the previous
        # two attempts still leaked a dialog on aviator/FR).
        #
        # Root cause of the previous miss: `self._browser.tabs` was empty
        # at the moment we iterated, because nodriver populates
        # `self._targets` *asynchronously* via CDP `Target.targetCreated`
        # events. `uc.start()` returns as soon as the CDP socket is alive,
        # not after the initial Chrome tab is discovered. The for-loop
        # iterated [], no intercept was applied, and the homepage tab's
        # JS later synthesised an `<input type=file>` click before
        # _ensure_warmed could re-attach.
        #
        # Bulletproof flow now:
        #   1. await browser.wait(0.5)  → forces `update_targets()` so the
        #      tabs list is actually populated.
        #   2. await browser.get("about:blank")  → guarantees we hold a
        #      live, CDP-attachable Tab object. about:blank has no JS, no
        #      file inputs, no welcome onboarding — it is the safest tab
        #      Chrome can render. If nodriver internally created a
        #      different homepage tab, this navigates the main tab to
        #      about:blank and returns the same Tab handle.
        #   3. Apply CDP intercept on that tab BEFORE any navigation to
        #      google.com. The intercept persists across same-tab
        #      navigations, so `_ensure_warmed`'s subsequent
        #      `browser.get("https://www.google.com/")` runs with the
        #      intercept already armed.
        # ----------------------------------------------------------------
        try:
            await self._browser.wait(0.5)
        except Exception as err:
            log.debug("browser.wait after uc.start failed (non-fatal): %s", err)
        try:
            blank_tab = await self._browser.get("about:blank")
            await _suppress_native_file_chooser(blank_tab)
        except Exception as err:
            log.warning("file-chooser intercept (about:blank tab) failed: %s", err)
        # Belt + suspenders: also iterate any other tabs that may exist
        # (welcome / newtab / session-restore phantoms) and intercept them.
        try:
            for tab_ in self._browser.tabs:
                await _suppress_native_file_chooser(tab_)
        except Exception as err:
            log.debug("file-chooser intercept (extra tabs) failed: %s", err)
        self._current_ip = forced_ip
        self._warmed = False

    async def _ensure_warmed(self) -> None:
        """One trip to google.com — sets CONSENT cookie so subsequent /search
        requests don't trigger the consent wall. Retried on every search call
        until it succeeds: if the very first call hits a network blip we still
        end up with a warmed session before the second row runs."""
        if self._warmed:
            return
        try:
            page = await self._browser.get("https://www.google.com/")
            # Suppress the native file-picker dialog before the page's JS
            # has a chance to fire any `<input type=file>` click — must run
            # BEFORE the CONSENT cookie set + before _click_consent, since
            # the consent wall itself sometimes ships with onboarding JS.
            await _suppress_native_file_chooser(page)
            # Pre-set the CONSENT cookie that real Chrome would acquire after
            # clicking "Accept all". `PENDING+987` is the well-known value
            # used by googlesearch-python and others to skip the wall.
            await page.evaluate(
                """document.cookie = 'CONSENT=PENDING+987; domain=.google.com; path=/; secure';"""
            )
            await page.wait(1)
            # Fallback: if a consent wall still rendered, click through it.
            await _click_consent(page)
            self._warmed = True
        except Exception as err:
            log.warning("warmup attempt failed: %s — will retry next search", err)

    async def _stop_browser(self) -> None:
        b = self._browser
        self._browser = None
        self._current_ip = None
        self._warmed = False
        if b is None:
            return
        try:
            b.stop()
        except Exception:
            pass

    def shutdown(self) -> None:
        """Sync shutdown — closes browser and stops the loop."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._stop_browser(), loop).result(timeout=10)
        except Exception:
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:
            pass


_WORKER = _BrowserWorker()
atexit.register(_WORKER.shutdown)


# ---------------------------------------------------------------- search

async def _do_search(keyword: str, geo: str, forced_ip: str | None) -> list[SerpResult]:
    """One nodriver SERP fetch on the persistent browser.

    Any non-SerpBlocked error inside this function (Chrome crash, dead CDP
    socket, evaluate() raising on a torn-down tab, ...) is converted to a
    SerpBlocked AND the persistent browser is torn down so the next retry
    starts on a fresh handle (NODRIVER-001 + F10). Without this the worker
    would happily reuse a dead browser pointer and stall every subsequent
    row on `browser.get()`."""
    browser = await _WORKER.get_browser(forced_ip)
    try:
        target = serp.build_search_url(keyword, geo)
        page = await browser.get(target)
        # Each fresh tab/navigation is a new CDP target — re-apply
        # interception. Cheap (~1 ms) and idempotent.
        await _suppress_native_file_chooser(page)
        await page.wait(config.NODRIVER_RENDER_WAIT_S)

        if await _is_blocked(page):
            log.info("/sorry — attempting capsolver fallback on this edge")
            if not await _solve_via_capsolver(page):
                raise serp.SerpBlocked("/sorry and capsolver fallback unavailable")
            if await _is_blocked(page):
                raise serp.SerpBlocked("/sorry persists after capsolver submit")

        html = await page.get_content()
        results = serp.parse_organic(html)
        if not results:
            await page.wait(2)
            html = await page.get_content()
            results = serp.parse_organic(html)
        if not results:
            if await _is_blocked(page):
                raise serp.SerpBlocked("/sorry page (detected post-render)")
            raise serp.SerpBlocked("no organic results parsed (markup change or soft block)")
        return results[:10]
    except serp.SerpBlocked:
        raise
    except Exception as err:
        log.warning("nodriver browser error (%s: %s) — recycling browser",
                    type(err).__name__, err)
        await _WORKER._stop_browser()
        raise serp.SerpBlocked(
            f"browser error: {type(err).__name__}: {err}"
        ) from err


async def _search_async(keyword: str, geo: str) -> list[SerpResult]:
    """Retry over rotated edge IPs with a sleep between attempts.

    Recommended sustainable Google scrape rate is ~30 queries/hour (one every
    2 min). Burning 8 attempts back-to-back triggers further rate-limiting,
    so we cap at `NODRIVER_MAX_IP_ATTEMPTS` (default 3) and wait
    `NODRIVER_RETRY_DELAY_S` (default 30 s) between attempts — enough for
    the per-edge window to roll over.
    """
    last: Exception | None = None
    attempts = config.NODRIVER_MAX_IP_ATTEMPTS if config.NODRIVER_DNS_ROTATION else 1
    for i in range(attempts):
        forced_ip = _next_google_edge_ip() if config.NODRIVER_DNS_ROTATION else None
        try:
            return await _do_search(keyword, geo, forced_ip)
        except serp.SerpBlocked as err:
            last = err
            log.info("attempt %d/%d blocked (%s)", i + 1, attempts, err)
            if i + 1 < attempts:
                # Tear the browser down so the next attempt picks a fresh
                # edge AND doesn't carry over the burnt session state.
                await _WORKER._stop_browser()
                log.info("sleeping %.0fs before next attempt", config.NODRIVER_RETRY_DELAY_S)
                await asyncio.sleep(config.NODRIVER_RETRY_DELAY_S)
    raise last or serp.SerpBlocked("all edge-IP attempts exhausted")


def search(keyword: str, geo: str) -> list[SerpResult]:
    """Sync entry point — submits to the persistent worker thread + loop."""
    log.info("serp_nodriver: searching %r in %s", keyword, geo)
    return _WORKER.submit(lambda: _search_async(keyword, geo))


def shutdown() -> None:
    """Shut the persistent nodriver browser down cleanly.

    `atexit` already wires this up for the process-exit path, but main.py's
    finally block calls it explicitly (A4) to release Chrome's SingletonLock
    on the user_data_dir before the Playwright cleanup that follows it. On
    SIGKILL or hard process death atexit doesn't fire — there's nothing this
    function (or any other) can do about that case."""
    _WORKER.shutdown()
