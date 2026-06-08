"""Capsolver HTTP client (reCAPTCHA v2 + Cloudflare Turnstile).

When a CAPTCHA page is hit on Google SERP (`/sorry/...`) or a competitor site
(Cloudflare Turnstile, occasionally reCAPTCHA v2), the page renders a widget
with a sitekey. This module submits that sitekey to capsolver.com via their
createTask / getTaskResult API and returns the solved token. Callers inject the
token back into the page and submit the challenge form.

Disabled when `config.CAPSOLVER_API_KEY` is empty — the caller is responsible
for checking `config.CAPSOLVER_ENABLED` before invoking solver functions.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

import config

log = logging.getLogger(__name__)


class CapsolverError(Exception):
    """Raised when capsolver returns an error or polling times out."""


def _post(path: str, payload: dict) -> dict:
    url = f"{config.CAPSOLVER_API_BASE}{path}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        # capsolver returns its structured {errorId, errorDescription} on 4xx
        # too — read the body and let the JSON-decode path surface the real
        # error instead of a generic "HTTP 400".
        body = err.read().decode("utf-8", errors="replace") if err.fp else ""
    except urllib.error.URLError as err:
        raise CapsolverError(f"network error: {err}") from err
    except (TimeoutError, OSError) as err:
        # CAPSOLVER-001: socket.timeout during r.read() and other low-level
        # OSErrors bubble out as TimeoutError/OSError, not URLError. Without
        # this, callers that only catch CapsolverError would crash mid-poll.
        raise CapsolverError(f"network error: {type(err).__name__}: {err}") from err
    try:
        return json.loads(body)
    except json.JSONDecodeError as err:
        raise CapsolverError(f"non-JSON response: {body[:200]}") from err


def _create_task(task: dict) -> str:
    if not config.CAPSOLVER_API_KEY:
        raise CapsolverError("CAPSOLVER_API_KEY is not set")
    resp = _post("/createTask", {"clientKey": config.CAPSOLVER_API_KEY, "task": task})
    if resp.get("errorId"):
        raise CapsolverError(f"createTask: {resp.get('errorDescription') or resp}")
    task_id = resp.get("taskId")
    if not task_id:
        raise CapsolverError(f"createTask: no taskId in {resp}")
    return task_id


def _await_solution(task_id: str) -> dict:
    deadline = time.monotonic() + config.CAPSOLVER_TIMEOUT_S
    while time.monotonic() < deadline:
        resp = _post(
            "/getTaskResult",
            {"clientKey": config.CAPSOLVER_API_KEY, "taskId": task_id},
        )
        if resp.get("errorId"):
            raise CapsolverError(f"getTaskResult: {resp.get('errorDescription') or resp}")
        if resp.get("status") == "ready":
            return resp.get("solution") or {}
        time.sleep(config.CAPSOLVER_POLL_INTERVAL_S)
    raise CapsolverError(f"timed out after {config.CAPSOLVER_TIMEOUT_S}s")


def solve_recaptcha_v2(website_url: str, website_key: str, invisible: bool = False) -> str:
    """Return the gRecaptchaResponse token for a reCAPTCHA v2 widget."""
    task = {
        "type": "ReCaptchaV2TaskProxyLess",
        "websiteURL": website_url,
        "websiteKey": website_key,
        "isInvisible": bool(invisible),
    }
    log.info("capsolver: creating reCAPTCHA v2 task for %s", website_url)
    task_id = _create_task(task)
    sol = _await_solution(task_id)
    token = sol.get("gRecaptchaResponse")
    if not token:
        raise CapsolverError(f"reCAPTCHA v2: no token in solution {sol}")
    return token


def solve_turnstile(
    website_url: str,
    website_key: str,
    action: str | None = None,
    cdata: str | None = None,
) -> dict:
    """Return `{token, userAgent}` for a Cloudflare Turnstile widget.

    `userAgent` is supplied by capsolver and should ideally be set on the
    browser context for the token to validate — the caller decides whether
    to honour it.
    """
    task: dict = {
        "type": "AntiTurnstileTaskProxyLess",
        "websiteURL": website_url,
        "websiteKey": website_key,
    }
    metadata: dict = {}
    if action:
        metadata["action"] = action
    if cdata:
        metadata["cdata"] = cdata
    if metadata:
        task["metadata"] = metadata
    log.info("capsolver: creating Turnstile task for %s", website_url)
    task_id = _create_task(task)
    sol = _await_solution(task_id)
    token = sol.get("token")
    if not token:
        raise CapsolverError(f"Turnstile: no token in solution {sol}")
    return {"token": token, "userAgent": sol.get("userAgent", "")}
