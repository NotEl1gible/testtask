"""Offline tests for the capsolver client.

Monkeypatch the internal `_post` so the real createTask / getTaskResult HTTP
calls are never made — we only verify task-payload shape, polling, and error
propagation.
"""
import pytest

import capsolver
import config


@pytest.fixture(autouse=True)
def _fast_polling(monkeypatch):
    monkeypatch.setattr(config, "CAPSOLVER_API_KEY", "test-key")
    monkeypatch.setattr(config, "CAPSOLVER_POLL_INTERVAL_S", 0.0)
    monkeypatch.setattr(config, "CAPSOLVER_TIMEOUT_S", 1.0)


def _fake_post(script):
    """Return a `_post` stub that records calls and replays the given script."""
    calls = []
    iterator = iter(script)

    def fake(path, payload):
        calls.append((path, payload))
        try:
            return next(iterator)
        except StopIteration as err:
            raise AssertionError(f"unexpected extra _post({path})") from err

    return calls, fake


def test_solve_recaptcha_v2_round_trip(monkeypatch):
    calls, fake = _fake_post([
        {"errorId": 0, "taskId": "task-1"},
        {"errorId": 0, "status": "processing"},
        {"errorId": 0, "status": "ready", "solution": {"gRecaptchaResponse": "TOKEN"}},
    ])
    monkeypatch.setattr(capsolver, "_post", fake)

    token = capsolver.solve_recaptcha_v2("https://google.com/sorry", "SITEKEY")

    assert token == "TOKEN"
    assert calls[0][0] == "/createTask"
    assert calls[0][1]["clientKey"] == "test-key"
    assert calls[0][1]["task"] == {
        "type": "ReCaptchaV2TaskProxyLess",
        "websiteURL": "https://google.com/sorry",
        "websiteKey": "SITEKEY",
        "isInvisible": False,
    }
    assert calls[1][0] == "/getTaskResult"
    assert calls[1][1] == {"clientKey": "test-key", "taskId": "task-1"}


def test_solve_turnstile_returns_token_and_useragent(monkeypatch):
    _, fake = _fake_post([
        {"errorId": 0, "taskId": "task-2"},
        {"errorId": 0, "status": "ready",
         "solution": {"token": "CF-TOKEN", "userAgent": "UA/1.0"}},
    ])
    monkeypatch.setattr(capsolver, "_post", fake)

    sol = capsolver.solve_turnstile("https://aff.example/page", "0xKEY", action="login")

    assert sol == {"token": "CF-TOKEN", "userAgent": "UA/1.0"}


def test_turnstile_task_includes_metadata_when_action_or_cdata(monkeypatch):
    calls, fake = _fake_post([
        {"errorId": 0, "taskId": "t"},
        {"errorId": 0, "status": "ready", "solution": {"token": "x"}},
    ])
    monkeypatch.setattr(capsolver, "_post", fake)

    capsolver.solve_turnstile("https://x.test", "K", action="login", cdata="ABC")

    assert calls[0][1]["task"]["metadata"] == {"action": "login", "cdata": "ABC"}


def test_create_task_error_is_raised(monkeypatch):
    _, fake = _fake_post([{"errorId": 1, "errorDescription": "ERROR_KEY_DOES_NOT_EXIST"}])
    monkeypatch.setattr(capsolver, "_post", fake)

    with pytest.raises(capsolver.CapsolverError, match="ERROR_KEY_DOES_NOT_EXIST"):
        capsolver.solve_recaptcha_v2("https://x.test", "K")


def test_get_result_error_is_raised(monkeypatch):
    _, fake = _fake_post([
        {"errorId": 0, "taskId": "t"},
        {"errorId": 12, "errorDescription": "ERROR_CAPTCHA_UNSOLVABLE"},
    ])
    monkeypatch.setattr(capsolver, "_post", fake)

    with pytest.raises(capsolver.CapsolverError, match="ERROR_CAPTCHA_UNSOLVABLE"):
        capsolver.solve_recaptcha_v2("https://x.test", "K")


def test_polling_times_out(monkeypatch):
    def fake(path, payload):
        if path == "/createTask":
            return {"errorId": 0, "taskId": "t"}
        return {"errorId": 0, "status": "processing"}

    monkeypatch.setattr(capsolver, "_post", fake)
    monkeypatch.setattr(config, "CAPSOLVER_TIMEOUT_S", 0.01)

    with pytest.raises(capsolver.CapsolverError, match="timed out"):
        capsolver.solve_recaptcha_v2("https://x.test", "K")


def test_missing_api_key_raises():
    # Override the autouse fixture for this single test.
    original = config.CAPSOLVER_API_KEY
    config.CAPSOLVER_API_KEY = ""
    try:
        with pytest.raises(capsolver.CapsolverError, match="CAPSOLVER_API_KEY"):
            capsolver.solve_recaptcha_v2("https://x.test", "K")
    finally:
        config.CAPSOLVER_API_KEY = original
