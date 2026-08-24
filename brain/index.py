"""Pure-stdlib TF-IDF + cosine similarity retrieval.

No numpy, no vector DB — this is the honest tradeoff of a same-day
prototype. The interface (`Index.search(query, k, filters) -> [(chunk,
score)]`) is exactly what you'd expose from pgvector/Pinecone/Weaviate in
production, so swapping the backend later doesn't touch qa.py, tools.py,
or server.py.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from .store import Chunk

TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is",
    "are", "be", "this", "that", "with", "as", "by", "it", "at", "from",
    "we", "our", "not", "if", "you", "your", "do", "does", "will", "was",
    "were", "has", "have", "had", "but", "into", "than", "then", "so",
}


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]


class Index:
    def __init__(self, chunks: list[Chunk]):
        self.chunks: list[Chunk] = list(chunks)
        self._df: Counter = Counter()
        self._idf: dict[str, float] = {}
        self._vectors: list[dict[str, float]] = []
        self._build()

    def _build(self) -> None:
        tokenized = [tokenize(f"{c.title} {c.heading} {c.text}") for c in self.chunks]
        n = max(len(self.chunks), 1)
        self._df = Counter()
        for toks in tokenized:
            for term in set(toks):
                self._df[term] += 1
        self._idf = {term: math.log(1 + n / df) for term, df in self._df.items()}

        self._vectors = []
        for toks in tokenized:
            tf = Counter(toks)
            vec = {}
            for term, count in tf.items():
                idf = self._idf.get(term, 0.0)
                if idf:
                    vec[term] = (1 + math.log(count)) * idf
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self._vectors.append({t: v / norm for t, v in vec.items()})

    def add(self, chunk: Chunk) -> None:
        """Incrementally add a chunk (e.g. a fresh human correction) and rebuild.

        Rebuilding from scratch is O(corpus) but the corpus here is small;
        a real deployment would do incremental upserts against the vector
        store instead.
        """
        self.chunks.append(chunk)
        self._build()

    def search(
        self,
        query: str,
        k: int = 5,
        team: str | None = None,
        doc_ids: set[str] | None = None,
        allow_sensitivity: tuple[str, ...] = ("public", "internal", "restricted"),
    ) -> list[tuple[Chunk, float]]:
        q_tokens = Counter(tokenize(query))
        q_vec = {}
        for term, count in q_tokens.items():
            idf = self._idf.get(term)
            if idf:
                q_vec[term] = (1 + math.log(count)) * idf
        norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        q_vec = {t: v / norm for t, v in q_vec.items()}

        scored = []
        for chunk, vec in zip(self.chunks, self._vectors):
            if team and chunk.team != team:
                continue
            if doc_ids and chunk.doc_id not in doc_ids:
                continue
            if chunk.sensitivity not in allow_sensitivity:
                continue
            common = set(q_vec) & set(vec)
            if not common:
                continue
            sim = sum(q_vec[t] * vec[t] for t in common)
            score = sim * chunk.trust
            scored.append((chunk, score))

        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:k]
