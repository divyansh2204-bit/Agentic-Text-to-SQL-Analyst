"""ChromaDB-backed retrieval of schema documentation and reference SQL examples.

Two collections:
* ``schema_docs``  - KnowledgeDoc texts (tables, business rules, coverage)
* ``sql_examples`` - hand-written reference queries (sql/reference_queries.sql),
                     embedded by question + title + concepts.

The index is rebuilt automatically when the source documents change
(a content fingerprint is stored in the collection metadata).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

from text2sql.reference_queries import ReferenceQuery
from text2sql.retrieval.knowledge import KnowledgeDoc


class HashEmbeddingFunction(EmbeddingFunction[Documents]):
    """Deterministic, offline bag-of-words embedding (feature hashing).

    Used by the test-suite and as a fallback when the ONNX model cannot be
    downloaded. Quality is lower than a neural embedding but fully reproducible.
    """

    DIM = 4096

    def __init__(self) -> None:
        pass

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002 - chroma API name
        out = []
        for doc in input:
            counts: dict[int, int] = {}
            tokens = re.findall(r"[a-z0-9]+", doc.lower())
            grams = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
            for tok in grams:
                idx = int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.DIM
                counts[idx] = counts.get(idx, 0) + 1
            vec = [0.0] * self.DIM
            for idx, n in counts.items():
                vec[idx] = 1.0 + math.log(n)  # sublinear term frequency
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out

    @staticmethod
    def name() -> str:
        return "text2sql_hash"

    def get_config(self) -> dict:
        return {}

    @staticmethod
    def build_from_config(config: dict) -> "HashEmbeddingFunction":
        return HashEmbeddingFunction()


def make_embedding_function(backend: str) -> EmbeddingFunction:
    if backend == "hash":
        return HashEmbeddingFunction()
    if backend == "default":
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
        return DefaultEmbeddingFunction()
    raise ValueError(f"Unknown EMBEDDING_BACKEND {backend!r} (use 'default' or 'hash')")


@dataclass
class Retrieved:
    id: str
    title: str
    text: str
    distance: float
    metadata: dict


def _fingerprint(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


class KnowledgeStore:
    SCHEMA = "schema_docs"
    EXAMPLES = "sql_examples"

    def __init__(self, path: Path | None, embedding_backend: str = "default"):
        self.client = chromadb.PersistentClient(path=str(path)) if path else chromadb.EphemeralClient()
        self.embedding_backend = embedding_backend
        self.ef = make_embedding_function(embedding_backend)

    def _collection(self, name: str):
        return self.client.get_or_create_collection(
            name=f"{name}_{self.embedding_backend}", embedding_function=self.ef,
            metadata={"hnsw:space": "cosine"})

    # ------------------------------------------------------------------
    def build(self, docs: list[KnowledgeDoc], examples: list[ReferenceQuery], force: bool = False) -> dict:
        """(Re)index if contents changed. Returns {'schema_docs': n, 'sql_examples': n, 'rebuilt': bool}."""
        fp = _fingerprint([[d.__dict__ for d in docs], [e.__dict__ for e in examples]])
        schema = self._collection(self.SCHEMA)
        current = (schema.metadata or {}).get("fingerprint")
        rebuilt = False
        if force or current != fp:
            for name in (self.SCHEMA, self.EXAMPLES):
                try:
                    self.client.delete_collection(f"{name}_{self.embedding_backend}")
                except Exception:
                    pass
            schema = self.client.create_collection(
                name=f"{self.SCHEMA}_{self.embedding_backend}", embedding_function=self.ef,
                metadata={"hnsw:space": "cosine", "fingerprint": fp})
            schema.add(ids=[d.id for d in docs], documents=[d.text for d in docs],
                       metadatas=[{"kind": d.kind, "title": d.title} for d in docs])
            ex = self._collection(self.EXAMPLES)
            ex.add(
                ids=[e.id for e in examples],
                documents=[f"{e.question} | {e.title} | {', '.join(e.concepts)}" for e in examples],
                metadatas=[{"title": e.title, "question": e.question, "sql": e.sql, "status": e.status,
                            "concepts": ", ".join(e.concepts)} for e in examples])
            rebuilt = True
        return {"schema_docs": schema.count(), "sql_examples": self._collection(self.EXAMPLES).count(),
                "rebuilt": rebuilt}

    def is_built(self) -> bool:
        return self._collection(self.SCHEMA).count() > 0 and self._collection(self.EXAMPLES).count() > 0

    # ------------------------------------------------------------------
    def _query(self, name: str, query: str, k: int) -> list[Retrieved]:
        col = self._collection(name)
        n = col.count()
        if n == 0:
            return []
        res = col.query(query_texts=[query], n_results=min(k, n))
        out = []
        for i, doc_id in enumerate(res["ids"][0]):
            meta = res["metadatas"][0][i] or {}
            out.append(Retrieved(id=doc_id, title=meta.get("title", doc_id), text=res["documents"][0][i],
                                 distance=float(res["distances"][0][i]), metadata=dict(meta)))
        return out

    def search_schema(self, query: str, k: int = 6) -> list[Retrieved]:
        return self._query(self.SCHEMA, query, k)

    def search_examples(self, query: str, k: int = 3) -> list[Retrieved]:
        return self._query(self.EXAMPLES, query, k)
