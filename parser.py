"""Repository ingestion: find source files and extract functions, classes, calls and imports.

Two backends:
* tree-sitter (preferred, multi-language: Python + JavaScript/TypeScript) when
  `tree_sitter`, `tree_sitter_python` and `tree_sitter_javascript` are installed;
* Python's built-in `ast` module as a zero-dependency fallback for Python files.
"""
from __future__ import annotations

import ast
import os
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv", "env",
             "build", "dist", ".tox", ".mypy_cache", ".pytest_cache", ".legacylens", "site-packages"}
PY_EXT = {".py"}
JS_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}


@dataclass
class FunctionInfo:
    qualname: str              # e.g. "Cart.total" or "calc_price"
    name: str
    module: str                # dotted module path, e.g. "legacy_shop.pricing"
    file: str                  # path relative to repo root
    language: str
    lineno: int
    end_lineno: int
    source: str
    docstring: str | None = None
    params: list[str] = field(default_factory=list)
    calls: set[str] = field(default_factory=set)   # bare names of things it calls
    class_name: str | None = None

    @property
    def id(self) -> str:
        return f"{self.module}:{self.qualname}"

    @property
    def is_documented(self) -> bool:
        return bool(self.docstring and self.docstring.strip())

    @property
    def loc(self) -> int:
        return self.end_lineno - self.lineno + 1


@dataclass
class ModuleInfo:
    module: str
    file: str
    language: str
    loc: int
    imports: list[str] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    parse_error: str | None = None


@dataclass
class Repo:
    root: Path
    modules: dict[str, ModuleInfo]
    backend: str

    @property
    def functions(self) -> list[FunctionInfo]:
        return [f for m in self.modules.values() for f in m.functions]

    def get_function(self, fid: str) -> FunctionInfo | None:
        for f in self.functions:
            if f.id == fid or f.qualname == fid:
                return f
        return None


# ---------------------------------------------------------------- helpers

def module_name_for(root: Path, path: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] in ("__init__", "index"):
        parts = parts[:-1] or [path.parent.name]
    return ".".join(parts)


def iter_source_files(root: Path, include_tests: bool = True):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix in PY_EXT | JS_EXT:
                if not include_tests and (fn.startswith("test_") or "tests" in p.parts):
                    continue
                yield p


def _resolve_relative(module: str, is_package: bool, level: int, target: str | None) -> str:
    base = module.split(".")
    if not is_package:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join([*base, target] if target else base)


# ---------------------------------------------------------------- ast backend (Python)

class _CallCollector(ast.NodeVisitor):
    def __init__(self):
        self.calls: set[str] = set()

    def visit_Call(self, node: ast.Call):
        fn = node.func
        if isinstance(fn, ast.Name):
            self.calls.add(fn.id)
        elif isinstance(fn, ast.Attribute):
            self.calls.add(fn.attr)
        self.generic_visit(node)


def _ast_function(node, module, rel, lines, class_name=None) -> FunctionInfo:
    collector = _CallCollector()
    for stmt in node.body:
        collector.visit(stmt)
    args = node.args
    params = [a.arg for a in args.posonlyargs + args.args + args.kwonlyargs]
    if args.vararg:
        params.append("*" + args.vararg.arg)
    if args.kwarg:
        params.append("**" + args.kwarg.arg)
    start = (node.decorator_list[0].lineno if node.decorator_list else node.lineno)
    qual = f"{class_name}.{node.name}" if class_name else node.name
    return FunctionInfo(
        qualname=qual, name=node.name, module=module, file=rel, language="python",
        lineno=start, end_lineno=node.end_lineno,
        source="\n".join(lines[start - 1: node.end_lineno]),
        docstring=ast.get_docstring(node), params=params, calls=collector.calls,
        class_name=class_name,
    )


