"""Scrape a competitor page: meta + "maximum" site structure.

structure = heading tree (H1-H3) + nav/menu items + main sections + sitemap.xml
URLs + schema.org types. Block detection covers HTTP errors and Cloudflare / JS
challenge pages. Per-site and sitemap timeouts stop one slow site from stalling.

When a page renders a sitekey-based challenge (Cloudflare Turnstile or
reCAPTCHA v2), `_solve_challenge` asks capsolver for a token and injects it
back into the form, giving the page a chance to release the real content.
Disabled by default; turns on when `CAPSOLVER_API_KEY` is set in the env.
"""
from __future__ import annotations

import json
import logging
import urllib.parse as urlparse

from bs4 import BeautifulSoup

import capsolver
import config
from models import ScrapedPage, SiteStructure

log = logging.getLogger(__name__)

_BLOCK_MARKERS = (
    "just a moment", "attention required", "cf-chl", "checking your browser",
    "access denied", "verify you are human", "enable javascript and cookies",
)


class Blocked(Exception):
    """Raised when a competitor page cannot be scraped (HTTP error / anti-bot)."""


def _registrable_domain(url: str) -> str:
    netloc = urlparse.urlparse(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def scrape(url: str, context) -> ScrapedPage:
    page = context.new_page()
    page.set_default_timeout(config.PER_SITE_TIMEOUT_MS)
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=config.PER_SITE_TIMEOUT_MS)
        status = resp.status if resp else 0
        if status >= 400:
            raise Blocked(f"HTTP {status}")
        html = page.content()
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        if _looks_blocked(html, text):
            if not config.CAPSOLVER_ENABLED or not _solve_challenge(page, url):
                raise Blocked("anti-bot / JS challenge page")
            html = page.content()
            try:
                text = page.inner_text("body")
            except Exception:
                text = ""
            if _looks_blocked(html, text):
                raise Blocked("anti-bot persists after capsolver attempt")
        if not text.strip() and "<h1" not in html.lower() and "<title" not in html.lower():
            raise Blocked("empty content after render")
        structure = _extract_structure(page, html, url)
    finally:
        page.close()

    soup = BeautifulSoup(html, "lxml")
    h1, title, desc = _extract_meta(soup)
    # JS-rendered operator sites often return a body where only the brand
    # `<title>` is real — H1, meta description, headings, nav all empty.
    # The earlier check above only fires when text+h1+title are ALL absent;
    # here we catch the more common "title-only" shape that bot-blocked
    # casino brand pages produce (novibet.ie/sports was the original case).
    if not h1 and not desc and not structure.headings and not structure.nav:
        raise Blocked("empty extraction (likely JS-rendered / bot-blocked)")
    return ScrapedPage(
        url=url, domain=_registrable_domain(url), html=html, text=text,
        h1=h1, meta_title=title, meta_description=desc, structure=structure,
    )


def _looks_blocked(html: str, text: str) -> bool:
    blob = (html[:5000] + " " + text[:2000]).lower()
    return any(m in blob for m in _BLOCK_MARKERS)


def _detect_challenge(page) -> dict | None:
    """Locate a Cloudflare Turnstile or reCAPTCHA v2 widget on the page.

    Returns `{"kind": "turnstile"|"recaptcha", "key": <sitekey>}` or None.
    Turnstile wins when both are present (much more common on competitor sites).
    """
    try:
        return page.evaluate(
            """() => {
                const ts = document.querySelector(
                    '.cf-turnstile[data-sitekey], div[data-sitekey][data-callback*="turnstile" i]'
                );
                if (ts && ts.getAttribute('data-sitekey')) {
                    return { kind: 'turnstile', key: ts.getAttribute('data-sitekey') };
                }
                const rc = document.querySelector('.g-recaptcha[data-sitekey], [data-sitekey]');
                if (rc) {
                    const key = rc.getAttribute('data-sitekey') || '';
                    if (key.length >= 20) return { kind: 'recaptcha', key };
                }
                return null;
            }"""
        )
    except Exception:
        return None


def _submit_token(page, kind: str, token: str) -> None:
    if kind == "turnstile":
        page.evaluate(
            """(token) => {
                const inputs = document.querySelectorAll(
                    'input[name="cf-turnstile-response"], input[name^="cf-turnstile"]'
                );
                inputs.forEach(i => { i.value = token; });
                const form = inputs[0] && inputs[0].closest('form');
                if (form) form.submit();
            }""",
            token,
        )
    else:
        page.evaluate(
            """(token) => {
                const ta = document.getElementById('g-recaptcha-response')
                        || document.querySelector('textarea[name="g-recaptcha-response"]');
                if (ta) {
                    ta.style.display = 'block';
                    ta.value = token;
                    ta.innerHTML = token;
                }
                const form = (ta && ta.closest('form')) || document.forms[0];
                if (form) form.submit();
            }""",
            token,
        )


