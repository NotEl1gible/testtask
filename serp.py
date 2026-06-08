"""DIY localized Google SERP scraping via Playwright.

GEO localization is best-effort from a single IP: gl + hl + uule + the country
google domain. Accuracy is approximate (see README, R3); the proxy stub in
config is the upgrade path.

When Google shows the `/sorry/...` reCAPTCHA, `_solve_serp_captcha` extracts
the sitekey, asks capsolver for a token, injects it into the form and submits
— so blocked rows can recover instead of erroring out. Disabled by default;
turns on when `CAPSOLVER_API_KEY` is set in the env.
"""
from __future__ import annotations

import base64
import logging
import random
import time
import urllib.parse as urlparse

from bs4 import BeautifulSoup

import capsolver
import config
from models import SerpResult

log = logging.getLogger(__name__)


class SerpBlocked(Exception):
    """Raised when Google shows a CAPTCHA / unusual-traffic page (hard stop)."""


def _build_uule(geo: str) -> str:
    """Build Google's canonical-location `uule` query parameter for `geo`.

    Length prefix is the number of UTF-8 BYTES of the canonical name, not
    Python code points (SERP-001). All current GEO_CANONICAL values are
    ASCII so the two would agree, but adding e.g. 'México' or 'Côte d'Ivoire'
    later would silently make the prefix wrong and Google would drop the
    parameter."""
    name = config.GEO_CANONICAL.get(geo.upper())
    if not name:
        return ""
    encoded = name.encode("utf-8")
    blob = bytes([len(encoded)]) + encoded
    return "w+CAIQICI" + base64.b64encode(blob).decode("ascii")


def build_search_url(keyword: str, geo: str) -> str:
    domain = config.GEO_DOMAIN.get(geo.upper(), config.DEFAULT_DOMAIN)
    params = {
        "q": keyword,
        "num": "20",
        "hl": config.GEO_LANG.get(geo.upper(), config.DEFAULT_LANG),
        "gl": geo.lower(),
        "pws": "0",
    }
    uule = _build_uule(geo)
    if uule:
        params["uule"] = uule
    return f"https://{domain}/search?" + urlparse.urlencode(params)


def _handle_consent(page) -> None:
    """Click the EU cookie-consent button if present (google.fr/.ie/.de/...)."""
    for label in ("Accept all", "Tout accepter", "Alle akzeptieren",
                  "Aceptar todo", "Accetta tutto", "I agree", "Accept"):
        try:
            btn = page.get_by_role("button", name=label)
            if btn.count() > 0:
                btn.first.click(timeout=3000)
                page.wait_for_timeout(1000)
                return
        except Exception:
            continue


def _is_blocked(page) -> bool:
    if "/sorry" in (page.url or "").lower():
        return True
    try:
        body = (page.inner_text("body") or "").lower()
    except Exception:
        body = ""
    return any(m in body for m in ("unusual traffic", "not a robot", "detected unusual"))


def _detect_recaptcha_sitekey(page) -> str | None:
    """Find a reCAPTCHA v2 sitekey on the current page (Google /sorry layout)."""
    try:
        return page.evaluate(
            """() => {
                const el = document.querySelector('.g-recaptcha[data-sitekey], [data-sitekey]');
                return el ? el.getAttribute('data-sitekey') : null;
            }"""
        )
    except Exception:
        return None


def _submit_recaptcha(page, token: str) -> None:
    """Inject the solved token into the /sorry form and submit it."""
    page.evaluate(
        """(token) => {
            const ta = document.getElementById('g-recaptcha-response')
                    || document.querySelector('textarea[name="g-recaptcha-response"]');
            if (ta) {
                ta.style.display = 'block';
                ta.value = token;
                ta.innerHTML = token;
            }
            const form = (ta && ta.closest('form'))
                      || document.querySelector('form#captcha-form')
                      || document.forms[0];
            if (form) form.submit();
        }""",
        token,
    )


def _solve_serp_captcha(page) -> None:
    """Solve the Google /sorry reCAPTCHA via capsolver, wait for redirect back.

    Raises SerpBlocked on any failure (no sitekey, capsolver error, still
    blocked after submission). Caller falls through to the existing block path.
    """
    sitekey = _detect_recaptcha_sitekey(page)
    if not sitekey:
        raise SerpBlocked("CAPTCHA shown but no reCAPTCHA sitekey on page")
    url = page.url or ""
    log.info("capsolver: solving Google SERP reCAPTCHA on %s", url)
    try:
        token = capsolver.solve_recaptcha_v2(url, sitekey)
    except capsolver.CapsolverError as err:
        raise SerpBlocked(f"capsolver failed: {err}") from err
    _submit_recaptcha(page, token)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=config.NAV_TIMEOUT_MS)
    except Exception:
        pass


def _clean_url(href: str) -> str | None:
    if href.startswith("/url?"):
        q = urlparse.parse_qs(urlparse.urlparse(href).query).get("q", [])
        href = q[0] if q else ""
    return href if href.startswith("http") else None


def _registrable_domain(url: str) -> str:
    netloc = urlparse.urlparse(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def parse_organic(html: str) -> list[SerpResult]:
    soup = BeautifulSoup(html, "lxml")
    results: list[SerpResult] = []
    seen: set[str] = set()
    for h3 in soup.select("a h3"):
        a = h3.find_parent("a")
        href = a.get("href") if a else None
        if not href:
            continue
        url = _clean_url(href)
        if not url:
            continue
        domain = _registrable_domain(url)
        if not domain or "google" in domain or "gstatic" in domain or domain in seen:
            continue
        seen.add(domain)
        results.append(
            SerpResult(position=len(results) + 1, url=url, domain=domain,
                       title=h3.get_text(strip=True))
        )
    return results


def search(keyword: str, geo: str, context) -> list[SerpResult]:
    """Return the localized organic TOP-10 for keyword+GEO. Raises SerpBlocked.

    Backend is chosen via `SERP_BACKEND`:
      * "nodriver" (default) — CDP-based undetected browser. Bypasses the
        JS-shell anti-bot probe that fingerprints Playwright on Google's
        modern SERP. The `context` argument is ignored on this path.
      * "playwright"          — original sync Playwright path with the
        capsolver hook for `/sorry/` reCAPTCHA v2.
    """
    if config.SERP_BACKEND == "nodriver":
        # Imported lazily so the project still runs when nodriver isn't
        # installed (e.g. user pinned to the Playwright backend).
        import serp_nodriver
        return serp_nodriver.search(keyword, geo)

    page = context.new_page()
    try:
        page.goto(build_search_url(keyword, geo), wait_until="domcontentloaded",
                  timeout=config.NAV_TIMEOUT_MS)
        _handle_consent(page)
        time.sleep(random.uniform(config.MIN_DELAY_S, config.MAX_DELAY_S))
        if _is_blocked(page):
            if not config.CAPSOLVER_ENABLED:
                raise SerpBlocked("Google CAPTCHA / unusual-traffic page")
            _solve_serp_captcha(page)
            _handle_consent(page)
            if _is_blocked(page):
                raise SerpBlocked("CAPTCHA still present after capsolver attempt")
        html = page.content()
    finally:
        page.close()

    results = parse_organic(html)
    if not results:
        raise SerpBlocked("no organic results parsed (markup change or soft block)")
    return results[:10]