def parse_python_ast(root: Path, path: Path) -> ModuleInfo:
    rel = str(path.relative_to(root))
    module = module_name_for(root, path)
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    info = ModuleInfo(module=module, file=rel, language="python", loc=len(lines))
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        info.parse_error = f"SyntaxError: {exc}"
        return info
    is_pkg = path.name == "__init__.py"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            info.imports += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = (_resolve_relative(module, is_pkg, node.level, node.module)
                    if node.level else node.module or "")
            info.imports.append(base)
            # `from pkg import submodule` – record candidates too; the graph keeps only real modules
            info.imports += [f"{base}.{a.name}" for a in node.names if a.name != "*"]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info.functions.append(_ast_function(node, module, rel, lines))
        elif isinstance(node, ast.ClassDef):
            info.classes.append(node.name)
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    info.functions.append(_ast_function(sub, module, rel, lines, node.name))
    return info


# ---------------------------------------------------------------- tree-sitter backend

def _load_tree_sitter():
    """Return {ext: Parser} for available grammars, or None if tree-sitter isn't installed."""
    try:
        from tree_sitter import Language, Parser
    except ImportError:
        return None
    parsers = {}
    try:
        import tree_sitter_python as tspy
        p = Parser(Language(tspy.language()))
        for ext in PY_EXT:
            parsers[ext] = ("python", p)
    except Exception:
        pass
    try:
        import tree_sitter_javascript as tsjs
        p = Parser(Language(tsjs.language()))
        for ext in JS_EXT - {".ts", ".tsx"}:
            parsers[ext] = ("javascript", p)
    except Exception:
        pass
    try:
        import tree_sitter_typescript as tsts
        parsers[".ts"] = ("typescript", Parser(Language(tsts.language_typescript())))
        parsers[".tsx"] = ("typescript", Parser(Language(tsts.language_tsx())))
    except Exception:
        pass
    return parsers or None


