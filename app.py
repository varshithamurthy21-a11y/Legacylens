"""LegacyLens web UI — run with:  streamlit run app.py"""
import html
import os
from pathlib import Path

import streamlit as st

from legacylens.cli import load_dotenv, resolve_repo
from legacylens.explainer import Explainer
from legacylens.graph import DependencyMap
from legacylens.llm import PROVIDERS, LLMError, MockLLM, default_model, default_provider, get_llm
from legacylens.parser import parse_repo
from legacylens.report import build_report
from legacylens.testgen import TestGenerator

load_dotenv()
HERE = Path(__file__).parent
SAMPLE = HERE / "examples"

st.set_page_config(page_title="LegacyLens", page_icon="🔎", layout="wide")


def safe(fn, *args, **kwargs):
    """Run an AI step; show a clear message instead of a traceback if the AI provider fails."""
    try:
        return fn(*args, **kwargs)
    except LLMError as exc:
        st.error(str(exc))
        st.stop()

# ---------------------------------------------------------------- theme
C = {"bg": "#18142C", "side": "#130F24", "surface": "#221C3D", "line": "#3A315E", "text": "#EEEAF8",
     "muted": "#A89FC6", "pencil": "#B59BFF", "ok": "#7FDBA8", "risk": "#FF8FA3"}   # Violet Night

