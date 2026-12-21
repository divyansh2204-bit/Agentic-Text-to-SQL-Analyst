"""Live-demo helpers: SQLite shim for ChromaDB, shared answer cache, recorded benchmark runs."""
from __future__ import annotations

import json
import re
import sys
import threading
from collections import OrderedDict
from pathlib import Path

MAX_QUESTION_CHARS = 300
LIVE_QUESTIONS_PER_SESSION = 5
CACHEABLE_STATUSES = ("answered", "no_data", "clarification_needed", "unsupported")

# Recorded local runs shown in the app (files are committed; nothing is re-run).
RECORDED_RUNS = [
    ("Run 1 (baseline)", "20261124_030900_ollama_qwen2.5-coder_7b.json"),
    ("Run 2 (after prompt and error-hint updates)", "20261124_031606_ollama_qwen2.5-coder_7b.json"),
]


def ensure_modern_sqlite(min_version: tuple[int, int, int] = (3, 35, 0)) -> str:
    """ChromaDB needs SQLite >= 3.35. On Linux with an older system SQLite, use pysqlite3-binary.

    Must run before chromadb is imported. Returns which SQLite is in use.
    """
    import sqlite3
    if sqlite3.sqlite_version_info >= min_version:
        return f"system {sqlite3.sqlite_version}"
    if not sys.platform.startswith("linux"):
        return f"system {sqlite3.sqlite_version} (too old for ChromaDB)"
    try:
        import pysqlite3
    except ImportError:
        return f"system {sqlite3.sqlite_version} (too old; pysqlite3-binary not installed)"
    sys.modules["sqlite3"] = pysqlite3
    sys.modules["sqlite3.dbapi2"] = pysqlite3.dbapi2
    return f"pysqlite3 {pysqlite3.sqlite_version}"


def normalize_question(question: str) -> str:
    q = " ".join((question or "").lower().split())
    return re.sub(r"[\s?.!]+$", "", q)


class AnswerCache:
    """Small LRU cache of finished answers, shared by all visitors."""

    def __init__(self, max_items: int = 200):
        self.max_items = max_items
        self._items: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, question: str) -> dict | None:
        key = normalize_question(question)
        with self._lock:
            item = self._items.get(key)
            if item is not None:
                self._items.move_to_end(key)
            return item

    def put(self, question: str, item: dict) -> bool:
        if item.get("status") not in CACHEABLE_STATUSES:
            return False
        key = normalize_question(question)
        with self._lock:
            self._items[key] = item
            self._items.move_to_end(key)
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
        return True

    def __len__(self) -> int:
        return len(self._items)


def load_recorded_runs(results_dir: Path) -> list[dict]:
    """The two recorded local Ollama runs, then any recorded Groq runs (newest first)."""
    runs = []
    for label, name in RECORDED_RUNS:
        path = results_dir / name
        if path.exists():
            runs.append({"label": label, "file": name, "kind": "local", **json.loads(path.read_text())})
    groq = sorted(results_dir.glob("*_groq_*.json"), reverse=True)
    for path in groq:
        data = json.loads(path.read_text())
        meta = data.get("meta", {})
        label = (f"Groq {meta.get('llm', '').removeprefix('groq:')}, {meta.get('max_attempts')} attempts "
                 f"({meta.get('started_at', '')[:10]})")
        runs.append({"label": label, "file": path.name, "kind": "groq", **data})
    return runs
