"""Long-term memory: plain markdown files in jarvis-data/memory/.

Readable and hand-editable on purpose. `core.md` is loaded into every
conversation; other files are listed by name and read on demand.
"""
import re
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

MEMORY_DIR = DATA_DIR / "memory"
CORE_FILE = "core.md"
CORE_MAX_CHARS = 8000     # cap on what core.md adds to every prompt (cost guard)
FILE_MAX_CHARS = 20000    # cap on one memory file

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,60}\.md$")


def _path(name: str) -> Path:
    """Map a memory name to a file, refusing anything outside memory/."""
    name = name.strip().lower()
    if not name.endswith(".md"):
        name += ".md"
    if not _NAME.match(name):
        raise ValueError("memory names are lowercase letters, digits, - or _, like 'people' or 'projects'")
    return MEMORY_DIR / name


def list_files() -> list[str]:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(p.name for p in MEMORY_DIR.glob("*.md"))


def read(name: str) -> str:
    p = _path(name)
    if not p.exists():
        raise FileNotFoundError(f"no memory file {p.name}")
    return p.read_text(encoding="utf-8")


def write(name: str, text: str, mode: str = "append") -> str:
    """mode: append (add a line/section) or replace (rewrite the whole file)."""
    if mode not in ("append", "replace"):
        raise ValueError("mode must be append or replace")
    p = _path(name)
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    new = text.strip() + "\n" if mode == "replace" else (old.rstrip() + "\n" if old.strip() else "") + text.strip() + "\n"
    if len(new) > FILE_MAX_CHARS:
        raise ValueError(f"{p.name} would be over {FILE_MAX_CHARS} chars; tidy it with mode=replace")
    if mode == "replace" and old.strip():          # keep the old version, so replace is undoable
        backup = MEMORY_DIR / ".history" / f"{p.stem}.{datetime.now():%Y%m%d-%H%M%S}.md"
        backup.parent.mkdir(exist_ok=True)
        backup.write_text(old, encoding="utf-8")
    p.write_text(new, encoding="utf-8")
    return f"saved to {p.name} ({len(new)} chars)"


def core_context() -> str:
    """The memory block that goes into the system prompt."""
    files = list_files()
    core = ""
    if CORE_FILE in files:
        core = read(CORE_FILE)
        if len(core) > CORE_MAX_CHARS:
            core = core[:CORE_MAX_CHARS] + "\n[core.md cut off here - it is too long, tidy it]"
    others = [f for f in files if f != CORE_FILE]
    parts = ["## What you remember (core.md)", core.strip() or "(empty)"]
    parts.append("## Other memory files (read them with memory_read when relevant)")
    parts.append(", ".join(others) if others else "(none)")
    return "\n".join(parts)
