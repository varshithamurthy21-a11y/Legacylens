"""Command line interface.

    python -m legacylens analyze  <repo>                    # stats, hotspots, dependency graph
    python -m legacylens explain  <repo> <module:function>  # plain-English explanation
    python -m legacylens testgen  <repo> <module:function>  # generate + verify characterization tests
    python -m legacylens testgen  <repo> --all-undocumented --limit 10
    python -m legacylens ask      <repo> "where are discounts calculated?"
    python -m legacylens report   <repo> -o REPORT.md

Add --mock to any command to run offline without an API key.
Choose the AI with --provider gemini|ollama|claude (or LLM_PROVIDER in .env).
<repo> may also be a git URL (it will be cloned to a temp folder).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from .explainer import Explainer
from .graph import DependencyMap
from .llm import PROVIDERS, get_llm
from .parser import parse_repo
from .report import build_report
from .testgen import TestGenerator


def load_dotenv():
    env = Path(".env")
    if env.exists():
        import os
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def resolve_repo(path_or_url: str) -> Path:
    if path_or_url.startswith(("http://", "https://", "git@")):
        dest = Path(tempfile.mkdtemp(prefix="legacylens_"))
        subprocess.run(["git", "clone", "--depth", "1", path_or_url, str(dest)], check=True)
        return dest
    p = Path(path_or_url)
    if not p.is_dir():
        sys.exit(f"Not a directory: {p}")
    return p


def main(argv=None):
    load_dotenv()
    ap = argparse.ArgumentParser(prog="legacylens", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mock", action="store_true", help="offline mode, no API calls")
    ap.add_argument("--provider", choices=list(PROVIDERS), help="gemini | ollama | claude | mock (default: LLM_PROVIDER in .env)")
    ap.add_argument("--model", help="model name for the chosen provider")
    ap.add_argument("--backend", default="auto", choices=["auto", "tree-sitter", "ast"])
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze"); a.add_argument("repo")
    a.add_argument("--graph", choices=["modules", "calls"], help="print the graph as Mermaid")
    a.add_argument("--json", action="store_true")
    e = sub.add_parser("explain"); e.add_argument("repo"); e.add_argument("function")
    t = sub.add_parser("testgen"); t.add_argument("repo"); t.add_argument("function", nargs="?")
    t.add_argument("--all-undocumented", action="store_true"); t.add_argument("--limit", type=int, default=10)
    t.add_argument("--out", help="output folder for tests (default <repo>/tests_legacylens)")
    t.add_argument("--attempts", type=int, default=3)
    q = sub.add_parser("ask"); q.add_argument("repo"); q.add_argument("question")
    r = sub.add_parser("report"); r.add_argument("repo"); r.add_argument("-o", "--output", default="LEGACYLENS_REPORT.md")
    r.add_argument("--limit", type=int, default=15); r.add_argument("--no-llm", action="store_true")
    args = ap.parse_args(argv)

    root = resolve_repo(args.repo)
    repo = parse_repo(root, backend=args.backend)
    dep = DependencyMap(repo)

    if args.cmd == "analyze":
        data = {"stats": dep.stats(), "hotspots": dep.hotspots(), "cycles": dep.module_cycles()}
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            print("== Stats =="); [print(f"  {k:24} {v}") for k, v in data["stats"].items()]
            print("\n== Refactoring hotspots (riskiest first) ==")
            for h in data["hotspots"]:
                print(f"  {h['risk_score']:6}  {h['id']:45} dependents={h['dependents']} loc={h['loc']} documented={h['documented']}")
            if data["cycles"]:
                print("\n== Circular imports ==", *data["cycles"], sep="\n  ")
        if args.graph:
            print("\n```mermaid\n" + dep.to_mermaid(args.graph) + "\n```")
        return

    llm = get_llm(mock=args.mock, model=args.model, provider=args.provider) if not getattr(args, "no_llm", False) else None
    print(f"[legacylens] {len(repo.functions)} functions in {len(repo.modules)} modules "
          f"(parser: {repo.backend}, LLM: {getattr(llm, 'name', 'none')})", file=sys.stderr)

    if args.cmd == "explain":
        print(Explainer(dep, llm).explain_function(args.function))
    elif args.cmd == "ask":
        answer, hits = Explainer(dep, llm).ask(args.question)
        print(answer, "\n\nRetrieved:", ", ".join(hits))
    elif args.cmd == "report":
        md = build_report(dep, Explainer(dep, llm) if llm else None, explain_limit=args.limit)
        Path(args.output).write_text(md)
        print(f"Wrote {args.output}")
    elif args.cmd == "testgen":
        gen = TestGenerator(dep, llm, out_dir=args.out, max_attempts=args.attempts)
        if args.function:
            targets = [args.function]
        elif args.all_undocumented:
            targets = [fid for fid in dep.leaf_first_order()
                       if (f := repo.get_function(fid)).language == "python" and not f.is_documented
                       and not f.name.startswith("__")][: args.limit]
        else:
            sys.exit("Give a function id (module:function) or --all-undocumented")
        total = 0
        for fid in targets:
            res = gen.generate(fid)
            total += len(res.passed)
            status = f"✔ {len(res.passed)} passing" if res.ok else "✘ no reliable tests"
            print(f"{status:22} {fid}  -> {res.path or '-'}  ({'; '.join(res.log)})")
            if res.pruned:
                print(f"{'':22} pruned: {', '.join(res.pruned)}")
        print(f"\nDone: {total} passing characterization tests across {len(targets)} target(s).")


if __name__ == "__main__":
    main()
