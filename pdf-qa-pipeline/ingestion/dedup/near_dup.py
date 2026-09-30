import numpy as np
from sentence_transformers import SentenceTransformer

class NearDupDetector:
    """
    Fuzzy similarity, robust to a stray space or a corrected word.
    Works at doc level (full extracted text) or chunk level (per-chunk content).
    """
    def __init__(self, model_name: str = "intfloat/multilingual-e5-large", threshold: float = 0.95):
        self.model = SentenceTransformer(model_name)
        self.threshold = threshold
        self._doc_embeddings: dict[str, np.ndarray] = {}  # doc_id -> embedding

    def _normalize(self, text: str) -> str:
        return " ".join(text.lower().split())

    def embed(self, text: str) -> np.ndarray:
        return self.model.encode(self._normalize(text), normalize_embeddings=True)

    def find_near_duplicate(self, text: str) -> tuple[str, float] | None:
        """Returns (doc_id, similarity) of the closest existing doc if above threshold, else None."""
        if not self._doc_embeddings:
            return None
        query_emb = self.embed(text)
        best_id, best_score = None, -1.0
        for doc_id, emb in self._doc_embeddings.items():
            score = float(np.dot(query_emb, emb))  # cosine, since embeddings are normalized
            if score > best_score:
                best_id, best_score = doc_id, score
        if best_score >= self.threshold:
            return best_id, best_score
        return None

    def register(self, doc_id: str, text: str):
        self._doc_embeddings[doc_id] = self.embed(text)