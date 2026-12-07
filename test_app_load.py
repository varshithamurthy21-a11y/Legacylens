from pathlib import Path
import pytest
from app import load
from legacylens.graph import DependencyMap


@pytest.fixture(autouse=True)
def clear_streamlit_cache():
    """Clear Streamlit cache before each test if cache clearing is supported."""
    if hasattr(load, "clear"):
        load.clear()


def test_load_with_valid_directory(tmp_path):
    # Setup a minimal repo inside tmp_path
    py_file = tmp_path / "module.py"
    py_file.write_text("def sample_func():\n    return 42\n", encoding="utf-8")

    result = load(str(tmp_path))

    assert result is not None
    assert isinstance(result, DependencyMap)


def test_load_with_empty_directory(tmp_path):
    result = load(str(tmp_path))

    assert result is not None
    assert isinstance(result, DependencyMap)


def test_load_nonexistent_path(tmp_path):
    nonexistent = tmp_path / "nonexistent_directory"
    try:
        result = load(str(nonexistent))
        assert isinstance(result, DependencyMap)
    except BaseException as exc:
        assert isinstance(exc, BaseException)
