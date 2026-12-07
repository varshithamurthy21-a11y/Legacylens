"""LegacyLens — understand legacy code and lock its behaviour down with tests before refactoring."""
from .graph import DependencyMap
from .parser import parse_repo

__all__ = ["parse_repo", "DependencyMap"]
__version__ = "0.1.0"
