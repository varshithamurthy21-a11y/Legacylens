"""Render results as a PR comment (Markdown), JSON, and GitHub Actions annotations."""
from __future__ import annotations

import json

from .deps import Dependency
from .models import SEVERITY_ICON, SEVERITY_ORDER, Finding

MARKER = "<!-- pr-guardian -->"


def verdict(findings: list[Finding], fail_on: str) -> tuple[str, bool]:
    threshold = SEVERITY_ORDER[fail_on]
    blocking = [f for f in findings if f.rank >= threshold]
    if blocking:
        return f"❌ **{len(blocking)} blocking issue(s)** at `{fail_on}` severity or above. Please fix before review.", True
    if any(f.rank >= SEVERITY_ORDER["low"] for f in findings):
        return "⚠️ **No blocking issues**, but there are things worth a look.", False
    return "✅ **No issues found.** Ready for human review.", False


def _loc(f: Finding, link_base: str | None) -> str:
    text = f"{f.file}:{f.line}" if f.line else f.file
    return f"[`{text}`]({link_base}/{f.file}#L{f.line})" if link_base and f.line else f"`{text}`"


def to_markdown(findings: list[Finding], deps: list[Dependency], summary: str, fail_on: str,
                notes: list[str], link_base: str | None = None) -> str:
    findings = sorted(findings, key=lambda f: (-f.rank, f.file, f.line or 0))
    text, _ = verdict(findings, fail_on)
    counts = {s: sum(1 for f in findings if f.severity == s) for s in SEVERITY_ORDER}
    out = [MARKER, "## 🛡️ PR Guardian", "", text, "",
           " · ".join(f"{SEVERITY_ICON[s]} {s}: **{n}**" for s, n in counts.items() if n) or "No findings.", ""]
    if summary:
        out += ["> " + summary.replace("\n", "\n> "), ""]
    if deps:
        out += ["<details><summary>📦 <b>New dependencies verified</b> (" + str(len(deps)) + ")</summary>", "",
                "| Package | Registry | Status | Notes |", "|---|---|---|---|"]
        out += [f"| `{d.name}`{' ==' + d.version if d.version else ''} | {d.ecosystem} | {d.status} | {', '.join(d.notes) or ''} |"
                for d in deps]
        out += ["", "</details>", ""]
    visible = [f for f in findings if f.severity != "info"]
    if visible:
        out += ["| Sev | Where | Issue | Found by |", "|---|---|---|---|"]
        out += [f"| {SEVERITY_ICON[f.severity]} | {_loc(f, link_base)} | {f.title} | {f.tool} |" for f in visible]
        out += ["", "<details><summary><b>Details & fixes</b></summary>", ""]
        for i, f in enumerate(visible, 1):
            out += [f"**{i}. {SEVERITY_ICON[f.severity]} {f.title}** — {_loc(f, link_base)} · `{f.rule_id}` · {f.category}"]
            if f.detail:
                out.append(f"{f.detail}")
            if f.suggestion:
                out.append(f"💡 {f.suggestion}")
            out.append("")
        out += ["</details>", ""]
    info = [f for f in findings if f.severity == "info"]
    if info:
        out += ["<details><summary>ℹ️ Informational / likely false positives (" + str(len(info)) + ")</summary>", ""]
        out += [f"- {_loc(f, link_base)} {f.title} (`{f.rule_id}`) {f.detail.strip()}" for f in info]
        out += ["", "</details>", ""]
    out += [f"<sub>{' · '.join(notes)} · suppress a line with a `prg-ignore` comment</sub>"]
    return "\n".join(out)


def to_json(findings: list[Finding], deps: list[Dependency], summary: str) -> str:
    return json.dumps({"summary": summary, "findings": [f.to_dict() for f in findings],
                       "dependencies": [{**d.__dict__} for d in deps]}, indent=2)


def annotations(findings: list[Finding]) -> str:
    """GitHub workflow commands: inline annotations on the PR's 'Files changed' tab."""
    level = {"critical": "error", "high": "error", "medium": "warning", "low": "notice"}
    lines = []
    for f in findings:
        if f.severity == "info":
            continue
        msg = (f.detail + (" — " + f.suggestion if f.suggestion else "")).replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        title = f"[{f.severity}] {f.title}".replace(",", ";").replace("::", ":")
        loc = f"file={f.file}" + (f",line={f.line}" if f.line else "")
        lines.append(f"::{level[f.severity]} {loc},title={title}::{msg}")
    return "\n".join(lines)
