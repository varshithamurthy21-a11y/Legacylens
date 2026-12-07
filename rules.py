"""Fast built-in rules run on ADDED lines only: secrets, risky APIs and AI-generated anti-patterns.

Suppress a finding on a line by adding the comment  `prg-ignore`  to it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import DiffFile, Finding

PY = {".py"}
JS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
CODE = PY | JS | {".go", ".java", ".rb", ".php", ".cs", ".kt", ".rs", ".sh"}


@dataclass
class Rule:
    id: str
    pattern: str
    severity: str
    category: str
    title: str
    suggestion: str
    exts: set[str] | None = None      # None = every file
    flags: int = re.IGNORECASE

    def __post_init__(self):
        self.rx = re.compile(self.pattern, self.flags)


RULES: list[Rule] = [
    # ---------------- secrets (all files)
    Rule("secret-aws-key", r"\bAKIA[0-9A-Z]{16}\b", "critical", "secrets", "AWS access key committed",
         "Revoke the key now and load it from a secret manager / environment variable.", flags=0),
    Rule("secret-github-token", r"\bgh[pousr]_[A-Za-z0-9]{36,}\b", "critical", "secrets", "GitHub token committed",
         "Revoke the token and use GitHub Actions secrets.", flags=0),
    Rule("secret-anthropic-key", r"\bsk-ant-[A-Za-z0-9_\-]{20,}", "critical", "secrets", "Anthropic API key committed",
         "Revoke it in the Anthropic Console and read it from ANTHROPIC_API_KEY.", flags=0),
    Rule("secret-openai-key", r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}\b", "critical", "secrets", "OpenAI-style API key committed",
         "Revoke it and read it from an environment variable.", flags=0),
    Rule("secret-google-key", r"\bAIza[0-9A-Za-z_\-]{35}\b", "critical", "secrets", "Google API key committed",
         "Restrict/revoke the key and load it from configuration.", flags=0),
    Rule("secret-slack-token", r"\bxox[baprs]-[A-Za-z0-9-]{10,}", "critical", "secrets", "Slack token committed",
         "Revoke the token.", flags=0),
    Rule("secret-private-key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----", "critical", "secrets",
         "Private key committed", "Remove the key from git history and rotate it.", flags=0),
    Rule("secret-generic-assignment",
         r"""(?:api[_-]?key|secret|passw(?:or)?d|auth[_-]?token|access[_-]?token)["']?\s*[:=]\s*["'](?!\s*$)(?!.*(?:your|example|changeme|placeholder|xxx|<|\{\{|\$\{))[^"'\s]{8,}["']""",
         "high", "secrets", "Hard-coded credential", "Read credentials from environment variables or a secret store."),

    # ---------------- Python security
    Rule("py-eval-exec", r"(?<![\w.])(?:eval|exec)\s*\(", "high", "security", "eval()/exec() on dynamic input",
         "Use ast.literal_eval, json.loads, or an explicit dispatch table.", PY),
    Rule("py-shell-true", r"shell\s*=\s*True", "high", "security", "subprocess with shell=True (command injection)",
         "Pass an argument list and keep shell=False.", PY),
    Rule("py-os-system", r"\bos\.(?:system|popen)\s*\(", "medium", "security", "os.system/os.popen runs a shell",
         "Use subprocess.run([...], check=True) with an argument list.", PY),
    Rule("py-pickle", r"\b(?:pickle|cPickle|dill)\.loads?\s*\(", "medium", "security",
         "Unpickling data can execute arbitrary code", "Only unpickle trusted data; prefer JSON.", PY),
    Rule("py-yaml-load", r"\byaml\.load\s*\((?!.*Loader\s*=\s*(?:yaml\.)?C?SafeLoader)", "high", "security",
         "yaml.load without SafeLoader", "Use yaml.safe_load().", PY),
    Rule("py-tls-verify-off", r"verify\s*=\s*False", "high", "security", "TLS certificate verification disabled",
         "Remove verify=False; point to a CA bundle if needed.", PY),
    Rule("py-sql-string", r"""\.execute(?:many)?\(\s*(?:f["']|["'][^"']*["']\s*(?:%|\+)|[^,)]*\.format\()""",
         "high", "security", "SQL built with string formatting (SQL injection)",
         "Use parameterised queries: cursor.execute('... WHERE id = %s', (id,)).", PY),
    Rule("py-weak-hash", r"\bhashlib\.(?:md5|sha1)\s*\(", "medium", "security", "Weak hash (MD5/SHA-1)",
         "Use hashlib.sha256 for integrity; bcrypt/argon2 for passwords.", PY),
    Rule("py-insecure-random",
         r"(?:token|password|passwd|secret|otp|nonce|salt|api_?key)\w*\s*=.*\brandom\.(?!SystemRandom)",
         "medium", "security", "`random` module used for something security-sensitive",
         "Use the `secrets` module for tokens, passwords and OTPs.", PY),
    Rule("py-debug-on", r"(?:\.run\(.*debug\s*=\s*True|^\s*DEBUG\s*=\s*True)", "medium", "security",
         "Debug mode enabled", "Drive debug from an environment variable; never enable it in production.", PY),
    Rule("py-mktemp", r"\btempfile\.mktemp\s*\(", "low", "security", "tempfile.mktemp is race-prone",
         "Use tempfile.NamedTemporaryFile or mkstemp.", PY),
    Rule("py-mutable-default", r"def \w+\(.*=\s*(?:\[\]|\{\}|set\(\))\s*[,)]", "low", "logic",
         "Mutable default argument (shared between calls)", "Default to None and create the list/dict inside.", PY),

    # ---------------- JavaScript / TypeScript security
    Rule("js-eval", r"(?<![\w.])eval\s*\(|new\s+Function\s*\(", "high", "security", "eval()/new Function()",
         "Avoid dynamic code execution; use JSON.parse or a lookup table.", JS),
    Rule("js-xss-sink", r"\.innerHTML\s*=|\.outerHTML\s*=|dangerouslySetInnerHTML|document\.write\s*\(", "medium",
         "security", "Raw HTML sink (XSS risk)", "Use textContent, or sanitise with DOMPurify.", JS),
    Rule("js-cmd-injection", r"\bexec(?:Sync)?\s*\(\s*`[^`]*\$\{", "high", "security",
         "Shell command built from a template string (command injection)", "Use execFile/spawn with an argument array.", JS),
    Rule("js-sql-template", r"\.(?:query|execute|raw)\s*\(\s*`[^`]*(?:SELECT|INSERT|UPDATE|DELETE)[^`]*\$\{", "high",
         "security", "SQL built with a template string (SQL injection)", "Use placeholders ($1 / ?) and pass values separately.", JS),
    Rule("js-tls-off", r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=?\s*['\"]?0", "high", "security",
         "TLS verification disabled", "Keep certificate verification on.", JS),
    Rule("js-insecure-random", r"(?:token|password|secret|otp|nonce|salt|id)\w*\s*[:=].*Math\.random\(\)", "medium",
         "security", "Math.random() used for a security value", "Use crypto.randomUUID() / crypto.getRandomValues().", JS),

    # ---------------- config
    Rule("cors-wildcard", r"""Access-Control-Allow-Origin["']?\s*[,:=]\s*["']\*|allow_origins\s*=\s*\[\s*["']\*|origin\s*:\s*["']\*["']""",
         "medium", "security", "CORS allows any origin", "Restrict CORS to known origins."),

    # ---------------- AI-generated code anti-patterns
    Rule("ai-elided-code",
         r"(?:#|//|/\*)\s*(?:\.\.\.\s*)?(?:rest of (?:the )?[\w ]{0,30}?(?:code|logic|implementation|function|file|method|class|steps)|existing code|"
         r"(?:\.\.\.\s*)(?:remaining|other|existing|previous)\b|implementation (?:goes )?here|add (?:your|the) (?:logic|code|implementation) here|"
         r"same as (?:before|above)|unchanged|\.\.\.\s*$)",
         "high", "ai-antipattern", "Placeholder left by an AI assistant — code was elided",
         "The assistant skipped real code here. Restore the full implementation.", CODE),
    Rule("ai-chat-leftover",
         r"^\s*(?:#|//)?\s*(?:Here(?:'s| is) (?:the|an?|your) (?:updated|corrected|complete|modified|full)|"
         r"Certainly[!,]|Sure[!,] here|As an AI(?: language model)?|I hope this helps|Let me know if you)",
         "medium", "ai-antipattern", "Chat-assistant text pasted into source", "Remove the conversational text.", CODE),
    Rule("ai-placeholder-value",
         r"""["'](?:your[_-]?(?:api[_-]?)?(?:key|token|secret|password)(?:[_-]?here)?|<your[^>]*>|REPLACE[_-]?ME|INSERT[_-]?\w*[_-]?HERE|sk-x{6,}|x{8,})["']""",
         "medium", "ai-antipattern", "Placeholder value left in code",
         "Wire this up to real configuration (env var / settings) before merging."),
    Rule("ai-stub", r"raise NotImplementedError|(?:#|//)\s*TODO:?\s*(?:implement|add|handle|fix)\b|^\s*pass\s*#\s*TODO",
         "medium", "ai-antipattern", "Stub / unimplemented logic", "Implement it or track it explicitly before merging.", CODE),
]

