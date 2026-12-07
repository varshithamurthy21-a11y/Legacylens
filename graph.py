"""Dependency mapping: module import graph + function call graph (built with networkx)."""
from __future__ import annotations

import networkx as nx

from .parser import FunctionInfo, Repo


class DependencyMap:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.modules = self._build_module_graph()
        self.calls = self._build_call_graph()

    # ------------------------------------------------------------ building
    def _build_module_graph(self) -> nx.DiGraph:
        g = nx.DiGraph()
        names = set(self.repo.modules)
        for m in self.repo.modules.values():
            g.add_node(m.module, file=m.file, loc=m.loc)
            for imp in m.imports:
                target = self._match_module(imp, names)
                if target and target != m.module:
                    g.add_edge(m.module, target)
        return g

    @staticmethod
    def _match_module(imp: str, names: set[str]) -> str | None:
        """Map an import string to an internal module (handles './x' JS paths and dotted prefixes)."""
        cand = imp.replace("/", ".").lstrip(".")
        for ext in (".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"):
            cand = cand.removesuffix(ext)
        if cand in names:
            return cand
        for n in names:  # relative JS import: './utils' -> 'src.utils'
            if n.endswith("." + cand) or n == cand.split(".")[-1]:
                return n
        return None

    def _build_call_graph(self) -> nx.DiGraph:
        g = nx.DiGraph()
        by_name: dict[str, list[FunctionInfo]] = {}
        for f in self.repo.functions:
            g.add_node(f.id, module=f.module, documented=f.is_documented, loc=f.loc)
            by_name.setdefault(f.name, []).append(f)
            if f.class_name:  # calling a class constructs it -> link to __init__/constructor
                if f.name in ("__init__", "constructor"):
                    by_name.setdefault(f.class_name, []).append(f)
        for f in self.repo.functions:
            imported = set(self.modules.successors(f.module)) if f.module in self.modules else set()
            for call in f.calls:
                cands = [c for c in by_name.get(call, []) if c.id != f.id]
                if not cands:
                    continue
                # prefer: same module (same class first) > imported modules > unique global match
                same = [c for c in cands if c.module == f.module]
                same_cls = [c for c in same if f.class_name and c.class_name == f.class_name]
                imp = [c for c in cands if c.module in imported]
                chosen = same_cls or same or imp or (cands if len(cands) == 1 else [])
                for c in chosen:
                    g.add_edge(f.id, c.id)
        return g

    # ------------------------------------------------------------ queries
    def callers(self, fid: str) -> list[str]:
        return sorted(self.calls.predecessors(fid)) if fid in self.calls else []

    def callees(self, fid: str) -> list[str]:
        return sorted(self.calls.successors(fid)) if fid in self.calls else []

    def impact(self, fid: str) -> list[str]:
        """Everything that (transitively) depends on this function — what could break if you change it."""
        return sorted(nx.ancestors(self.calls, fid)) if fid in self.calls else []

    def leaf_first_order(self) -> list[str]:
        """Functions ordered so callees come before callers (best order to explain/test)."""
        cond = nx.condensation(self.calls)
        order = []
        for comp in reversed(list(nx.topological_sort(cond))):
            order += sorted(cond.nodes[comp]["members"])
        return order

    def module_cycles(self) -> list[list[str]]:
        return [c for c in nx.simple_cycles(self.modules) if len(c) > 1][:20]

    def hotspots(self, top: int = 10) -> list[dict]:
        """Rank functions by refactoring risk: many dependents, undocumented, long."""
        rows = []
        for f in self.repo.functions:
            dependents = len(self.impact(f.id))
            score = dependents * 2 + f.loc / 10 + (3 if not f.is_documented else 0)
            rows.append({"id": f.id, "dependents": dependents, "loc": f.loc,
                         "documented": f.is_documented, "risk_score": round(score, 1)})
        return sorted(rows, key=lambda r: -r["risk_score"])[:top]

    def stats(self) -> dict:
        fns = self.repo.functions
        undocumented = [f for f in fns if not f.is_documented]
        return {
            "backend": self.repo.backend,
            "modules": len(self.repo.modules),
            "functions": len(fns),
            "lines_of_code": sum(m.loc for m in self.repo.modules.values()),
            "undocumented_functions": len(undocumented),
            "documentation_coverage": f"{(1 - len(undocumented) / len(fns)) * 100:.0f}%" if fns else "n/a",
            "import_edges": self.modules.number_of_edges(),
            "call_edges": self.calls.number_of_edges(),
            "module_cycles": len(self.module_cycles()),
            "parse_errors": [m.file for m in self.repo.modules.values() if m.parse_error],
        }

    # ------------------------------------------------------------ export
    @staticmethod
    def _dot_id(s: str) -> str:
        return '"' + s.replace('"', "'") + '"'

    def to_dot(self, kind: str = "modules") -> str:
        g = self.modules if kind == "modules" else self.calls
        lines = ["digraph G {", "  rankdir=LR;", '  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10];']
        for n, data in g.nodes(data=True):
            color = "#d9f2e6" if data.get("documented", True) else "#fde2e2"
            label = n.split(":")[-1] if kind != "modules" else n
            lines.append(f"  {self._dot_id(n)} [label={self._dot_id(label)}, fillcolor=\"{color}\"];")
        for a, b in g.edges():
            lines.append(f"  {self._dot_id(a)} -> {self._dot_id(b)};")
        lines.append("}")
        return "\n".join(lines)

    def to_mermaid(self, kind: str = "modules") -> str:
        g = self.modules if kind == "modules" else self.calls
        ids = {n: f"n{i}" for i, n in enumerate(g.nodes)}
        out = ["graph LR"]
        for n in g.nodes:
            out.append(f'  {ids[n]}["{n.split(":")[-1] if kind != "modules" else n}"]')
        for a, b in g.edges():
            out.append(f"  {ids[a]} --> {ids[b]}")
        return "\n".join(out)