st.markdown(f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap');

.stApp, .stApp :is(p, li, label, h1, h2, h3, h4, input, textarea, button, td, th) {{
  font-family: 'IBM Plex Sans', system-ui, sans-serif;
}}
code, pre, .stCode, [data-testid="stCode"] * {{ font-family: 'IBM Plex Mono', ui-monospace, monospace !important; }}

.stApp {{ background-color: {C['bg']}; }}
[data-testid="stHeader"] {{ background: transparent; }}
.block-container {{ padding-top: 2.2rem; max-width: 1240px; }}

/* sidebar: quiet settings panel */
[data-testid="stSidebar"] {{ background: {C['side']}; border-right: 1px solid {C['line']}; }}
[data-testid="stSidebar"] h3 {{ font-size: 1rem; font-weight: 600; margin-bottom: .25rem; }}

/* hero */
.ll-hero {{ padding: .5rem 0 1.4rem; border-bottom: 1px solid {C['line']}; margin-bottom: 1.4rem; }}
.ll-hero h1 {{ font-size: 2.6rem; font-weight: 700; letter-spacing: -.02em; margin: 0; line-height: 1.1; color: {C['text']}; }}
.ll-hero p {{ font-size: 1.08rem; color: {C['muted']}; margin: .45rem 0 0; max-width: 60ch; }}

/* stat strip: plain figures separated by hairlines, not cards */
.ll-stats {{ display: flex; flex-wrap: wrap; border: 1px solid {C['line']}; border-radius: 10px;
            background: {C['surface']}cc; margin: .4rem 0 1.4rem; }}
.ll-stat {{ flex: 1 1 140px; padding: .85rem 1.1rem; border-right: 1px solid {C['line']}; }}
.ll-stat:last-child {{ border-right: none; }}
.ll-stat b {{ display: block; font-size: 1.55rem; font-weight: 600; color: {C['text']}; }}
.ll-stat span {{ font-size: .85rem; color: {C['muted']}; }}
.ll-stat.risk b {{ color: {C['risk']}; }}
.ll-stat.ok b {{ color: {C['ok']}; }}

/* status line under the project bar */
.ll-status {{ color: {C['muted']}; font-size: .9rem; margin-top: -.3rem; }}
.ll-status code {{ color: {C['text']}; background: transparent; padding: 0; }}

/* tabs: underline style in pencil yellow */
.stTabs [data-baseweb="tab-list"] {{ gap: 1.6rem; border-bottom: 1px solid {C['line']}; }}
.stTabs [data-baseweb="tab"] {{ padding: .6rem 0; font-weight: 500; color: {C['muted']}; }}
.stTabs [aria-selected="true"] {{ color: {C['text']}; }}
.stTabs [data-baseweb="tab-highlight"] {{ background-color: {C['pencil']}; height: 3px; }}

/* buttons */
.stButton button, .stDownloadButton button, [data-testid="stFormSubmitButton"] button {{
  border-radius: 8px; font-weight: 600; border: 1px solid {C['line']};
}}
button[kind="primary"], button[data-testid="stBaseButton-primary"],
button[kind="primaryFormSubmit"], button[data-testid="stBaseButton-primaryFormSubmit"] {{
  background: {C['pencil']} !important; color: {C['bg']} !important; border: none !important;
}}
button:focus-visible {{ outline: 2px solid {C['pencil']} !important; outline-offset: 2px; }}

/* inputs & bordered containers */
[data-baseweb="input"], [data-baseweb="select"] > div, textarea {{ border-radius: 8px !important; }}
[data-testid="stVerticalBlockBorderWrapper"] {{ border-color: {C['line']} !important; border-radius: 10px; }}

/* small pill for documented / undocumented */
.ll-pill {{ display: inline-block; padding: .1rem .55rem; border-radius: 999px; font-size: .8rem; font-weight: 500;
           border: 1px solid currentColor; }}
.ll-pill.ok {{ color: {C['ok']}; }}
.ll-pill.risk {{ color: {C['risk']}; }}

@media (prefers-reduced-motion: reduce) {{ * {{ transition: none !important; animation: none !important; }} }}
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------- optional password (set APP_PASSWORD when deployed)
pwd = os.getenv("APP_PASSWORD")
if pwd and not st.session_state.get("authed"):
    st.markdown('<div class="ll-hero"><h1>LegacyLens</h1><p>This workspace is private.</p></div>', unsafe_allow_html=True)
    with st.form("login"):
        entered = st.text_input("Password", type="password")
        if st.form_submit_button("Unlock", type="primary"):
            if entered == pwd:
                st.session_state.authed = True
                st.rerun()
            st.error("That password isn't right. Check it and try again.")
    st.stop()

# ---------------------------------------------------------------- sidebar: settings only
with st.sidebar:
    st.markdown("### Settings")
    names = list(PROVIDERS)
    provider = st.selectbox("AI provider", names, index=names.index(default_provider()),
                            format_func=lambda p: PROVIDERS[p][0])
    hint = {"gemini": "Free key: aistudio.google.com → Get API key. Put it in .env as GEMINI_API_KEY.",
            "ollama": "Free and private. Install Ollama from ollama.com, then run  ollama pull qwen2.5-coder:7b",
            "claude": "Needs ANTHROPIC_API_KEY with credits in .env.",
            "mock": "Placeholder answers so you can try the app without any AI."}[provider]
    st.caption(hint)
    model = st.text_input("Model", value=default_model(provider), disabled=provider == "mock",
                          key=f"model_{provider}")
    attempts = st.slider("Test fix attempts", 1, 5, 3,
                         help="How many times the AI may correct a failing test before it is dropped.")
    st.divider()
    st.markdown("### How it works")
    st.caption("1. Open a project.  \n2. Find the riskiest functions.  \n3. Read plain-English explanations.  \n"
               "4. Generate tests that pass today.  \n5. Refactor with a safety net.")

# ---------------------------------------------------------------- hero
st.markdown("""
<div class="ll-hero">
  <h1>LegacyLens</h1>
  <p>Read old, undocumented code in plain English, see what depends on what,
  and lock today's behaviour with tests before you change anything.</p>
</div>
""", unsafe_allow_html=True)


@st.cache_resource(show_spinner="Reading the project…")
def load(path: str) -> DependencyMap:
    return DependencyMap(parse_repo(resolve_repo(path)))


# ---------------------------------------------------------------- project bar
if "project" not in st.session_state:
    st.session_state.project = str(SAMPLE)

with st.container(border=True):
    st.markdown("**Open a project**")
    with st.form("project_form", border=False):
        c1, c2, c3 = st.columns([1.3, 3, 1], vertical_alignment="bottom")
        source = c1.selectbox("Source", ["Sample project", "Folder on this computer", "GitHub link"])
        placeholder = {"Sample project": "legacy_shop — a small, messy shop codebase",
                       "Folder on this computer": r"C:\Users\you\projects\old-app",
                       "GitHub link": "https://github.com/owner/repo"}[source]
        location = c2.text_input("Location", placeholder=placeholder, disabled=source == "Sample project",
                                 label_visibility="visible")
        submitted = c3.form_submit_button("Open project", type="primary")
    if submitted:
        target = str(SAMPLE) if source == "Sample project" else location.strip()
        if not target:
            st.error("Enter a folder path or GitHub link, then open the project again.")
        else:
            load.clear()
            st.session_state.project = target

try:
    dep = load(st.session_state.project)
except Exception as exc:
    st.error(f"Couldn't open that project: {exc}")
    st.stop()

try:
    llm = get_llm(provider=provider, model=model)
except LLMError as exc:
    st.warning(f"{exc}  Showing demo answers for now.")
    llm = MockLLM()

repo = dep.repo
explainer = Explainer(dep, llm)
name = "legacy_shop (sample)" if Path(st.session_state.project) == SAMPLE else repo.root.name
st.markdown(f'<p class="ll-status">Viewing <code>{html.escape(name)}</code> · parser: {repo.backend} · '
            f'AI: {html.escape(llm.name)}</p>',
            unsafe_allow_html=True)

# ---------------------------------------------------------------- stats
s = dep.stats()
undocumented = s["undocumented_functions"]
st.markdown(f"""
<div class="ll-stats">
  <div class="ll-stat"><b>{s['modules']}</b><span>modules</span></div>
  <div class="ll-stat"><b>{s['functions']}</b><span>functions</span></div>
  <div class="ll-stat"><b>{s['lines_of_code']:,}</b><span>lines of code</span></div>
  <div class="ll-stat {'risk' if undocumented else 'ok'}"><b>{s['documentation_coverage']}</b><span>documented</span></div>
  <div class="ll-stat {'risk' if s['module_cycles'] else 'ok'}"><b>{s['module_cycles']}</b><span>circular imports</span></div>
</div>
""", unsafe_allow_html=True)
if s["parse_errors"]:
    st.warning("Some files couldn't be fully read: " + ", ".join(s["parse_errors"]))


def themed_dot(kind: str) -> str:
    g = dep.modules if kind == "modules" else dep.calls
    q = lambda x: '"' + x.replace('"', "'") + '"'
    out = ["digraph G {", '  bgcolor="transparent"; rankdir=LR; pad=0.3; nodesep=0.35; ranksep=0.6;',
           f'  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=11, '
           f'fontcolor="{C["text"]}", fillcolor="{C["surface"]}", color="{C["line"]}", penwidth=1.2];',
           f'  edge [color="{C["muted"]}", arrowsize=0.7];']
    for n, d in g.nodes(data=True):
        border = C["risk"] if d.get("documented") is False else C["ok"] if kind == "calls" else C["line"]
        out.append(f'  {q(n)} [label={q(n.split(":")[-1])}, color="{border}"];')
    out += [f"  {q(a)} -> {q(b)};" for a, b in g.edges()]
    return "\n".join(out + ["}"])


fn_ids = [f.id for f in sorted(repo.functions, key=lambda f: (f.is_documented, f.id))]
tab_map, tab_fn, tab_tests, tab_ask, tab_report = st.tabs(
    ["Map", "Explain a function", "Generate tests", "Ask the code", "Report"])

# ---------------------------------------------------------------- map
with tab_map:
    left, right = st.columns([3, 2], gap="large")
    with left:
        kind = st.segmented_control("Show", ["calls", "modules"], default="calls",
                                    format_func=lambda k: "Function calls" if k == "calls" else "Module imports")
        st.graphviz_chart(themed_dot(kind or "calls"))
        if (kind or "calls") == "calls":
            st.caption("Red outline: no documentation. Green outline: documented. Arrows point from caller to callee.")
    with right:
        st.markdown("**Riskiest to change**")
        st.caption("Ranked by how much depends on it, its size, and missing docs.")
        rows = [{"Function": h["id"].split(":")[-1], "Module": h["id"].split(":")[0],
                 "Depends on it": h["dependents"], "Lines": h["loc"], "Risk": h["risk_score"]}
                for h in dep.hotspots(12)]
        st.dataframe(rows, hide_index=True)
        if st.button("Explain this codebase"):
            with st.spinner("Reading the whole project…"):
                st.markdown(safe(explainer.overview))

# ---------------------------------------------------------------- explain
with tab_fn:
    fid = st.selectbox("Function", fn_ids, help="Undocumented functions are listed first.",
                       format_func=lambda x: x.replace(":", "  ›  "))
    if fid:
        f = repo.get_function(fid)
        left, right = st.columns(2, gap="large")
        with left:
            pill = '<span class="ll-pill ok">documented</span>' if f.is_documented else '<span class="ll-pill risk">undocumented</span>'
            st.markdown(f"{pill}&nbsp; <span class='ll-status'>{html.escape(f.file)}, lines {f.lineno}–{f.end_lineno}</span>",
                        unsafe_allow_html=True)
            st.code(f.source, language=f.language, line_numbers=True)
            impact = dep.impact(fid)
            st.markdown("**Calls:** " + (", ".join(f"`{x.split(':')[-1]}`" for x in dep.callees(fid)) or "nothing in this project"))
            st.markdown("**Called by:** " + (", ".join(f"`{x.split(':')[-1]}`" for x in dep.callers(fid)) or "nothing (possibly an entry point)"))
            st.markdown(f"**If you change it:** {len(impact)} other function(s) could be affected.")
        with right:
            with st.container(border=True):
                if st.button("Explain in plain English", type="primary", key="explain_btn"):
                    with st.spinner("Reading the code…"):
                        st.session_state[f"exp_{fid}"] = safe(explainer.explain_function, fid)
                st.markdown(st.session_state.get(f"exp_{fid}", "_The explanation will appear here._"))

# ---------------------------------------------------------------- tests
with tab_tests:
    st.markdown("The AI writes pytest tests, LegacyLens **runs them against the real code**, sends failures back "
                "to be corrected, and drops anything that still fails. You keep only tests that pass today.")
    st.caption("Generated tests run this project's code. Only use projects you trust.")
    py_ids = [x for x in fn_ids if repo.get_function(x).language == "python"]
    targets = st.multiselect("Functions to cover", py_ids, default=py_ids[:1],
                             format_func=lambda x: x.replace(":", "  ›  "))
    if st.button("Generate and verify tests", type="primary", disabled=not targets):
        gen = TestGenerator(dep, llm, max_attempts=attempts)
        progress = st.progress(0.0)
        for i, t in enumerate(targets, 1):
            with st.spinner(f"Writing and running tests for {t.split(':')[-1]}…"):
                res = safe(gen.generate, t)
            progress.progress(i / len(targets))
            label = f"{'✅' if res.ok else '⚠️'}  {t.split(':')[-1]} — {len(res.passed)} passing test(s)"
            with st.expander(label, expanded=res.ok):
                st.caption(" · ".join(res.log))
                if res.pruned:
                    st.warning("Dropped because they couldn't be made to pass: " + ", ".join(res.pruned))
                if res.path:
                    code = res.path.read_text()
                    st.code(code, language="python")
                    st.download_button("Download test file", code, file_name=res.path.name, key=f"dl_{t}")

# ---------------------------------------------------------------- ask
with tab_ask:
    with st.form("ask_form", border=False):
        q = st.text_input("Question", placeholder="Where is tax calculated, and which rate applies?")
        asked = st.form_submit_button("Ask", type="primary")
    if asked and q.strip():
        with st.spinner("Searching the code…"):
            answer, hits = safe(explainer.ask, q)
        with st.container(border=True):
            st.markdown(answer)
        st.caption("Based on: " + ", ".join(h.split(":")[-1] for h in hits))

# ---------------------------------------------------------------- report
with tab_report:
    st.markdown("A single Markdown guide to this codebase: stats, dependency diagram, riskiest functions "
                "and plain-English explanations.")
    c1, c2 = st.columns([1, 3], vertical_alignment="bottom")
    limit = c1.number_input("Functions to explain", 1, 200, 15)
    if c2.button("Build report", type="primary"):
        with st.spinner("Writing the report…"):
            st.session_state.report_md = safe(build_report, dep, explainer, explain_limit=int(limit))
    if st.session_state.get("report_md"):
        st.download_button("Download LEGACYLENS_REPORT.md", st.session_state.report_md,
                           file_name="LEGACYLENS_REPORT.md")
        with st.container(border=True):
            st.markdown(st.session_state.report_md)