def _solve_challenge(page, url: str) -> bool:
    """Solve a CAPTCHA challenge via capsolver and submit the token.

    Returns True if a widget was found AND a token was submitted (the caller
    must still re-check the rendered HTML, since submission isn't a guarantee
    the site released the real content). Returns False when nothing solvable
    is on the page — capsolver errors are logged and downgraded to False so
    the existing block path takes over.
    """
    challenge = _detect_challenge(page)
    if not isinstance(challenge, dict):
        return False
    kind = challenge.get("kind")
    key = challenge.get("key")
    if not kind or not key:
        return False
    log.info("capsolver: %s widget on %s, solving", kind, url)
    try:
        if kind == "turnstile":
            sol = capsolver.solve_turnstile(url, key)
            token = sol["token"]
        else:
            token = capsolver.solve_recaptcha_v2(url, key)
    except capsolver.CapsolverError as err:
        log.warning("capsolver failed on %s: %s", url, err)
        return False
    _submit_token(page, kind, token)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=config.PER_SITE_TIMEOUT_MS)
    except Exception:
        pass
    return True


def _extract_meta(soup: BeautifulSoup) -> tuple[str, str, str]:
    h1_tag = soup.find("h1")
    h1 = h1_tag.get_text(" ", strip=True) if h1_tag else ""
    title = soup.title.get_text(strip=True) if soup.title else ""
    desc = ""
    md = soup.find("meta", attrs={"name": "description"})
    if md and md.get("content"):
        desc = md["content"].strip()
    else:
        og = soup.find("meta", attrs={"property": "og:description"})
        if og and og.get("content"):
            desc = og["content"].strip()
    return h1, title, desc


def _extract_structure(page, html: str, base_url: str) -> SiteStructure:
    soup = BeautifulSoup(html, "lxml")
    headings = [
        (int(t.name[1]), t.get_text(" ", strip=True))
        for t in soup.find_all(["h1", "h2", "h3"])
        if t.get_text(strip=True)
    ]
    return SiteStructure(
        headings=headings[:60],
        nav=_extract_nav(soup)[:40],
        sections=_extract_sections(soup)[:30],
        sitemap_urls=_fetch_sitemap(page, base_url),
        schema_types=_extract_schema_types(soup),
    )


def _extract_nav(soup: BeautifulSoup) -> list[str]:
    items, seen = [], set()
    containers = soup.find_all("nav") + soup.find_all(attrs={"role": "navigation"})
    for nav in containers:
        for a in nav.find_all("a"):
            txt = a.get_text(" ", strip=True)
            if txt and len(txt) <= 40 and txt.lower() not in seen:
                seen.add(txt.lower())
                items.append(txt)
    return items


def _extract_sections(soup: BeautifulSoup) -> list[str]:
    out = []
    for sec in soup.find_all(["section", "main", "article"]):
        label = sec.get("aria-label") or ""
        if not label:
            h = sec.find(["h1", "h2", "h3"])
            label = h.get_text(" ", strip=True) if h else ""
        if label:
            out.append(label)
    return out


def _iter_schema_types(data):
    if isinstance(data, dict):
        t = data.get("@type")
        if isinstance(t, str):
            yield t
        elif isinstance(t, list):
            yield from (x for x in t if isinstance(x, str))
        for v in data.values():
            yield from _iter_schema_types(v)
    elif isinstance(data, list):
        for item in data:
            yield from _iter_schema_types(item)


def _extract_schema_types(soup: BeautifulSoup) -> list[str]:
    types: list[str] = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        for t in _iter_schema_types(data):
            if t not in types:
                types.append(t)
    for tag in soup.find_all(attrs={"itemtype": True}):
        t = str(tag["itemtype"]).rstrip("/").split("/")[-1]
        if t and t not in types:
            types.append(t)
    return types


def _fetch_sitemap(page, base_url: str) -> list[str]:
    parsed = urlparse.urlparse(base_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    candidates: list[str] = []
    try:
        r = page.context.request.get(f"{root}/robots.txt", timeout=config.SITEMAP_TIMEOUT_MS)
        if r.ok:
            for line in r.text().splitlines():
                if line.lower().startswith("sitemap:"):
                    candidates.append(line.split(":", 1)[1].strip())
    except Exception:
        pass
    if not candidates:
        candidates.append(f"{root}/sitemap.xml")

    urls: list[str] = []
    for sm in candidates[:2]:
        try:
            r = page.context.request.get(sm, timeout=config.SITEMAP_TIMEOUT_MS)
            if not r.ok:
                continue
            soup = BeautifulSoup(r.text(), "xml")
            for loc in soup.find_all("loc"):
                u = loc.get_text(strip=True)
                if u:
                    urls.append(u)
                if len(urls) >= config.SITEMAP_URL_CAP:
                    break
        except Exception:
            continue
        if len(urls) >= config.SITEMAP_URL_CAP:
            break
    return urls[: config.SITEMAP_URL_CAP]
