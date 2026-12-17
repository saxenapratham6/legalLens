"""
Agentic RAG: keyword store for clause precedent retrieval.
The Risk Scanner decides when to call it (when it is unsure about a RED or AMBER flag).

The store lives in a ContextVar, so two people analyzing documents at the same time
each search their own document, even though the agents run in worker threads.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

_store: ContextVar["SimpleStore | None"] = ContextVar("precedent_store", default=None)


def init_vectorstore(chunks: list[str]) -> None:
    """Build the store for the current request from its document chunks."""
    _store.set(SimpleStore(chunks))


def retrieve_precedent(category: str, doc_type: str, k: int = 3) -> list[str]:
    store = _store.get()
    if store is None:
        return [f"No precedent store initialized. Category: {category}, Doc type: {doc_type}"]
    return store.search(f"{category} clause {doc_type}", k)


class SimpleStore:
    """Lightweight keyword retrieval: counts how many query words each chunk contains."""

    def __init__(self, texts: list[str]):
        self.texts = texts

    def search(self, query: str, k: int = 3) -> list[str]:
        keywords = {w for w in re.findall(r"[a-z]+", query.lower().replace("_", " ")) if len(w) > 2}
        scored = []
        for text in self.texts:
            lower = text.lower()
            score = sum(1 for kw in keywords if kw in lower)
            if score > 0:
                scored.append((score, text))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [t for _, t in scored[:k]]
