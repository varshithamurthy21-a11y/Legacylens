"""LLM providers for LegacyLens: Gemini (free tier), Ollama (local, no key), Claude, and an offline mock.

Pick one with LLM_PROVIDER in .env:  gemini | ollama | claude | mock
"""
from __future__ import annotations

import os
import re

PROVIDERS = {
    # name: (label, default model, env var for model override)
    "gemini": ("Google Gemini (free tier)", "gemini-3.5-flash", "GEMINI_MODEL"),
    "ollama": ("Ollama (runs on this computer)", "qwen2.5-coder:7b", "OLLAMA_MODEL"),
    "claude": ("Anthropic Claude", "claude-sonnet-5-5", "LEGACYLENS_MODEL"),
    "mock": ("Offline demo (no AI)", "", ""),
}


def default_provider() -> str:
    p = os.getenv("LLM_PROVIDER", "").strip().lower()
    if p in PROVIDERS:
        return p
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "claude"
    return "mock"


def default_model(provider: str) -> str:
    _, model, env = PROVIDERS[provider]
    return os.getenv(env, model) if env else model


# kept for older imports
DEFAULT_MODEL = default_model("claude")


class LLMError(RuntimeError):
    """An AI-provider problem explained in plain words (shown in the UI instead of a traceback)."""


ClaudeError = LLMError  # backwards-compatible name


# ---------------------------------------------------------------- Gemini
class GeminiLLM:
    def __init__(self, model: str | None = None, max_tokens: int = 4096, client=None):
        self.model = model or default_model("gemini")
        self.max_tokens = max_tokens
        self.name = f"Gemini ({self.model})"
        if client is not None:
            self.client = client
            return
        try:
            from google import genai
        except ImportError as exc:
            raise LLMError("Install the Gemini SDK first:  pip install google-genai") from exc
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key:
            raise LLMError("Add GEMINI_API_KEY to your .env file. Get a free key at aistudio.google.com → Get API key.")
        self.client = genai.Client(api_key=key)

    def complete(self, system: str, prompt: str, temperature: float = 0.2) -> str:
        try:
            from google.genai import types
            config = types.GenerateContentConfig(system_instruction=system, max_output_tokens=self.max_tokens)
        except ImportError:  # only when a fake client is injected in tests
            config = {"system_instruction": system, "max_output_tokens": self.max_tokens}
        try:
            resp = self.client.models.generate_content(model=self.model, contents=prompt, config=config)
        except Exception as exc:
            raise LLMError(_friendly_gemini(exc)) from exc
        text = getattr(resp, "text", None)
        if not text:
            raise LLMError("Gemini returned an empty answer (it may have been blocked by a safety filter). Try again.")
        return text


def _friendly_gemini(exc) -> str:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    detail = str(getattr(exc, "message", None) or exc)
    low = detail.lower()
    if "api key" in low or "api_key" in low or code in (401, 403):
        return "Your Gemini API key was rejected. Check GEMINI_API_KEY in .env (no quotes, no spaces) and restart the app."
    if code == 429 or "quota" in low or "resource_exhausted" in low:
        return ("You've hit the Gemini free-tier limit. Wait a minute (per-minute limit) or until tomorrow "
                "(daily limit), or switch to Ollama in Settings.")
    if code == 404 or "not found" in low:
        return f"Gemini doesn't recognise that model name. Check the model list in Google AI Studio and update the model setting. ({detail[:160]})"
    if isinstance(code, int) and code >= 500:
        return "Gemini is temporarily unavailable. Try again in a minute."
    if "connect" in low or "timed out" in low or "network" in low:
        return "Couldn't reach Gemini. Check your internet connection and try again."
    return f"Gemini error {code or ''}: {detail[:300]}"


# ---------------------------------------------------------------- Ollama (local)
class OllamaLLM:
    """Talks to a local Ollama server (https://ollama.com). Free, private, no API key."""

    def __init__(self, model: str | None = None, host: str | None = None, timeout: int = 600):
        self.model = model or default_model("ollama")
        self.host = (host or os.getenv("OLLAMA_HOST", "http://localhost:11434")).rstrip("/")
        self.timeout = timeout
        self.name = f"Ollama ({self.model})"

    def complete(self, system: str, prompt: str, temperature: float = 0.2) -> str:
        import requests
        try:
            r = requests.post(f"{self.host}/api/chat", timeout=self.timeout, json={
                "model": self.model, "stream": False,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            })
        except requests.exceptions.ConnectionError as exc:
            raise LLMError("Ollama isn't running. Install it from ollama.com, open it, then try again.") from exc
        except requests.exceptions.Timeout as exc:
            raise LLMError("Ollama took too long. Try a smaller model or a smaller function.") from exc
        if r.status_code == 404:
            raise LLMError(f"The model '{self.model}' isn't downloaded. In a terminal run:  ollama pull {self.model}")
        if r.status_code != 200:
            raise LLMError(f"Ollama error {r.status_code}: {r.text[:300]}")
        return r.json().get("message", {}).get("content", "")


