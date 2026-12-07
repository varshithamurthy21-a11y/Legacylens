"""Claude review pass: logic flaws, hallucinated APIs, AI anti-patterns, and triage of static findings."""
from __future__ import annotations

import json
import os
import re

from .models import DiffFile, Finding

DEFAULT_MODEL = os.getenv("PRG_MODEL", "claude-sonnet-5-5")
GEMINI_MODEL = os.getenv("PRG_GEMINI_MODEL", "gemini-3.5-flash")
MAX_DIFF_CHARS = int(os.getenv("PRG_MAX_DIFF_CHARS", "80000"))

SYSTEM = """You are PR Guardian, a meticulous senior reviewer for pull requests that were often written with AI help.
Find real problems a human reviewer would otherwise waste time on. Be precise and skeptical; do not nitpick style.

Look specifically for:
1. LOGIC FLAWS: off-by-one, inverted/missing conditions, wrong operator, unhandled None/empty input, wrong units,
   integer/float mistakes, race conditions, resource leaks, broken error handling, code paths that can never run.
2. HALLUCINATED APIs: calls to functions, methods, parameters or config keys that do not exist in the library
   version being used (e.g. `requests.get_json()`, `pd.read_excel(sheet=...)`), and imports of modules that don't exist.
3. SECURITY: injection, authn/authz gaps, secrets, unsafe deserialization, SSRF, path traversal, missing input validation.
4. AI-GENERATED ANTI-PATTERNS: elided code ("... rest of code"), fake/stub implementations that return hard-coded values,
   over-broad try/except hiding errors, tests that assert nothing or mock away the code under test, duplicated
   logic, comments that contradict the code, confident-looking code that doesn't match the PR's apparent intent.

Only report issues in ADDED lines (marked with +). Use the line numbers shown at the left of the diff.
Do not repeat issues already listed under STATIC FINDINGS, but DO tell us which of those are false positives.
Respond with JSON only, no prose, matching exactly:
{"summary": "<2-3 sentence overall assessment>",
 "findings": [{"file": "...", "line": 0, "severity": "critical|high|medium|low",
               "category": "logic|hallucinated-api|security|ai-antipattern",
               "title": "<short>", "detail": "<why it is wrong, concretely>", "suggestion": "<how to fix>"}],
 "false_positives": [{"rule_id": "...", "file": "...", "line": 0, "reason": "..."}]}"""


def build_prompt(files: list[DiffFile], static: list[Finding], dep_summary: str, pr_title: str = "", pr_body: str = "") -> str:
    diff_parts, used = [], 0
    for f in files:
        block = f"### {f.path}{' (new file)' if f.is_new else ''}\n```diff\n{f.patch}\n```\n"
        if used + len(block) > MAX_DIFF_CHARS:
            diff_parts.append(f"### {f.path}\n(omitted: diff too large)\n")
            continue
        diff_parts.append(block)
        used += len(block)
    static_txt = "\n".join(f"- [{x.rule_id}] {x.file}:{x.line} {x.severity} — {x.title}" for x in static) or "(none)"
    return (f"PR TITLE: {pr_title or '(unknown)'}\nPR DESCRIPTION:\n{(pr_body or '(none)')[:3000]}\n\n"
            f"DEPENDENCY VERIFICATION:\n{dep_summary or '(no new dependencies)'}\n\n"
            f"STATIC FINDINGS (already reported):\n{static_txt}\n\nDIFF:\n" + "\n".join(diff_parts))


def parse_response(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return {"summary": "Claude returned no parseable JSON.", "findings": [], "false_positives": []}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"summary": "Claude returned malformed JSON.", "findings": [], "false_positives": []}
    data.setdefault("findings", []); data.setdefault("false_positives", []); data.setdefault("summary", "")
    return data


