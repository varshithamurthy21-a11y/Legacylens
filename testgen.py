"""Characterization ("golden master") test generation for Python functions.

Loop: Claude writes pytest tests -> we RUN them against the real code -> failing tests are
sent back to Claude to correct the *expected values* (the code is the source of truth) ->
anything still failing after N attempts is pruned. What's left is a test file that passes
today and will go red the moment a refactor changes behaviour.

NOTE: generated tests execute the target repository's code. Run on code you trust,
or inside a container/virtualenv.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .graph import DependencyMap
from .llm import extract_code_block

SYSTEM = (
    "You write pytest CHARACTERIZATION tests for legacy Python code. Their job is to lock down "
    "the code's CURRENT behaviour before a refactor — not to judge whether it is correct. "
    "If behaviour looks like a bug, still assert the current result and add a comment "
    "`# NOTE: locks current behaviour (possible bug: ...)`. Output exactly one ```python code block."
)

WRITE_TEMPLATE = """TASK: WRITE_TESTS
MODULE_IMPORT: {module}
FUNCTION_NAME: {qualname}

### Target ({kind}) — file {file}
```python
{source}
```

### Module-level imports in that file (mock these if they touch network/disk/time/randomness)
{imports}

### Helpers it calls (for understanding only)
{callees}

Rules:
- Import with `from {module} import {import_name}`.
- 4-8 focused tests: typical inputs, boundaries (0, empty, None, negative, large), and error paths
  with `pytest.raises` where the code raises.
- Work out expected values by carefully tracing the code. Use exact values; use pytest.approx for floats.
- No network, no real files outside `tmp_path`; use `monkeypatch` for time, randomness, env vars, I/O.
- Prefer `@pytest.mark.parametrize` for similar cases. Give tests descriptive names.
- Tests must be independent and deterministic."""

FIX_TEMPLATE = """TASK: FIX_TESTS
MODULE_IMPORT: {module}
FUNCTION_NAME: {qualname}

Some of your tests failed when run against the REAL code. The code is the source of truth:
fix the TESTS (expected values, setup, imports), never assume the code is wrong.
If a failure shows the actual value, use that actual value as the expectation.

### Target source
```python
{source}
```

### Your test file
```python
{tests}
```

### pytest output
```
{output}
```

Return the full corrected test file in one ```python code block."""


@dataclass
class TestGenResult:
    __test__ = False  # stop pytest from collecting this class
    function: str
    path: Path | None
    passed: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    attempts: int = 0
    log: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.passed)


def _run_pytest(test_file: Path, repo_root: Path, timeout: int = 120) -> tuple[dict[str, str], list[str], str]:
    """Run one test file. Returns (failures {name: message}, passed names, raw output)."""
    with tempfile.TemporaryDirectory() as tmp:
        xml_path = Path(tmp) / "report.xml"
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join([str(repo_root), env.get("PYTHONPATH", "")])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        cmd = [sys.executable, "-m", "pytest", str(test_file), "-q", "-p", "no:cacheprovider",
               "-o", "addopts=", f"--junitxml={xml_path}", "--tb=short", "--rootdir", str(repo_root)]
        try:
            proc = subprocess.run(cmd, cwd=repo_root, env=env, capture_output=True, text=True, timeout=timeout)
            output = proc.stdout + proc.stderr
        except subprocess.TimeoutExpired:
            return {"<timeout>": f"pytest timed out after {timeout}s"}, [], "TIMEOUT"
        failures, passed = {}, []
        if xml_path.exists():
            for case in ET.parse(xml_path).iter("testcase"):
                name = case.get("name", "")
                bad = case.find("failure") if case.find("failure") is not None else case.find("error")
                if bad is not None:
                    failures[name or "<collection>"] = (bad.get("message") or bad.text or "")[:500]
                elif case.find("skipped") is None:
                    passed.append(name)
        if not passed and not failures:
            failures["<collection>"] = output[-1500:]
        return failures, passed, output


def _prune_tests(code: str, failing: set[str]) -> tuple[str, list[str]]:
    """Remove failing test functions (parametrized ids collapse to the function name)."""
    base = {re.sub(r"\[.*\]$", "", n) for n in failing}
    tree = ast.parse(code)
    removed = []

    def keep(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in base:
            removed.append(node.name)
            return False
        return True

    tree.body = [n for n in tree.body if keep(n)]
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            node.body = [n for n in node.body if keep(n)] or [ast.Pass()]
    return ast.unparse(tree) + "\n", removed


class TestGenerator:
    __test__ = False

    def __init__(self, dep: DependencyMap, llm, out_dir: str | Path | None = None, max_attempts: int = 3):
        self.dep = dep
        self.repo = dep.repo
        self.llm = llm
        self.out_dir = Path(out_dir) if out_dir else self.repo.root / "tests_legacylens"
        self.max_attempts = max_attempts

    def _prompt(self, f) -> str:
        mod = self.repo.modules[f.module]
        callees = [self.repo.get_function(c) for c in self.dep.callees(f.id)][:5]
        if f.class_name:  # test the whole class so constructor setup is visible
            cls_fns = [x for x in mod.functions if x.class_name == f.class_name]
            source = "\n\n".join(x.source for x in cls_fns)
            kind, import_name = f"method {f.qualname} (whole class shown; focus tests on this method)", f.class_name
        else:
            source, kind, import_name = f.source, "function", f.name
        return WRITE_TEMPLATE.format(
            module=f.module, qualname=f.qualname, kind=kind, file=f.file, source=source,
            import_name=import_name,
            imports="\n".join(f"- {i}" for i in sorted(set(mod.imports))) or "(none)",
            callees="\n\n".join(f"```python\n{c.source}\n```" for c in callees if c) or "(none)",
        )

    def generate(self, fid: str) -> TestGenResult:
        f = self.repo.get_function(fid)
        if f is None:
            raise KeyError(f"Unknown function: {fid}")
        if f.language != "python":
            raise ValueError("Test generation currently supports Python functions only")
        res = TestGenResult(function=f.id, path=None)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"\W+", "_", f"{f.module}_{f.qualname}").strip("_").lower()
        path = self.out_dir / f"test_{safe}.py"

        code = extract_code_block(self.llm.complete(SYSTEM, self._prompt(f)))
        failures, passed, output = {}, [], ""
        for attempt in range(1, self.max_attempts + 1):
            res.attempts = attempt
            path.write_text(code)
            failures, passed, output = _run_pytest(path, self.repo.root)
            res.log.append(f"attempt {attempt}: {len(passed)} passed, {len(failures)} failed")
            if not failures:
                break
            if attempt < self.max_attempts:
                code = extract_code_block(self.llm.complete(SYSTEM, FIX_TEMPLATE.format(
                    module=f.module, qualname=f.qualname, source=f.source,
                    tests=code, output=output[-6000:])))

        if failures:
            if "<collection>" in failures or "<timeout>" in failures:
                path.unlink(missing_ok=True)
                res.log.append("could not produce an importable/passing test file; removed it")
                res.pruned = list(failures)
                return res
            code, removed = _prune_tests(code, set(failures))
            res.pruned = removed
            path.write_text(code)
            failures, passed, _ = _run_pytest(path, self.repo.root)
            res.log.append(f"after pruning {len(removed)} failing test(s): {len(passed)} passed, {len(failures)} failed")
            if failures or not passed:
                path.unlink(missing_ok=True)
                res.log.append("removed test file (nothing reliable left)")
                return res
        res.passed = passed
        res.path = path
        return res
