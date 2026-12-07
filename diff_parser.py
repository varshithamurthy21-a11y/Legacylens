"""Parse a unified diff (git diff / GitHub .diff) into files with their added lines."""
from __future__ import annotations

import re

from .models import DiffFile

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_diff(text: str) -> list[DiffFile]:
    files: list[DiffFile] = []
    cur: DiffFile | None = None
    new_line = 0
    patch_lines: list[str] = []

    def flush():
        if cur is not None and not cur.is_deleted:
            cur.patch = "\n".join(patch_lines)
            files.append(cur)

    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            flush()
            m = re.match(r"diff --git a/(.+?) b/(.+)$", raw)
            cur = DiffFile(path=m.group(2) if m else raw.split()[-1])
            patch_lines = []
            continue
        if cur is None:
            continue
        if raw.startswith("new file mode"):
            cur.is_new = True
        elif raw.startswith("deleted file mode") or raw.startswith("+++ /dev/null"):
            cur.is_deleted = True
        elif raw.startswith("+++ "):
            cur.path = raw[4:].removeprefix("b/").strip()
        elif raw.startswith("--- ") or raw.startswith("index ") or raw.startswith("similarity") or raw.startswith("rename "):
            pass
        elif (m := HUNK_RE.match(raw)):
            new_line = int(m.group(1))
            patch_lines.append(raw)
        elif raw.startswith("+"):
            cur.added.append((new_line, raw[1:]))
            patch_lines.append(f"{new_line:>5} +{raw[1:]}")
            new_line += 1
        elif raw.startswith("-"):
            patch_lines.append(f"{'':>5} -{raw[1:]}")
        elif raw.startswith("\\"):
            pass  # "\ No newline at end of file"
        else:
            patch_lines.append(f"{new_line:>5}  {raw[1:] if raw.startswith(' ') else raw}")
            new_line += 1
    flush()
    return files