class ClaudeReviewer:
    def __init__(self, model: str = DEFAULT_MODEL, client=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client
        self.model = model

    def complete(self, prompt: str) -> str:
        resp = self.client.messages.create(model=self.model, max_tokens=6000,
                                           system=SYSTEM, messages=[{"role": "user", "content": prompt}])
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")


class GeminiReviewer:
    """Free-tier option: Google Gemini via the google-genai SDK."""

    def __init__(self, model: str = GEMINI_MODEL, client=None):
        if client is None:
            from google import genai
            client = genai.Client(api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
        self.client = client
        self.model = model

    def complete(self, prompt: str) -> str:
        try:
            from google.genai import types
            config = types.GenerateContentConfig(system_instruction=SYSTEM, max_output_tokens=6000,
                                                 response_mime_type="application/json")
        except ImportError:  # fake client in tests
            config = {"system_instruction": SYSTEM}
        resp = self.client.models.generate_content(model=self.model, contents=prompt, config=config)
        return getattr(resp, "text", "") or ""


def pick_reviewer(provider: str | None = None, model: str | None = None):
    """gemini | claude | none. Default: whichever key is present (Gemini first)."""
    provider = (provider or os.getenv("PRG_PROVIDER", "")).lower()
    if not provider:
        provider = "gemini" if (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")) else \
                   "claude" if os.getenv("ANTHROPIC_API_KEY") else "none"
    if provider == "gemini":
        return GeminiReviewer(model=model or GEMINI_MODEL)
    if provider == "claude":
        return ClaudeReviewer(model=model or DEFAULT_MODEL)
    return None


class MockReviewer:
    """Offline stand-in: flags one obvious pattern so the pipeline can be exercised without an API key."""
    model = "mock"

    def complete(self, prompt: str) -> str:
        findings = []
        for m in re.finditer(r"^\s*(\d+) \+.*\brange\(len\((\w+)\)\s*\+\s*1\)", prompt, re.MULTILINE):
            file = re.findall(r"^### (\S+)", prompt[: m.start()], re.MULTILINE)[-1]
            findings.append({"file": file, "line": int(m.group(1)), "severity": "high", "category": "logic",
                             "title": "Off-by-one: loop runs past the end of the list",
                             "detail": f"range(len({m.group(2)}) + 1) yields an index equal to len(), which raises IndexError.",
                             "suggestion": f"Iterate with `for item in {m.group(2)}` or use range(len({m.group(2)}))."})
        return json.dumps({"summary": "Mock review (offline). Run with an API key for a real Claude review.",
                           "findings": findings, "false_positives": []})


VALID_SEV = {"critical", "high", "medium", "low", "info"}


def review(files: list[DiffFile], static: list[Finding], reviewer, dep_summary: str = "",
           pr_title: str = "", pr_body: str = "") -> tuple[list[Finding], str]:
    """Returns (new findings from Claude, summary). Mutates `static` to downgrade confirmed false positives."""
    data = parse_response(reviewer.complete(build_prompt(files, static, dep_summary, pr_title, pr_body)))
    changed = {f.path: f.added_lines for f in files}
    out = []
    for item in data["findings"]:
        path, line = str(item.get("file", "")), item.get("line")
        line = int(line) if str(line).isdigit() else None
        if path not in changed:
            continue  # guard against the model citing files outside the diff
        sev = str(item.get("severity", "medium")).lower()
        out.append(Finding("claude", f"claude-{item.get('category', 'review')}", sev if sev in VALID_SEV else "medium",
                           str(item.get("category", "logic")), path, line, str(item.get("title", ""))[:200],
                           str(item.get("detail", "")), str(item.get("suggestion", ""))))
    for fp in data["false_positives"]:
        for s in static:
            if s.rule_id == fp.get("rule_id") and s.file == fp.get("file") and s.line == fp.get("line") \
                    and s.category not in ("secrets", "hallucinated-dependency"):   # never auto-dismiss these
                s.detail += f"\n\n_Claude thinks this is a false positive: {fp.get('reason', '')}_"
                s.severity = "info"
    return out, str(data["summary"])
