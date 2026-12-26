"""CLAUDE.md and docs/design/: CLAUDE.md is loaded in every Claude session, so it stays short; the
details are in the files of each part, all of them listed in its table."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_ROOT = 12_000  # characters; if you need more room, move something to docs/design/
MAX_PART = 30_000  # split a longer file

results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(("OK   " if ok else "FAIL ") + name + (f" – {detail}" if detail and not ok else ""))


def main() -> int:
    root = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    check(f"CLAUDE.md: at most {MAX_ROOT} characters", len(root) <= MAX_ROOT, f"{len(root)}, move the details to docs/design/")
    check("CLAUDE.md: no @import (it would be loaded in every session)", not re.search(r"(?m)(^|\s)@[\w./~-]+\.md", root))
    listed = re.findall(r"^\| \[[^\]]+\]\(docs/design/([\w-]+\.md)\)", root, re.M)
    files = sorted(p.name for p in (ROOT / "docs" / "design").glob("*.md"))
    check("CLAUDE.md lists every file of docs/design/ once", sorted(listed) == files, str(sorted(set(listed) ^ set(files))))
    for name in files:
        size = len((ROOT / "docs" / "design" / name).read_text(encoding="utf-8"))
        check(f"docs/design/{name}: at most {MAX_PART} characters", size <= MAX_PART, str(size))
    print(f"\n{sum(results)}/{len(results)} OK")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
