"""Provider-agnostic LLM client: Gemini or Claude, selected via config.AI_PROVIDER.

Both expose .text(prompt, json_output=, temperature=) and retry on transient
errors. SDKs are imported lazily so the pure modules and their unit tests do not
require either SDK to be installed.
"""
from __future__ import annotations

import re
import time

import config


class GeminiClient:
    def __init__(self, api_key: str | None = None, model: str | None = None):
        from google import genai  # lazy import

        key = api_key or config.GEMINI_API_KEY
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (see .env).")
        self._client = genai.Client(api_key=key)
        self.model = model or config.GEMINI_MODEL

    def text(self, prompt: str, *, json_output: bool = False, temperature: float = 0.7) -> str:
        from google.genai import types

        cfg = types.GenerateContentConfig(temperature=temperature)
        if json_output:
            cfg.response_mime_type = "application/json"
        last: Exception | None = None
        for attempt in range(4):
            try:
                resp = self._client.models.generate_content(
                    model=self.model, contents=prompt, config=cfg
                )
                return (resp.text or "").strip()
            except Exception as err:  # transient (429/503) -> back off and retry
                last = err
                time.sleep(2 ** attempt)
        raise RuntimeError(f"Gemini request failed after retries: {last}")


class ClaudeClient:
    def __init__(self, api_key: str | None = None, model: str | None = None):
        import anthropic  # lazy import

        key = api_key or config.ANTHROPIC_API_KEY
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set (see .env).")
        self._client = anthropic.Anthropic(api_key=key)
        self.model = model or config.CLAUDE_MODEL

    def text(self, prompt: str, *, json_output: bool = False, temperature: float = 0.7) -> str:
        system = (
            "Output only valid minified JSON — no markdown, no code fences, no preamble."
            if json_output
            else "Return only the requested content, with no preamble."
        )
        last: Exception | None = None
        for attempt in range(4):
            try:
                msg = self._client.messages.create(
                    model=self.model,
                    max_tokens=1024,
                    temperature=temperature,
                    system=system,
                    messages=[{"role": "user", "content": prompt}],
                )
                out = "".join(
                    b.text for b in msg.content if getattr(b, "type", "") == "text"
                ).strip()
                return _strip_fences(out) if json_output else out
            except Exception as err:
                last = err
                time.sleep(2 ** attempt)
        raise RuntimeError(f"Claude request failed after retries: {last}")


def _strip_fences(text: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    return m.group(1).strip() if m else text.strip()


def make_client():
    """Build the LLM client selected by config.AI_PROVIDER ('gemini' | 'claude')."""
    if (config.AI_PROVIDER or "gemini").lower() == "claude":
        return ClaudeClient()
    return GeminiClient()