# ---------------------------------------------------------------- Claude
class ClaudeLLM:
    def __init__(self, model: str | None = None, max_tokens: int = 4096):
        self.model = model or default_model("claude")
        try:
            import anthropic
        except ImportError as exc:
            raise LLMError("Install the SDK first:  pip install anthropic") from exc
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise LLMError("Add ANTHROPIC_API_KEY to your .env file, or choose another AI provider.")
        self.client = anthropic.Anthropic()
        self.max_tokens = max_tokens
        self.name = f"Claude ({self.model})"

    def complete(self, system: str, prompt: str, temperature: float = 0.2) -> str:
        import anthropic
        try:
            resp = self.client.messages.create(model=self.model, max_tokens=self.max_tokens, system=system,
                                               messages=[{"role": "user", "content": prompt}])
        except anthropic.APIStatusError as exc:
            raise LLMError(_friendly_claude(exc)) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Couldn't reach the Claude API. Check your internet connection and try again.") from exc
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


def _friendly_claude(exc) -> str:
    code = getattr(exc, "status_code", None)
    detail = str(getattr(exc, "message", exc))
    low = detail.lower()
    if code == 401:
        return "Your Claude API key was rejected. Check ANTHROPIC_API_KEY in .env and restart the app."
    if "credit balance" in low or "billing" in low:
        return "Your Claude account has no credits left. Buy credits in the Claude Console, or switch provider in Settings."
    if code == 404:
        return f"Claude doesn't recognise that model name. ({detail})"
    if code == 429:
        return "Too many requests in a short time. Wait a minute and try again."
    if code and code >= 500:
        return "Claude is temporarily unavailable. Try again in a minute."
    return f"Claude API error {code}: {detail}"


_friendly = _friendly_claude  # old name


# ---------------------------------------------------------------- offline mock
class MockLLM:
    """Deterministic stand-in used with --mock and in the test-suite (no API key needed)."""

    name = "Offline demo"

    def complete(self, system: str, prompt: str, temperature: float = 0.2) -> str:
        if "TASK: WRITE_TESTS" in prompt:
            module = re.search(r"MODULE_IMPORT: (\S+)", prompt).group(1)
            func = re.search(r"FUNCTION_NAME: (\S+)", prompt).group(1)
            top = func.split(".")[0]
            return (
                "```python\n"
                f"import {module} as target\n\n\n"
                f"def test_{top.lower()}_exists():\n"
                f"    assert hasattr(target, {top!r})\n"
                "```"
            )
        if "TASK: EXPLAIN_FUNCTION" in prompt:
            func = re.search(r"FUNCTION_NAME: (\S+)", prompt).group(1)
            return (
                f"**Summary:** `{func}` (demo placeholder — choose an AI provider in Settings for a real explanation).\n\n"
                "**Inputs:** see signature.\n\n**Returns:** see source.\n\n"
                "**Side effects:** unknown in demo mode.\n\n**Refactoring risk:** medium."
            )
        if "TASK: ANSWER_QUESTION" in prompt:
            return "Demo answer: the most relevant functions are listed below. Choose an AI provider for a real answer."
        return "Demo mode: choose an AI provider in Settings for a real answer."


def get_llm(mock: bool = False, model: str | None = None, provider: str | None = None):
    provider = "mock" if mock else (provider or default_provider())
    if provider == "gemini":
        return GeminiLLM(model=model or None)
    if provider == "ollama":
        return OllamaLLM(model=model or None)
    if provider == "claude":
        return ClaudeLLM(model=model or None)
    return MockLLM()


def extract_code_block(text: str) -> str:
    """Return the first ```python fenced block, or the whole text if none."""
    match = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL)
    return (match.group(1) if match else text).strip() + "\n"
