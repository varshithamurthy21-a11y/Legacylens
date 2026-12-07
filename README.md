# 🛡️ PR Guardian — AI Pull-Request Security & Hallucination Auditor

Developers ship code faster with AI, but AI-written code brings its own kinds of bugs: packages
that don't exist, made-up APIs, elided "rest of the code here" blocks, swallowed exceptions, and
classic security holes. PR Guardian is a GitHub Action that audits every pull request **before a
human reviewer spends time on it**, then posts one clear comment plus inline annotations.

## What it checks
| Layer | What it catches | Needs network? |
|---|---|---|
| **Dependency verifier** | Every new import / `requirements.txt` / `pyproject.toml` / `package.json` entry is checked against **PyPI and npm**: ❌ package doesn't exist (hallucinated → *slopsquatting* risk), pinned version never published, package created in the last 30 days, very low downloads, deprecated, **known CVEs via OSV** | yes |
| **Typosquat detector** | `reqeusts`, `axois`, `python-requests`… compared with popular packages using edit distance (incl. swapped letters) | no |
| **Built-in rules** (≈30) | Secrets (AWS, GitHub, Anthropic, OpenAI, Google, Slack, private keys, hard-coded passwords), `eval`, `shell=True`, SQL string-building, `yaml.load`, `verify=False`, weak hashes, insecure randomness, XSS sinks, TLS disabled, CORS `*` | no |
| **AI anti-pattern rules** | `# ... rest of the code`, chat text pasted into code ("Here's the updated code…"), placeholder keys (`"your-api-key-here"`), stubs/TODO-implement, `except: pass` / `catch {}` | no |
| **Semgrep** (optional) | Its community ruleset, filtered to lines the PR changed | rules download |
| **AI review** (Gemini free tier or Claude) | Logic flaws (off-by-one, None handling, races), **hallucinated APIs** (methods/params that don't exist), AI anti-patterns, security, and **triage of the static findings** (marks likely false positives; secrets and hallucinated packages are never auto-dismissed) | yes |

Only **added lines** are reported, so legacy noise doesn't drown the PR.

## Example output
Run it on the bundled demo PR:
```bash
pip install -r requirements.txt
python -m pr_guardian --diff examples/ai_generated_pr.diff --offline --mock-llm
```
This finds an AWS key, SQL injection, `shell=True`, an elided-code placeholder, typosquats
(`reqeusts`, `axois`), insecure tokens, XSS, a swallowed exception, and an off-by-one. Without
`--offline`, it also reports that `flask-secure-auth-helper` and `react-dom-sanitizer-pro` **don't
exist** and that `pyyaml==5.3` has a known vulnerability.

## Add it to a repository
1. Copy the `pr_guardian/` folder and `.github/workflows/pr-guardian.yml` into your repo.
2. Add a secret **`GEMINI_API_KEY`** (free from aistudio.google.com) under Settings → Secrets and variables → Actions. `ANTHROPIC_API_KEY` works too if you prefer Claude.
3. Open a PR. PR Guardian posts a comment (and updates that same comment on later pushes),
   adds inline annotations on *Files changed*, writes a job summary, and **fails the check** if
   anything is `high` or above (configurable with `--fail-on`).

Or publish this folder as its own repo and use it as a reusable action:
```yaml
- uses: actions/checkout@v4
- uses: YOUR-USERNAME/pr-guardian@main
  with:
    gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
    fail-on: high
```
Without an API key, it still runs every static and dependency check.

## Use it locally (before you push)
```bash
python -m pr_guardian --git main...HEAD               # your branch vs main
git diff --cached | python -m pr_guardian --diff -    # staged changes
python -m pr_guardian --diff my.diff --json out.json  # machine-readable
```
Useful flags: `--provider gemini|claude|none`, `--offline` (no registry lookups), `--no-llm`, `--no-semgrep`, `--model`,
`--fail-on critical|high|medium|low`, `--markdown FILE`, `--annotations`.

To silence a false positive on a specific line, add a `prg-ignore` comment, e.g.
`subprocess.run(CMD, shell=True)  # prg-ignore: constant command`.

## Architecture
```
PR diff ──► diff_parser (added lines + line numbers)
              ├─► rules.py        regex rules + swallowed-exception detector
              ├─► deps.py         extract deps ─► PyPI / npm / OSV ─► typosquat check
              ├─► semgrep_runner  (if installed) ─► keep changed lines only
              └─► llm_review.py   Claude sees diff + all findings ─► JSON findings + false positives
                        │
                        ▼
                 report.py ─► sticky PR comment · inline annotations · job summary · exit code
```

## Tests
```bash
pytest tests -q      # 26 tests; registries and Claude are faked, so no network or key is needed
```

## Notes
* Secrets in fork PRs: GitHub doesn't pass secrets to workflows from forks, so the AI review step is skipped there and the static checks still run. **Don't** switch to `pull_request_target` while also checking out the PR's code. That's a known security hole.
* Python imports whose package name differs from the import name (e.g. `cv2` → `opencv-python`) are mapped for common cases; for anything else, the manifest entry is what gets verified.
* The diff sent to Claude is capped at `PRG_MAX_DIFF_CHARS` (default 80k) to control cost.

## Ideas to extend
* Webhook server (FastAPI) so it works on GitLab merge requests too
* SARIF output for GitHub Code Scanning
* Inline review comments with "suggested change" fixes
* A `.prguardian.yml` for per-repo rule toggles and allow-listed packages
