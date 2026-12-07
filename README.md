# 🔎 LegacyLens — Legacy Code Explainer & Automated Test Generator

Engineers lose days reading old, undocumented code before they dare to change it.
LegacyLens ingests a whole repository, **maps its dependencies**, **explains undocumented
functions in plain English** with Claude, and **generates characterization tests that are
verified against the real code**, so current behaviour is locked down before refactoring.

## Features
| | |
|---|---|
| **Repo ingestion** | Local folder or Git URL. Parses with **tree-sitter** (Python, JavaScript, TypeScript), falling back to Python's `ast` with no extra install |
| **Dependency map** | Module import graph + function call graph (networkx): callers, callees, *blast radius* (everything that transitively depends on a function), circular imports, Mermaid/Graphviz export |
| **Refactoring hotspots** | Ranks functions by risk: number of dependents, size, missing docs |
| **Plain-English explainer** | Claude explains each function *with its callers/callees as context*: summary, inputs, returns, side effects, gotchas, refactoring risk, and a ready-to-paste docstring. Results are cached |
| **Characterization tests** | Claude writes pytest tests → LegacyLens **runs them** → failures go back to Claude to fix the *expectations* (the code is the source of truth) → anything still failing is pruned. You only get tests that pass today |
| **Ask the codebase** | TF-IDF retrieval over functions + Claude answers with `module:function` citations |
| **Report** | One Markdown "codebase guide" with stats, dependency diagram, hotspots, and explanations in leaf-first order |

## How it works
```
repo ──► parser (tree-sitter / ast) ──► FunctionInfo + imports
                │
                ▼
        DependencyMap (networkx) ──► hotspots, impact, leaf-first order
                │
     ┌──────────┼───────────────┐
     ▼          ▼               ▼
 Explainer   TestGenerator    Report
 (Claude)    write → run pytest → fix → prune
```
Functions are processed **leaf-first** (helpers before the code that calls them), the same
order a human would use to understand a codebase.

## Setup
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # then add a key (see below)
```

### Choose your AI provider
| Provider | Cost | Setup |
|---|---|---|
| **Gemini** (default) | Free tier with rate limits | Get a key at aistudio.google.com → put `GEMINI_API_KEY` in `.env` |
| **Ollama** | Free, runs on your computer, no key | Install from ollama.com, run `ollama pull qwen2.5-coder:7b`, set `LLM_PROVIDER=ollama` |
| **Claude** | Paid credits | `ANTHROPIC_API_KEY` + `LLM_PROVIDER=claude` |
| **mock** | Free, no AI | Placeholder answers for demos |

Switch any time in the app's Settings panel, or with `--provider` on the command line.

## Usage
```bash
# 1. Overview: stats, hotspots, call graph (no API key needed)
python -m legacylens analyze examples --graph calls

# 2. Explain a function
python -m legacylens explain examples legacy_shop.pricing:calc

# 3. Generate verified tests for one function, or every undocumented one
python -m legacylens testgen examples legacy_shop.pricing:calc
python -m legacylens testgen examples --all-undocumented --limit 10
pytest examples/tests_legacylens            # your new safety net

# 4. Ask questions
python -m legacylens ask examples "how are coupons applied?"

# 5. Full report
python -m legacylens report examples -o REPORT.md

# Web UI
streamlit run app.py
```
Add `--mock` to any command to try it offline without an API key. A GitHub URL works in
place of a folder.

`examples/legacy_shop` is a deliberately messy demo codebase (cryptic names, magic numbers,
no docs). It's a good first target.

## Tests
```bash
pytest tests -q
```
The suite covers parsing, call-graph resolution, impact analysis, caching, retrieval, and the
full test-generation loop (with a scripted LLM that deliberately writes a wrong expectation,
which the loop has to catch and prune).

## Notes and limits
* Test generation is Python-only (pytest). Explanation and dependency mapping also work for JS/TS when tree-sitter is installed.
* Generated tests **execute the target repo's code**. Run them in a virtualenv or container, and only on code you trust.
* Call resolution is name-based (same class → same module → imported modules), so dynamic dispatch can be missed. The graph is a map, not a proof.
* The model is set per provider (`GEMINI_MODEL`, `OLLAMA_MODEL`, `LEGACYLENS_MODEL`) or with `--model`.

## Ideas to extend
* LangChain/LlamaIndex vector store for very large repos (swap `Explainer.retrieve`)
* Write the suggested docstrings back into the source as a PR
* Coverage report (`pytest --cov`) to show how much of a module the tests lock down
* Mutation testing to measure how strong the generated tests are
