from __future__ import annotations

from dataclasses import asdict, dataclass, field

SEVERITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
SEVERITY_ICON = {"critical": "🛑", "high": "🔴", "medium": "🟠", "low": "🟡", "info": "🔵"}


@dataclass
class Finding:
    tool: str            # rules | deps | semgrep | claude
    rule_id: str
    severity: str        # critical | high | medium | low | info
    category: str        # secrets | security | hallucinated-dependency | supply-chain | ai-antipattern | logic
    file: str
    line: int | None
    title: str
    detail: str = ""
    suggestion: str = ""

    @property
    def rank(self) -> int:
        return SEVERITY_ORDER.get(self.severity, 0)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DiffFile:
    path: str
    added: list[tuple[int, str]] = field(default_factory=list)   # (new line number, text)
    patch: str = ""
    is_new: bool = False
    is_deleted: bool = False

    @property
    def ext(self) -> str:
        return "." + self.path.rsplit(".", 1)[-1].lower() if "." in self.path.rsplit("/", 1)[-1] else ""

    @property
    def added_lines(self) -> set[int]:
        return {n for n, _ in self.added}
