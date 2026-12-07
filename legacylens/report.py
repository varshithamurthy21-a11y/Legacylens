"""Builds a Markdown 'codebase guide' combining stats, dependency map and explanations."""
from __future__ import annotations

from datetime import date

from .explainer import Explainer
from .graph import DependencyMap


def build_report(dep: DependencyMap, explainer: Explainer | None = None,
                 explain_limit: int = 15, only_undocumented: bool = True) -> str:
    s = dep.stats()
    out = [f"# LegacyLens report — `{dep.repo.root.name}`", f"_Generated {date.today()}_", ""]
    out += ["## At a glance", "", "| Metric | Value |", "|---|---|"]
    out += [f"| {k.replace('_', ' ').capitalize()} | {v if not isinstance(v, list) else (', '.join(v) or 'none')} |"
            for k, v in s.items()]
    if explainer:
        out += ["", "## What this codebase does", "", explainer.overview()]
    out += ["", "## Module dependency map", "", "```mermaid", dep.to_mermaid("modules"), "```"]
    cycles = dep.module_cycles()
    if cycles:
        out += ["", "**Circular imports:** " + "; ".join(" → ".join(c + [c[0]]) for c in cycles)]
    out += ["", "## Refactoring hotspots", "",
            "| Function | Dependents | Lines | Documented | Risk score |", "|---|---|---|---|---|"]
    for h in dep.hotspots():
        out.append(f"| `{h['id']}` | {h['dependents']} | {h['loc']} | {'yes' if h['documented'] else 'no'} | {h['risk_score']} |")
    if explainer:
        targets = [fid for fid in dep.leaf_first_order()
                   if not only_undocumented or not dep.repo.get_function(fid).is_documented][:explain_limit]
        out += ["", f"## Function explanations ({len(targets)}, leaf-first order)"]
        for fid in targets:
            f = dep.repo.get_function(fid)
            out += ["", f"### `{fid}`", f"_{f.file}, lines {f.lineno}-{f.end_lineno}_", "",
                    explainer.explain_function(fid)]
    return "\n".join(out) + "\n"
