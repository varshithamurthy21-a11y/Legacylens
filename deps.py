"""Hallucinated / risky dependency detection.

1. Extract every dependency the PR introduces (Python & JS imports, requirements*.txt,
   pyproject.toml, package.json).
2. Verify each one against the real registry (PyPI / npm):
     * doesn't exist          -> hallucinated package (attackers register these: "slopsquatting")
     * pinned version missing -> hallucinated version
     * created very recently  -> possible slopsquat
     * tiny download count    -> low-trust package
     * known vulnerabilities  -> via the OSV database
3. Typosquat check against popular package names (works offline).
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .models import DiffFile, Finding

# import name -> PyPI distribution name, where they differ
IMPORT_TO_PYPI = {
    "cv2": "opencv-python", "sklearn": "scikit-learn", "skimage": "scikit-image", "yaml": "PyYAML",
    "PIL": "Pillow", "bs4": "beautifulsoup4", "dateutil": "python-dateutil", "dotenv": "python-dotenv",
    "jwt": "PyJWT", "Crypto": "pycryptodome", "OpenSSL": "pyOpenSSL", "google": "google-api-core",
    "googleapiclient": "google-api-python-client", "attr": "attrs", "magic": "python-magic",
    "serial": "pyserial", "usb": "pyusb", "docx": "python-docx", "pptx": "python-pptx", "fitz": "PyMuPDF",
    "telegram": "python-telegram-bot", "MySQLdb": "mysqlclient", "psycopg2": "psycopg2-binary",
    "git": "GitPython", "zmq": "pyzmq", "Levenshtein": "python-Levenshtein", "multipart": "python-multipart",
    "jose": "python-jose", "slugify": "python-slugify", "sentence_transformers": "sentence-transformers",
    "faiss": "faiss-cpu", "pydantic_settings": "pydantic-settings", "langchain_community": "langchain-community",
    "langchain_core": "langchain-core", "langchain_openai": "langchain-openai", "langchain_anthropic": "langchain-anthropic",
    "llama_index": "llama-index", "tree_sitter": "tree-sitter", "google.generativeai": "google-generativeai",
}

POPULAR_PYPI = [
    "requests", "numpy", "pandas", "flask", "django", "fastapi", "pydantic", "sqlalchemy", "scipy", "matplotlib",
    "scikit-learn", "tensorflow", "torch", "transformers", "boto3", "botocore", "urllib3", "certifi", "setuptools",
    "pytest", "pillow", "beautifulsoup4", "selenium", "celery", "redis", "pyyaml", "cryptography", "jinja2", "click",
    "httpx", "aiohttp", "uvicorn", "gunicorn", "openai", "anthropic", "langchain", "streamlit", "python-dotenv",
    "psycopg2", "pymongo", "colorama", "tqdm", "rich", "typer", "opencv-python", "keras", "seaborn", "plotly",
    "nltk", "spacy", "openpyxl", "xlrd", "paramiko", "pyjwt", "bcrypt", "passlib", "marshmallow", "websockets",
]
POPULAR_NPM = [
    "react", "react-dom", "express", "lodash", "axios", "moment", "dayjs", "chalk", "commander", "debug", "uuid",
    "dotenv", "typescript", "webpack", "vite", "next", "vue", "jquery", "underscore", "body-parser", "cors",
    "jsonwebtoken", "bcrypt", "mongoose", "sequelize", "pg", "mysql2", "redis", "socket.io", "nodemon", "eslint",
    "prettier", "jest", "mocha", "chai", "zod", "yup", "rxjs", "tslib", "openai", "@anthropic-ai/sdk", "node-fetch",
    "cross-env", "colors", "request", "async", "bluebird", "ws", "inquirer", "yargs", "glob", "fs-extra", "semver",
]
NODE_BUILTINS = {
    "assert", "buffer", "child_process", "cluster", "crypto", "dgram", "dns", "events", "fs", "http", "http2", "https",
    "net", "os", "path", "perf_hooks", "process", "querystring", "readline", "stream", "string_decoder", "timers",
    "tls", "tty", "url", "util", "v8", "vm", "worker_threads", "zlib", "module", "inspector", "async_hooks",
}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}


@dataclass
class Dependency:
    ecosystem: str           # pypi | npm
    name: str                # registry name
    file: str
    line: int
    source: str              # import | manifest
    version: str | None = None
    import_name: str | None = None
    status: str = "unchecked"
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ extraction
PY_IMPORT = re.compile(r"^\s*(?:from\s+([A-Za-z_][\w.]*)\s+import\b|import\s+([A-Za-z_][\w.]*(?:\s*,\s*[A-Za-z_][\w.]*)*))")
JS_IMPORT = re.compile(r"""(?:\bfrom\s+|\bimport\s*\(\s*|\brequire\s*\(\s*|^\s*import\s+)["']([^"']+)["']""")
REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)(?:\[[^\]]*\])?\s*(?:(==|>=|~=|<=|>|<|!=)\s*([\w.*+\-]+))?")
PYPROJECT_DEP = re.compile(r"""^\s*["']([A-Za-z0-9][A-Za-z0-9._\-]*)(?:\[[^\]]*\])?\s*(?:(==|>=|~=|<=|>|<)\s*([\w.*+\-]+))?[^"']*["']\s*,?\s*$""")
PKG_JSON_DEP = re.compile(r"""^\s*"((?:@[\w.\-]+/)?[\w.\-]+)"\s*:\s*"([~^]?[<>=]*\s*\d[\w.\-+]*|latest|\*|next)"\s*,?\s*$""")
PKG_JSON_SKIP = {"version", "node", "npm", "yarn", "pnpm"}


def _local_python_modules(repo_root: Path | None, files: list[DiffFile]) -> set[str]:
    names = set()
    for f in files:
        parts = Path(f.path).parts
        names.update(Path(p).stem for p in parts)
    if repo_root and repo_root.is_dir():
        for p in repo_root.iterdir():
            names.add(p.stem)
        for sub in ("src", "lib", "app"):
            if (repo_root / sub).is_dir():
                names.update(p.stem for p in (repo_root / sub).iterdir())
    return names


def extract_dependencies(files: list[DiffFile], repo_root: str | Path | None = None) -> list[Dependency]:
    root = Path(repo_root) if repo_root else None
    local = _local_python_modules(root, files)
    deps: dict[tuple[str, str], Dependency] = {}

    def add(d: Dependency):
        key = (d.ecosystem, _norm(d.name))
        if key not in deps or (d.source == "manifest" and deps[key].source == "import"):
            deps[key] = d

    for f in files:
        name = Path(f.path).name.lower()
        for n, text in f.added:
            code = text.split("#", 1)[0] if f.ext == ".py" or name.endswith(".txt") else text
            if f.ext == ".py" and (m := PY_IMPORT.match(code)):
                mods = [m.group(1)] if m.group(1) else [x.strip() for x in m.group(2).split(",")]
                for mod in mods:
                    top = mod.split(".")[0]
                    if top in STDLIB or top in local or top.startswith("_"):
                        continue
                    two = ".".join(mod.split(".")[:2])
                    pypi = IMPORT_TO_PYPI.get(two) or IMPORT_TO_PYPI.get(top) or top
                    add(Dependency("pypi", pypi, f.path, n, "import", import_name=top))
            elif f.ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
                for spec in JS_IMPORT.findall(code):
                    if spec.startswith((".", "/", "~", "node:", "#")) or "://" in spec:
                        continue
                    parts = spec.split("/")
                    pkg = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
                    if pkg in NODE_BUILTINS:
                        continue
                    add(Dependency("npm", pkg, f.path, n, "import", import_name=spec))
            elif re.match(r"requirements.*\.(txt|in)$", name):
                if code.strip() and not code.strip().startswith(("-", "git+", "http")) and (m := REQ_LINE.match(code)):
                    add(Dependency("pypi", m.group(1), f.path, n, "manifest",
                                   version=m.group(3) if m.group(2) == "==" else None))
            elif name == "pyproject.toml" and (m := PYPROJECT_DEP.match(code)):
                add(Dependency("pypi", m.group(1), f.path, n, "manifest",
                               version=m.group(3) if m.group(2) == "==" else None))
            elif name == "package.json" and (m := PKG_JSON_DEP.match(code)) and m.group(1) not in PKG_JSON_SKIP:
                ver = m.group(2).strip()
                add(Dependency("npm", m.group(1), f.path, n, "manifest",
                               version=ver if re.fullmatch(r"\d[\w.\-+]*", ver) else None))
    return list(deps.values())


# ------------------------------------------------------------------ verification
def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _osa_distance(a: str, b: str) -> int:
    """Optimal-string-alignment distance: edits incl. swapping two neighbouring letters (axois -> axios)."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def typosquat_of(dep: Dependency) -> str | None:
    pool = POPULAR_PYPI if dep.ecosystem == "pypi" else POPULAR_NPM
    n = _norm(dep.name)
    if n in {_norm(p) for p in pool}:
        return None
    for p in pool:
        pn = _norm(p)
        if len(pn) < 4:
            continue
        dist = _osa_distance(n, pn)
        if (dist == 1 or (dist == 2 and len(pn) >= 8)
                or n.replace("-", "") == pn.replace("-", "")
                or n in (pn + "s", pn + "-js", pn + "-py", "py" + pn, "python-" + pn, pn + "-python")):
            return p
    return None


class RegistryClient:
    """Talks to PyPI, npm and OSV. `session` can be swapped for a fake in tests."""

    def __init__(self, session=None, timeout: float = 10.0, new_package_days: int = 30, min_weekly_downloads: int = 200):
        if session is None:
            import requests
            session = requests.Session()
            session.headers["User-Agent"] = "pr-guardian/0.1"
        self.s = session
        self.timeout = timeout
        self.new_days = new_package_days
        self.min_downloads = min_weekly_downloads

    def _get(self, url):
        r = self.s.get(url, timeout=self.timeout)
        return r.status_code, (r.json() if r.status_code == 200 else None)

    def pypi(self, name):
        code, data = self._get(f"https://pypi.org/pypi/{quote(name)}/json")
        if code == 404:
            return {"exists": False}
        if data is None:
            raise RuntimeError(f"PyPI returned HTTP {code}")
        uploads = [u["upload_time_iso_8601"] for files in data.get("releases", {}).values() for u in files
                   if u.get("upload_time_iso_8601")]
        return {"exists": True, "versions": set(data.get("releases", {})),
                "created": min(uploads) if uploads else None, "yanked_all": not uploads}

    def npm(self, name):
        code, data = self._get(f"https://registry.npmjs.org/{name.replace('/', '%2f')}")
        if code == 404:
            return {"exists": False}
        if data is None:
            raise RuntimeError(f"npm returned HTTP {code}")
        info = {"exists": True, "versions": set(data.get("versions", {})), "created": data.get("time", {}).get("created"),
                "deprecated": bool(data.get("versions", {}).get(data.get("dist-tags", {}).get("latest", ""), {}).get("deprecated"))}
        try:
            c, d = self._get(f"https://api.npmjs.org/downloads/point/last-week/{name}")
            info["weekly_downloads"] = d.get("downloads") if d else None
        except Exception:
            info["weekly_downloads"] = None
        return info

    def osv(self, ecosystem, name, version):
        eco = {"pypi": "PyPI", "npm": "npm"}[ecosystem]
        r = self.s.post("https://api.osv.dev/v1/query", timeout=self.timeout,
                        data=json.dumps({"package": {"name": name, "ecosystem": eco}, "version": version}))
        return [v.get("id") for v in (r.json().get("vulns", []) if r.status_code == 200 else [])]


def verify_dependencies(deps: list[Dependency], client: RegistryClient | None, now: datetime | None = None) -> list[Finding]:
    now = now or datetime.now(timezone.utc)
    out: list[Finding] = []
    for d in deps:
        reg = "PyPI" if d.ecosystem == "pypi" else "npm"
        if (similar := typosquat_of(d)):
            d.notes.append(f"looks like `{similar}`")
            out.append(Finding("deps", "typosquat", "high", "supply-chain", d.file, d.line,
                               f"`{d.name}` is suspiciously close to popular package `{similar}`",
                               "Typosquatted names are a common way to ship malware, and AI assistants sometimes misspell package names.",
                               f"Did you mean `{similar}`? Check the package page before installing."))
        if client is None:
            d.status = "not verified (offline)"
            continue
        try:
            info = client.pypi(d.name) if d.ecosystem == "pypi" else client.npm(d.name)
        except Exception as exc:
            d.status = "lookup failed"
            out.append(Finding("deps", "registry-error", "info", "supply-chain", d.file, d.line,
                               f"Could not verify `{d.name}` on {reg}", str(exc)[:200]))
            continue
        if not info["exists"]:
            d.status = "❌ not found"
            hint = (f" The code imports `{d.import_name}`; if the real package has a different name, add it to requirements so it can be verified."
                    if d.source == "import" else "")
            out.append(Finding("deps", "hallucinated-package", "critical" if d.source == "manifest" else "high",
                               "hallucinated-dependency", d.file, d.line,
                               f"Package `{d.name}` does not exist on {reg}",
                               "This looks like a hallucinated dependency. If someone registers this name later, "
                               "anyone installing it runs their code (\"slopsquatting\")." + hint,
                               "Remove it or replace it with a real, maintained package."))
            continue
        d.status = "✅ exists"
        if d.version and d.version not in info["versions"]:
            d.status = "⚠️ version missing"
            out.append(Finding("deps", "hallucinated-version", "high", "hallucinated-dependency", d.file, d.line,
                               f"`{d.name}=={d.version}` was never published on {reg}",
                               "The install will fail. AI assistants often invent version numbers.",
                               "Pin a version that actually exists."))
        if info.get("created"):
            created = datetime.fromisoformat(info["created"].replace("Z", "+00:00"))
            age = (now - created).days
            if age < client.new_days:
                d.notes.append(f"created {age} day(s) ago")
                out.append(Finding("deps", "new-package", "high", "supply-chain", d.file, d.line,
                                   f"`{d.name}` was first published only {age} day(s) ago",
                                   "Brand-new packages with plausible names are a classic slopsquatting pattern.",
                                   "Check the maintainer, source repo and code before trusting it."))
        wd = info.get("weekly_downloads")
        if wd is not None and wd < client.min_downloads:
            d.notes.append(f"{wd} downloads/week")
            out.append(Finding("deps", "low-popularity", "medium", "supply-chain", d.file, d.line,
                               f"`{d.name}` has only {wd} downloads last week", "Low-adoption packages get less scrutiny.",
                               "Prefer a well-known alternative if one exists."))
        if info.get("deprecated"):
            out.append(Finding("deps", "deprecated", "low", "supply-chain", d.file, d.line,
                               f"`{d.name}` is deprecated", "", "Use the recommended replacement."))
        if d.version:
            try:
                vulns = client.osv(d.ecosystem, d.name, d.version)
            except Exception:
                vulns = []
            if vulns:
                d.notes.append(f"{len(vulns)} known vuln(s)")
                out.append(Finding("deps", "known-vulnerability", "high", "supply-chain", d.file, d.line,
                                   f"`{d.name}=={d.version}` has {len(vulns)} known vulnerabilit{'y' if len(vulns) == 1 else 'ies'}",
                                   ", ".join(vulns[:8]), "Upgrade to a patched version."))
    return out
