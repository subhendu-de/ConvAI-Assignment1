"""Privacy checks: find every place a value is stored (Task 4(c)-(d)).

scan_stores() counts a value (for example a forgotten email address) in each store ServiceMate writes: the memory
tables, the raw bytes of the database files (deleted rows can survive in free pages unless they are overwritten),
the conversation-state files and the event logs. Only the counts are reported, never the value, so the scan itself
does not put the value in the log.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path


def _count_bytes(path: Path, needle: bytes) -> int:
    return path.read_bytes().lower().count(needle) if path.exists() else 0


def scan_stores(runtime_dir: Path, value: str, log_paths: list[Path] = ()) -> dict[str, int]:
    needle = value.lower()
    raw = needle.encode("utf-8")
    hits: dict[str, int] = {}
    memory_db = runtime_dir / "memory.db"
    if memory_db.exists():
        conn = sqlite3.connect(f"file:{memory_db}?mode=ro", uri=True)
        try:
            hits["memory.db: facts table"] = conn.execute(
                "SELECT COUNT(*) FROM facts WHERE instr(lower(value), ?) > 0", (needle,)).fetchone()[0]
            hits["memory.db: episodes table"] = conn.execute(
                "SELECT COUNT(*) FROM episodes WHERE instr(lower(text), ?) > 0 OR instr(lower(data_json), ?) > 0",
                (needle, needle)).fetchone()[0]
        finally:
            conn.close()
    for name in ("memory.db", "memory.db-journal", "memory.db-wal", "society.db", "society.db-journal",
                 "society.db-wal"):
        if (runtime_dir / name).exists():
            hits[f"{name}: file bytes"] = _count_bytes(runtime_dir / name, raw)
    state_dir = runtime_dir / "state"
    hits["conversation state files"] = sum(_count_bytes(p, raw) for p in state_dir.glob("*")) if state_dir.exists() \
        else 0
    for path in log_paths:
        hits[f"log: {path.name}"] = _count_bytes(path, raw)
    return hits
