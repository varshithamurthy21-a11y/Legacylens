import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pr_guardian.deps import Dependency, RegistryClient, extract_dependencies, typosquat_of, verify_dependencies
from pr_guardian.diff_parser import parse_diff
from pr_guardian.llm_review import MockReviewer, parse_response, review
from pr_guardian.main import main, run
from pr_guardian.report import annotations
from pr_guardian.rules import run_rules

DEMO = (Path(__file__).parent.parent / "examples" / "ai_generated_pr.diff").read_text()
NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------- fake registries
class Resp:
    def __init__(self, code, data=None):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


class FakeSession:
    PYPI = {
        "pyyaml": {"releases": {"5.3": [{"upload_time_iso_8601": "2020-01-06T00:00:00Z"}],
                                "6.0.2": [{"upload_time_iso_8601": "2024-08-06T00:00:00Z"}]}},
        "requests": {"releases": {"2.32.3": [{"upload_time_iso_8601": "2011-02-14T00:00:00Z"}]}},
        "freshpkg": {"releases": {"0.0.1": [{"upload_time_iso_8601": "2026-11-25T00:00:00Z"}]}},
    }
    NPM = {"axios": {"versions": {"1.7.2": {}}, "time": {"created": "2014-08-29T00:00:00Z"}, "dist-tags": {"latest": "1.7.2"}},
           "tiny-lib": {"versions": {"1.0.0": {}}, "time": {"created": "2020-01-01T00:00:00Z"}, "dist-tags": {"latest": "1.0.0"}}}
    DOWNLOADS = {"axios": 50_000_000, "tiny-lib": 12}

    def get(self, url, timeout=None):
        if "pypi.org" in url:
            name = url.split("/pypi/")[1].split("/")[0].lower()
            return Resp(200, self.PYPI[name]) if name in self.PYPI else Resp(404)
        if "api.npmjs.org" in url:
            return Resp(200, {"downloads": self.DOWNLOADS.get(url.rsplit("/", 1)[1], 0)})
        name = url.rsplit("/", 1)[1].replace("%2f", "/")
        return Resp(200, self.NPM[name]) if name in self.NPM else Resp(404)

    def post(self, url, data=None, timeout=None):
        q = json.loads(data)
        vulns = [{"id": "GHSA-8q59-q68h-6hv4"}] if (q["package"]["name"], q["version"]) == ("pyyaml", "5.3") else []
        return Resp(200, {"vulns": vulns})


@pytest.fixture()
def client():
    return RegistryClient(session=FakeSession())


# ---------------------------------------------------------------- diff parsing
def test_parse_diff_line_numbers():
    files = {f.path: f for f in parse_diff(DEMO)}
    assert set(files) == {"app/users.py", "requirements.txt", "web/package.json", "web/src/profile.js"}
    users = files["app/users.py"]
    assert users.is_new and len(users.added) == 39
    assert dict(users.added)[15].strip().startswith("cur.execute(f\"SELECT")
    assert [n for n, _ in files["requirements.txt"].added] == [3, 4]
    assert [n for n, _ in files["web/package.json"].added] == [6, 7]


def test_deleted_files_are_ignored():
    diff = "diff --git a/x.py b/x.py\ndeleted file mode 100644\n--- a/x.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-eval(x)\n"
    assert parse_diff(diff) == []


# ---------------------------------------------------------------- rules
def test_rules_catch_the_classics():
    ids = {(f.rule_id, f.line) for f in run_rules(parse_diff(DEMO))}
    for expected in [("secret-aws-key", 9), ("py-sql-string", 15), ("py-shell-true", 20),
                     ("py-insecure-random", 24), ("ai-elided-code", 37), ("swallowed-exception", 38),
                     ("js-xss-sink", 7), ("js-insecure-random", 8)]:
        assert expected in ids, expected


def _rules_for(code, path="a.py"):
    lines = code.splitlines()
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + l for l in lines)
    return {f.rule_id for f in run_rules(parse_diff(diff))}


@pytest.mark.parametrize("code", [
    "x = os.environ['API_KEY']",
    "subprocess.run(['ls', '-la'])",
    "cur.execute('SELECT * FROM t WHERE id = %s', (uid,))",
    "data = yaml.safe_load(fh)",
    "cfg = yaml.load(fh, Loader=yaml.SafeLoader)",
    "value = random.choice(colors)",
    "except ValueError:\n    log.warning('bad')",
])
def test_rules_no_false_positive_on_safe_code(code):
    assert _rules_for(code) == set()


def test_prg_ignore_suppresses():
    assert _rules_for("subprocess.run(cmd, shell=True)  # prg-ignore: trusted constant") == set()


def test_placeholder_and_chat_leftovers():
    found = _rules_for('client = OpenAI(api_key="your-api-key-here")\n# Here is the updated code with the fix')
    assert {"ai-placeholder-value", "ai-chat-leftover"} <= found


# ---------------------------------------------------------------- dependencies
def test_extract_dependencies_dedupes_and_skips_local_stdlib():
    deps = {(d.ecosystem, d.name): d for d in extract_dependencies(parse_diff(DEMO))}
    assert ("pypi", "os") not in deps and ("pypi", "app") not in deps        # stdlib & local package
    assert ("pypi", "flask-secure-auth-helper") in deps                      # manifest wins over import
    assert deps[("pypi", "flask-secure-auth-helper")].version == "2.3.1"
    assert ("npm", "axois") in deps and ("npm", "./utils") not in deps
    assert len([k for k in deps if "flask" in k[1]]) == 1


