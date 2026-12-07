"""PR Guardian CLI.

Locally:
    python -m pr_guardian --diff examples/ai_generated_pr.diff --offline --mock-llm
    git diff main...HEAD | python -m pr_guardian --diff -
    python -m pr_guardian --git main...HEAD

In GitHub Actions (see .github/workflows/pr-guardian.yml) it reads the PR from the event,
downloads the diff, posts/updates one sticky comment, adds inline annotations, and exits 1
if anything reaches --fail-on severity.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .deps import RegistryClient, extract_dependencies, verify_dependencies
from .diff_parser import parse_diff
from .llm_review import MockReviewer, pick_reviewer, review
from .models import SEVERITY_ORDER
from .report import annotations, to_json, to_markdown, verdict
from .rules import run_rules
from .semgrep_runner import run_semgrep

IGNORE_PATHS = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", ".min.js", ".map", ".snap")


def run(diff_text: str, repo_root: str = ".", offline: bool = False, reviewer=None, semgrep: bool = True,
        pr_title: str = "", pr_body: str = "", registry=None):
    files = [f for f in parse_diff(diff_text) if not f.path.endswith(IGNORE_PATHS)]
    notes = [f"{len(files)} file(s), {sum(len(f.added) for f in files)} added line(s)"]

    findings = run_rules(files)
    deps = extract_dependencies(files, repo_root)
    client = None if offline else (registry or RegistryClient())
    findings += verify_dependencies(deps, client)
    notes.append(f"{len(deps)} new dependenc{'y' if len(deps) == 1 else 'ies'}" + (" (offline: not verified)" if offline else ""))

    if semgrep:
        sg, note = run_semgrep(files, repo_root)
        findings += sg
        notes.append(note)

    summary = ""
    if reviewer is not None and files:
        dep_summary = "\n".join(f"- {d.ecosystem}:{d.name} -> {d.status} {', '.join(d.notes)}" for d in deps)
        try:
            ai, summary = review(files, findings, reviewer, dep_summary, pr_title, pr_body)
            findings += ai
            notes.append(f"AI review ({getattr(reviewer, 'model', '')}): {len(ai)} finding(s)")
        except Exception as exc:  # never let the LLM step break the whole check
            notes.append(f"AI review failed: {exc.__class__.__name__}: {str(exc)[:120]}")
    else:
        notes.append("AI review skipped")

    # de-duplicate same file/line/title across tools
    seen, unique = set(), []
    for f in sorted(findings, key=lambda f: -f.rank):
        key = (f.file, f.line, f.title.lower()[:60])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique, deps, summary, notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pr_guardian", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--diff", help="path to a unified diff, or - for stdin")
    src.add_argument("--git", help="git range to diff, e.g. main...HEAD")
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--offline", action="store_true", help="skip registry lookups (PyPI/npm/OSV)")
    ap.add_argument("--no-llm", action="store_true", help="skip the Claude review")
    ap.add_argument("--mock-llm", action="store_true", help="offline fake reviewer, for demos/tests")
    ap.add_argument("--no-semgrep", action="store_true")
    ap.add_argument("--provider", choices=["gemini", "claude", "none"], help="AI reviewer (default: whichever API key is set)")
    ap.add_argument("--model", help="model name for the chosen provider")
    ap.add_argument("--fail-on", default=os.getenv("PRG_FAIL_ON", "high"), choices=list(SEVERITY_ORDER))
    ap.add_argument("--markdown", help="write the report to this file")
    ap.add_argument("--json", help="write machine-readable results to this file")
    ap.add_argument("--comment", action="store_true", help="post/update the PR comment (GitHub Actions)")
    ap.add_argument("--annotations", action="store_true", help="emit GitHub inline annotations")
    a = ap.parse_args(argv)

    ctx, gh = {}, None
    if a.diff:
        diff_text = sys.stdin.read() if a.diff == "-" else Path(a.diff).read_text()
    elif a.git:
        diff_text = subprocess.run(["git", "diff", "--unified=3", a.git], cwd=a.repo_root,
                                   capture_output=True, text=True, check=True).stdout
    else:
        from .github import GitHub, event_context
        ctx = event_context()
        if not ctx.get("number"):
            ap.error("no --diff/--git given and not running on a pull_request event")
        gh = GitHub(os.environ["GITHUB_TOKEN"], ctx["repo"])
        diff_text = gh.pr_diff(ctx["number"])

    reviewer = None
    if a.mock_llm:
        reviewer = MockReviewer()
    elif not a.no_llm:
        reviewer = pick_reviewer(a.provider, a.model)
        if reviewer is None:
            print("No GEMINI_API_KEY or ANTHROPIC_API_KEY set — skipping the AI review", file=sys.stderr)

    findings, deps, summary, notes = run(diff_text, a.repo_root, a.offline, reviewer, not a.no_semgrep,
                                         ctx.get("title", ""), ctx.get("body", ""))
    link = f"{ctx['server']}/{ctx['repo']}/blob/{ctx['head_sha']}" if ctx.get("head_sha") else None
    md = to_markdown(findings, deps, summary, a.fail_on, notes, link)
    _, failed = verdict(findings, a.fail_on)

    if a.markdown:
        Path(a.markdown).write_text(md)
    if a.json:
        Path(a.json).write_text(to_json(findings, deps, summary))
    if a.annotations:
        print(annotations(findings))
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(md + "\n")
    if a.comment and gh:
        print(f"PR comment {gh.upsert_comment(ctx['number'], md)}", file=sys.stderr)
    if not (a.markdown or a.annotations):
        print(md)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
