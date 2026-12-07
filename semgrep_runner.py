"""Optional Semgrep pass (runs only if the `semgrep` CLI is installed). Keeps findings on changed lines."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .models import DiffFile, Finding

SEV = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}


def semgrep_available() -> bool:
    return shutil.which("semgrep") is not None


def run_semgrep(files: list[DiffFile], repo_root: str | Path = ".", configs: list[str] | None = None,
                timeout: int = 300) -> tuple[list[Finding], str]:
    if not semgrep_available():
        return [], "semgrep not installed (skipped)"
    root = Path(repo_root)
    targets = [f.path for f in files if (root / f.path).is_file()]
    if not targets:
        return [], "no files on disk to scan"
    configs = configs or os.getenv("PRG_SEMGREP_CONFIG", "p/default").split(",")
    cmd = ["semgrep", "scan", "--json", "--quiet", "--metrics=off", *sum((["--config", c] for c in configs), []), *targets]
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)
        data = json.loads(proc.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return [], f"semgrep failed: {exc}"
    changed = {f.path: f.added_lines for f in files}
    out = []
    for r in data.get("results", []):
        path, line = r.get("path"), r.get("start", {}).get("line")
        if line not in changed.get(path, set()):
            continue  # only report on lines this PR touched
        extra = r.get("extra", {})
        out.append(Finding("semgrep", r.get("check_id", "semgrep").split(".")[-1], SEV.get(extra.get("severity"), "low"),
                           "security", path, line, extra.get("message", "")[:180].split("\n")[0],
                           f"`{extra.get('lines', '').strip()[:160]}`", extra.get("fix", "") or ""))
    return out, f"semgrep: {len(out)} finding(s) on changed lines"