EXCEPT_RX = re.compile(r"^\s*except(?:\s+(?:Exception|BaseException)(?:\s+as\s+\w+)?)?\s*:\s*(pass)?\s*$")
JS_CATCH_RX = re.compile(r"catch\s*(?:\(\s*\w*\s*\))?\s*\{\s*\}")


def _swallowed_errors(f: DiffFile) -> list[Finding]:
    """`except: pass` / `except Exception: pass` / `catch (e) {}` — a classic AI-written error hider."""
    out = []
    added = f.added
    for i, (n, text) in enumerate(added):
        hit = False
        if f.ext in PY and (m := EXCEPT_RX.match(text)):
            nxt = added[i + 1][1].strip() if i + 1 < len(added) and added[i + 1][0] == n + 1 else ""
            hit = bool(m.group(1)) or nxt in ("pass", "...", "continue")
        elif f.ext in JS and JS_CATCH_RX.search(text):
            hit = True
        if hit and "prg-ignore" not in text:
            out.append(Finding("rules", "swallowed-exception", "medium", "ai-antipattern", f.path, n,
                               "Exception silently swallowed",
                               f"`{text.strip()}` hides every error, including bugs.",
                               "Catch the specific exception, log it, or let it propagate."))
    return out


def run_rules(files: list[DiffFile]) -> list[Finding]:
    findings: list[Finding] = []
    for f in files:
        for n, text in f.added:
            if "prg-ignore" in text or len(text) > 2000:   # skip suppressed & minified lines
                continue
            for r in RULES:
                if r.exts is not None and f.ext not in r.exts:
                    continue
                if r.rx.search(text):
                    snippet = text.strip()
                    if r.category == "secrets":
                        snippet = re.sub(r"([A-Za-z0-9_\-]{4})[A-Za-z0-9_\-/+=]{8,}", r"\1••••••", snippet)
                    findings.append(Finding("rules", r.id, r.severity, r.category, f.path, n, r.title,
                                            f"`{snippet[:160]}`", r.suggestion))
        findings += _swallowed_errors(f)
    return findings