def test_import_name_mapping():
    diff = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -0,0 +1,2 @@\n+import cv2\n+from sklearn.linear_model import X\n"
    names = {d.name for d in extract_dependencies(parse_diff(diff))}
    assert names == {"opencv-python", "scikit-learn"}


@pytest.mark.parametrize("name,eco,expected", [
    ("reqeusts", "pypi", "requests"), ("axois", "npm", "axios"), ("python-requests", "pypi", "requests"),
    ("requests", "pypi", None), ("express", "npm", None), ("lodash-es", "npm", None),
])
def test_typosquat(name, eco, expected):
    assert typosquat_of(Dependency(eco, name, "f", 1, "import")) == expected


def test_registry_verification(client):
    deps = [Dependency("pypi", "flask-secure-auth-helper", "requirements.txt", 3, "manifest", version="2.3.1"),
            Dependency("pypi", "pyyaml", "requirements.txt", 4, "manifest", version="5.3"),
            Dependency("pypi", "requests", "requirements.txt", 5, "manifest", version="9.9.9"),
            Dependency("pypi", "freshpkg", "requirements.txt", 6, "manifest"),
            Dependency("npm", "tiny-lib", "package.json", 2, "manifest"),
            Dependency("npm", "axios", "package.json", 3, "manifest", version="1.7.2")]
    found = {(f.rule_id, f.severity, f.line) for f in verify_dependencies(deps, client, now=NOW)}
    assert ("hallucinated-package", "critical", 3) in found
    assert ("known-vulnerability", "high", 4) in found
    assert ("hallucinated-version", "high", 5) in found
    assert ("new-package", "high", 6) in found
    assert ("low-popularity", "medium", 2) in found
    assert not any(line == 3 and rule != "hallucinated-package" for rule, _, line in found if rule != "typosquat")
    assert deps[5].status == "✅ exists"


def test_registry_errors_are_informational():
    class Down:
        def get(self, *a, **k):
            raise ConnectionError("network down")
    out = verify_dependencies([Dependency("pypi", "requests", "r.txt", 1, "manifest")], RegistryClient(session=Down()))
    assert [(f.rule_id, f.severity) for f in out] == [("registry-error", "info")]


# ---------------------------------------------------------------- Claude review
def test_review_parses_findings_and_false_positives():
    files = parse_diff(DEMO)
    static = run_rules(files)

    class Scripted:
        model = "scripted"
        def complete(self, prompt):
            assert "STATIC FINDINGS" in prompt and "   30 +    for i in range(len(users) + 1):" in prompt
            return 'Sure! ```json\n' + json.dumps({
                "summary": "Risky PR.",
                "findings": [{"file": "app/users.py", "line": 32, "severity": "medium", "category": "logic",
                              "title": "ZeroDivisionError on empty list", "detail": "len(users)==0", "suggestion": "guard"},
                             {"file": "not/in/diff.py", "line": 1, "severity": "high", "category": "logic", "title": "ghost"}],
                "false_positives": [{"rule_id": "js-insecure-random", "file": "web/src/profile.js", "line": 8, "reason": "unused"},
                                    {"rule_id": "secret-aws-key", "file": "app/users.py", "line": 9, "reason": "example"}]}) + "\n```"
    new, summary = review(files, static, Scripted())
    assert summary == "Risky PR."
    assert [f.title for f in new] == ["ZeroDivisionError on empty list"]           # ghost file dropped
    sev = {f.rule_id: f.severity for f in static}
    assert sev["js-insecure-random"] == "info"                                        # downgraded
    assert sev["secret-aws-key"] == "critical"                                        # secrets never auto-dismissed


def test_parse_response_garbage():
    assert parse_response("no json here")["findings"] == []


# ---------------------------------------------------------------- end-to-end
def test_run_end_to_end_with_fake_registry(client):
    findings, deps, summary, notes = run(DEMO, offline=False, reviewer=MockReviewer(), semgrep=False, registry=client)
    rules = {f.rule_id for f in findings}
    assert {"hallucinated-package", "typosquat", "known-vulnerability", "secret-aws-key", "claude-logic"} <= rules
    assert "::error file=app/users.py,line=9" in annotations(findings)


def test_cli_exit_codes(tmp_path):
    bad = tmp_path / "bad.diff"; bad.write_text(DEMO)
    good = tmp_path / "good.diff"
    good.write_text("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,2 @@\n x = 1\n+y = x + 1\n")
    common = ["--offline", "--no-llm", "--no-semgrep", "--markdown", str(tmp_path / "out.md")]
    assert main(["--diff", str(bad), *common]) == 1
    assert main(["--diff", str(good), *common]) == 0
    assert "No issues found" in (tmp_path / "out.md").read_text()
    assert main(["--diff", str(bad), *common, "--fail-on", "critical"]) == 1   # AWS key is critical


def test_gemini_reviewer_with_fake_client():
    from pr_guardian.llm_review import GeminiReviewer

    class Resp:
        text = json.dumps({"summary": "ok", "findings": [], "false_positives": []})

    class Client:
        class models:
            @staticmethod
            def generate_content(model, contents, config):
                assert "DIFF:" in contents
                return Resp()

    new, summary = review(parse_diff(DEMO), [], GeminiReviewer(model="g", client=Client()))
    assert summary == "ok" and new == []


def test_pick_reviewer_none_without_keys(monkeypatch):
    from pr_guardian.llm_review import pick_reviewer
    for k in ("PRG_PROVIDER", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert pick_reviewer() is None