def _txt(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _ts_walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def _ts_calls(body, src) -> set[str]:
    calls = set()
    for n in _ts_walk(body):
        if n.type in ("call", "call_expression", "new_expression"):
            fn = n.child_by_field_name("function") or n.child_by_field_name("constructor")
            if fn is None:
                continue
            if fn.type in ("attribute", "member_expression"):
                prop = fn.child_by_field_name("attribute") or fn.child_by_field_name("property")
                if prop is not None:
                    calls.add(_txt(prop, src))
            elif fn.type == "identifier":
                calls.add(_txt(fn, src))
    return calls


def _ts_params(fn_node, src) -> list[str]:
    params = fn_node.child_by_field_name("parameters")
    if params is None:
        return []
    out = []
    for p in params.named_children:
        if p.type == "comment":
            continue
        name = p.child_by_field_name("name") or p.child_by_field_name("pattern") or p
        out.append(_txt(name, src).split(":")[0].split("=")[0].strip())
    return out


def _py_docstring(fn_node, src):
    body = fn_node.child_by_field_name("body")
    if body is None or not body.named_children:
        return None
    first = body.named_children[0]
    if first.type == "expression_statement" and first.named_children and first.named_children[0].type == "string":
        raw = _txt(first.named_children[0], src)
        try:
            return ast.literal_eval(raw)
        except Exception:
            return raw.strip("\"'")
    return None


def _js_doc_comment(node, src):
    prev = node.prev_named_sibling
    if prev is not None and prev.type == "comment" and _txt(prev, src).startswith("/**"):
        return _txt(prev, src)
    return None


def parse_with_tree_sitter(root: Path, path: Path, language: str, parser) -> ModuleInfo:
    rel = str(path.relative_to(root))
    module = module_name_for(root, path)
    src = path.read_bytes()
    tree = parser.parse(src)
    info = ModuleInfo(module=module, file=rel, language=language, loc=src.count(b"\n") + 1)
    if tree.root_node.has_error:
        info.parse_error = "tree-sitter reported syntax errors (partial parse)"
    is_pkg = path.name == "__init__.py"

    def add_fn(fn_node, name, class_name=None, outer=None):
        outer = outer or fn_node
        qual = f"{class_name}.{name}" if class_name else name
        body = fn_node.child_by_field_name("body") or fn_node
        doc = _py_docstring(fn_node, src) if language == "python" else _js_doc_comment(outer, src)
        info.functions.append(FunctionInfo(
            qualname=qual, name=name, module=module, file=rel, language=language,
            lineno=outer.start_point[0] + 1, end_lineno=outer.end_point[0] + 1,
            source=_txt(outer, src), docstring=doc, params=_ts_params(fn_node, src),
            calls=_ts_calls(body, src), class_name=class_name))

    for n in _ts_walk(tree.root_node):
        t = n.type
        # ---- imports
        if language == "python" and t == "import_statement":
            for c in n.named_children:
                nm = c.child_by_field_name("name") if c.type == "aliased_import" else c
                info.imports.append(_txt(nm, src))
        elif language == "python" and t == "import_from_statement":
            mod_node = n.child_by_field_name("module_name")
            raw = _txt(mod_node, src) if mod_node else ""
            level = len(raw) - len(raw.lstrip("."))
            base = _resolve_relative(module, is_pkg, level, raw.lstrip(".") or None) if level else raw
            info.imports.append(base)
            for c in n.children_by_field_name("name"):
                nm = c.child_by_field_name("name") if c.type == "aliased_import" else c
                info.imports.append(f"{base}.{_txt(nm, src)}")
        elif language != "python" and t == "import_statement":
            s = n.child_by_field_name("source")
            if s is not None:
                info.imports.append(_txt(s, src).strip("'\"`"))
        elif language != "python" and t == "call_expression":
            fn = n.child_by_field_name("function")
            args = n.child_by_field_name("arguments")
            if fn is not None and _txt(fn, src) == "require" and args is not None and args.named_children:
                info.imports.append(_txt(args.named_children[0], src).strip("'\"`"))

    # ---- top-level functions & classes
    for top in tree.root_node.named_children:
        node, outer = top, top
        if node.type in ("decorated_definition", "export_statement"):
            inner = node.child_by_field_name("definition") or node.child_by_field_name("declaration")
            if inner is None:
                continue
            node = inner
        if node.type in ("function_definition", "function_declaration", "generator_function_declaration"):
            add_fn(node, _txt(node.child_by_field_name("name"), src), outer=outer)
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for decl in node.named_children:
                val = decl.child_by_field_name("value")
                if val is not None and val.type in ("arrow_function", "function_expression", "function"):
                    add_fn(val, _txt(decl.child_by_field_name("name"), src), outer=outer)
        elif node.type in ("class_definition", "class_declaration"):
            cname = _txt(node.child_by_field_name("name"), src)
            info.classes.append(cname)
            body = node.child_by_field_name("body")
            for m in (body.named_children if body else []):
                m_outer = m
                if m.type == "decorated_definition":
                    m = m.child_by_field_name("definition")
                if m is not None and m.type in ("function_definition", "method_definition"):
                    add_fn(m, _txt(m.child_by_field_name("name"), src), cname, outer=m_outer)
    return info


# ---------------------------------------------------------------- entry point

def parse_repo(root: str | Path, include_tests: bool = False, backend: str = "auto") -> Repo:
    root = Path(root).resolve()
    ts = _load_tree_sitter() if backend in ("auto", "tree-sitter") else None
    if backend == "tree-sitter" and not ts:
        raise RuntimeError("tree-sitter not installed: pip install tree-sitter tree-sitter-python tree-sitter-javascript")
    used = "tree-sitter" if ts else "python-ast"
    modules: dict[str, ModuleInfo] = {}
    for path in iter_source_files(root, include_tests=include_tests):
        if ts and path.suffix in ts:
            lang, parser = ts[path.suffix]
            info = parse_with_tree_sitter(root, path, lang, parser)
        elif path.suffix in PY_EXT:
            info = parse_python_ast(root, path)
        else:
            continue  # JS/TS needs tree-sitter
        modules[info.module] = info
    return Repo(root=root, modules=modules, backend=used)
