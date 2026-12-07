import shutil
from pathlib import Path

import pytest

from legacylens.explainer import Explainer
from legacylens.graph import DependencyMap
from legacylens.llm import MockLLM, extract_code_block
from legacylens.parser import parse_repo
from legacylens.testgen import TestGenerator, _prune_tests

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture()
def repo_copy(tmp_path):
    shutil.copytree(EXAMPLES / "legacy_shop", tmp_path / "legacy_shop")
    return tmp_path


@pytest.fixture()
def dep(repo_copy):
    return DependencyMap(parse_repo(repo_copy, backend="ast"))


def test_parser_finds_functions_and_methods(dep):
    ids = {f.id for f in dep.repo.functions}
    assert "legacy_shop.pricing:calc" in ids
    assert "legacy_shop.inventory:Inv.take" in ids
    calc = dep.repo.get_function("legacy_shop.pricing:calc")
    assert calc.params == ["items", "cust_type", "cpn"]
    assert {"disc", "apply_cpn", "tax", "rnd2"} <= calc.calls


def test_call_graph_and_impact(dep):
    assert set(dep.callees("legacy_shop.pricing:calc")) == {
        "legacy_shop.pricing:disc", "legacy_shop.pricing:apply_cpn",
        "legacy_shop.pricing:tax", "legacy_shop.util:rnd2"}
    # changing clamp can break apply_cpn and, through it, calc
    assert dep.impact("legacy_shop.util:clamp") == ["legacy_shop.pricing:apply_cpn", "legacy_shop.pricing:calc"]


def test_leaf_first_order_puts_callees_first(dep):
    order = dep.leaf_first_order()
    assert order.index("legacy_shop.util:clamp") < order.index("legacy_shop.pricing:apply_cpn") < order.index("legacy_shop.pricing:calc")


def test_module_graph(dep):
    assert ("legacy_shop.pricing", "legacy_shop.util") in dep.modules.edges
    assert ("legacy_shop.pricing", "legacy_shop.cfg") in dep.modules.edges
    assert dep.stats()["documentation_coverage"] == "0%"


def test_explainer_caches(dep, tmp_path):
    calls = []

    class Counting(MockLLM):
        def complete(self, system, prompt, temperature=0.2):
            calls.append(prompt)
            return super().complete(system, prompt)

    ex = Explainer(dep, Counting(), cache_dir=tmp_path / "c")
    ex.explain_function("legacy_shop.pricing:disc")
    ex.explain_function("legacy_shop.pricing:disc")
    assert len(calls) == 1
    assert "FUNCTION_NAME: disc" in calls[0]


def test_retrieval_finds_relevant_function(dep, tmp_path):
    hits = Explainer(dep, MockLLM(), cache_dir=tmp_path).retrieve("coupon FLAT PCT", k=2)
    assert "legacy_shop.pricing:apply_cpn" in hits


class ScriptedLLM:
    """First draft has one wrong expectation; the 'fix' keeps it wrong -> it must be pruned."""
    name = "scripted"

    def __init__(self):
        self.n = 0

    def complete(self, system, prompt, temperature=0.2):
        self.n += 1
        return '''```python
import pytest
from legacy_shop.pricing import tax

def test_small_amount_uses_low_rate():
    assert tax(100) == pytest.approx(12.0)

def test_large_amount_uses_high_rate():
    assert tax(1000) == pytest.approx(180.0)

def test_negative_is_zero():
    assert tax(-5) == 0

def test_wrong_expectation():
    assert tax(500) == pytest.approx(90.0)   # actually 60.0 (500 is not > 500)
```'''


def test_testgen_verifies_and_prunes(dep, repo_copy):
    llm = ScriptedLLM()
    gen = TestGenerator(dep, llm, out_dir=repo_copy / "generated", max_attempts=2)
    res = gen.generate("legacy_shop.pricing:tax")
    assert llm.n == 2                       # draft + one fix attempt
    assert res.pruned == ["test_wrong_expectation"]
    assert sorted(res.passed) == ["test_large_amount_uses_high_rate", "test_negative_is_zero",
                                  "test_small_amount_uses_low_rate"]
    assert "test_wrong_expectation" not in res.path.read_text()


def test_testgen_drops_unimportable_file(dep, repo_copy):
    class Broken:
        name = "broken"
        def complete(self, *a, **k):
            return "```python\nfrom legacy_shop.pricing import does_not_exist\n\ndef test_x():\n    assert True\n```"
    res = TestGenerator(dep, Broken(), out_dir=repo_copy / "gen", max_attempts=1).generate("legacy_shop.pricing:tax")
    assert not res.ok and res.path is None
    assert not list((repo_copy / "gen").glob("test_*.py"))


def test_prune_handles_parametrize_ids():
    code = "def test_a():\n    pass\n\ndef test_b(x):\n    pass\n"
    new, removed = _prune_tests(code, {"test_b[1-2]"})
    assert removed == ["test_b"] and "test_a" in new and "test_b" not in new


def test_extract_code_block():
    assert extract_code_block("hi\n```python\nx = 1\n```\nbye") == "x = 1\n"


# ---------------------------------------------------------------- providers
def test_gemini_provider_with_fake_client():
    from legacylens.llm import GeminiLLM

    class Resp:
        text = "explained"

    class Models:
        def generate_content(self, model, contents, config):
            Models.seen = (model, contents, config)
            return Resp()

    class Client:
        models = Models()

    llm = GeminiLLM(model="gemini-test", client=Client())
    assert llm.complete("sys", "hello") == "explained"
    assert Models.seen[0] == "gemini-test" and Models.seen[1] == "hello"


def test_gemini_quota_error_is_friendly():
    from legacylens.llm import GeminiLLM, LLMError

    class Boom(Exception):
        code = 429
        message = "RESOURCE_EXHAUSTED: quota exceeded"

    class Client:
        class models:
            @staticmethod
            def generate_content(**k):
                raise Boom()

    with pytest.raises(LLMError, match="free-tier limit"):
        GeminiLLM(client=Client()).complete("s", "p")


def test_ollama_provider(monkeypatch):
    import requests
    from legacylens.llm import LLMError, OllamaLLM

    class R:
        status_code = 200
        def json(self):
            return {"message": {"content": "local answer"}}

    monkeypatch.setattr(requests, "post", lambda url, json, timeout: R())
    assert OllamaLLM(model="m").complete("s", "p") == "local answer"

    def down(*a, **k):
        raise requests.exceptions.ConnectionError()
    monkeypatch.setattr(requests, "post", down)
    with pytest.raises(LLMError, match="isn't running"):
        OllamaLLM(model="m").complete("s", "p")


def test_default_provider(monkeypatch):
    from legacylens.llm import default_provider
    for k in ("LLM_PROVIDER", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert default_provider() == "mock"
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert default_provider() == "gemini"
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert default_provider() == "ollama"
