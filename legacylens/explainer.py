"""Plain-English explanations of undocumented code, using the dependency map as context."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .graph import DependencyMap

SYSTEM = (
    "You are a senior engineer helping a teammate understand an old, undocumented codebase "
    "before they change it. Explain precisely what the code DOES today (not what it should do). "
    "Point out hidden side effects, magic numbers, surprising edge cases and anything that would "
    "make refactoring risky. Be concrete and concise. Never invent behaviour that isn't in the code."
)

EXPLAIN_TEMPLATE = """TASK: EXPLAIN_FUNCTION
FUNCTION_NAME: {qualname}
MODULE: {module}  (file: {file}, lines {lineno}-{end})

### Source
```{lang}
{source}
```

### Functions it calls (from this repo)
{callees}

### Called by
{callers}

### Everything that transitively depends on it
{impact}

Write the explanation in Markdown with exactly these sections:
**Summary** (1-2 sentences in plain English), **Inputs**, **Returns**, **Side effects**,
**Edge cases & gotchas**, **Refactoring risk** (Low/Medium/High + why),
**Suggested docstring** (a ready-to-paste docstring)."""

OVERVIEW_TEMPLATE = """TASK: REPO_OVERVIEW
Here is the structure of a repository (modules, their imports, and their functions).

{structure}

Explain in Markdown: what this codebase appears to do, the main components and how data flows
between them, which modules are the core, and where a new engineer should start reading.
Keep it under 350 words."""

ASK_TEMPLATE = """TASK: ANSWER_QUESTION
Question about the codebase: {question}

Most relevant code (retrieved):
{context}

Answer using only the code above. Cite functions as `module:function`. If the code shown is
not enough to answer, say what else you would need to look at."""


class Explainer:
    def __init__(self, dep: DependencyMap, llm, cache_dir: str | Path | None = None):
        self.dep = dep
        self.repo = dep.repo
        self.llm = llm
        self.cache_path = Path(cache_dir or self.repo.root / ".legacylens") / "explanations.json"
        self.cache = json.loads(self.cache_path.read_text()) if self.cache_path.exists() else {}

    def _key(self, *parts: str) -> str:
        return hashlib.sha256("||".join([getattr(self.llm, "name", ""), *parts]).encode()).hexdigest()[:24]

    def _save(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=2))

    def _source_of(self, fid: str, limit: int = 60) -> str:
        f = self.repo.get_function(fid)
        if not f:
            return ""
        lines = f.source.splitlines()
        body = "\n".join(lines[:limit]) + ("\n    # ... (truncated)" if len(lines) > limit else "")
        return f"`{fid}`\n```{f.language}\n{body}\n```"

    def explain_function(self, fid: str, use_cache: bool = True) -> str:
        f = self.repo.get_function(fid)
        if f is None:
            raise KeyError(f"Unknown function: {fid}")
        key = self._key("explain", f.id, f.source)
        if use_cache and key in self.cache:
            return self.cache[key]
        callees = self.dep.callees(f.id)
        prompt = EXPLAIN_TEMPLATE.format(
            qualname=f.qualname, module=f.module, file=f.file, lineno=f.lineno, end=f.end_lineno,
            lang=f.language, source=f.source,
            callees="\n\n".join(self._source_of(c, 30) for c in callees[:6]) or "(none)",
            callers=", ".join(f"`{c}`" for c in self.dep.callers(f.id)) or "(none found — may be an entry point)",
            impact=", ".join(f"`{c}`" for c in self.dep.impact(f.id)[:25]) or "(nothing)",
        )
        text = self.llm.complete(SYSTEM, prompt)
        self.cache[key] = text
        self._save()
        return text

    def overview(self) -> str:
        parts = []
        for m in sorted(self.repo.modules.values(), key=lambda m: m.module):
            internal = sorted(self.dep.modules.successors(m.module)) if m.module in self.dep.modules else []
            fns = ", ".join(f.qualname for f in m.functions[:25])
            parts.append(f"- **{m.module}** ({m.loc} lines) imports {internal or '[]'}; functions: {fns or '-'}")
        structure = "\n".join(parts)[:15000]
        key = self._key("overview", structure)
        if key not in self.cache:
            self.cache[key] = self.llm.complete(SYSTEM, OVERVIEW_TEMPLATE.format(structure=structure))
            self._save()
        return self.cache[key]

    # ---------------- simple RAG over functions (TF-IDF + cosine similarity)
    def retrieve(self, question: str, k: int = 5) -> list[str]:
        fns = self.repo.functions
        if not fns:
            return []
        docs = [f"{f.qualname} {f.module} {f.docstring or ''} {f.source}" for f in fns]
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.metrics.pairwise import cosine_similarity
            vec = TfidfVectorizer(token_pattern=r"[A-Za-z_][A-Za-z0-9_]+")
            matrix = vec.fit_transform(docs + [question])
            scores = cosine_similarity(matrix[-1], matrix[:-1])[0]
        except ImportError:  # tiny fallback: token overlap
            q = set(question.lower().split())
            scores = [len(q & set(d.lower().split())) for d in docs]
        ranked = sorted(range(len(fns)), key=lambda i: -scores[i])[:k]
        return [fns[i].id for i in ranked]

    def ask(self, question: str, k: int = 5) -> tuple[str, list[str]]:
        hits = self.retrieve(question, k)
        context = "\n\n".join(self._source_of(h, 50) for h in hits)
        return self.llm.complete(SYSTEM, ASK_TEMPLATE.format(question=question, context=context)), hits
