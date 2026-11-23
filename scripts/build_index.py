"""Build / refresh the ChromaDB index of schema docs and reference SQL examples.

    python scripts/build_index.py [--force]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.config import get_settings  # noqa: E402
from text2sql.db.engine import readonly_engine  # noqa: E402
from text2sql.reference_queries import load_reference_queries  # noqa: E402
from text2sql.retrieval.knowledge import SCHEMA_DOCS, coverage_doc  # noqa: E402
from text2sql.retrieval.store import KnowledgeStore  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    s = get_settings()
    docs = SCHEMA_DOCS + [coverage_doc(readonly_engine(s))]
    store = KnowledgeStore(s.chroma_dir, s.embedding_backend)
    info = store.build(docs, load_reference_queries(), force=args.force)
    print(f"ChromaDB at {s.chroma_dir} ({s.embedding_backend} embeddings): {info}")
    for q in ["monthly onion price trend in Nashik", "which market has the widest price spread"]:
        print(f"\nQ: {q}")
        print("  schema  :", [r.id for r in store.search_schema(q, s.top_k_schema)])
        print("  examples:", [r.id for r in store.search_examples(q, s.top_k_examples)])


if __name__ == "__main__":
    main()
