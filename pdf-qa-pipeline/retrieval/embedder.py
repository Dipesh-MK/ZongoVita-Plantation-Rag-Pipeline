"""E5-large embedding wrapper for passages and queries.

Uses cached `intfloat/multilingual-e5-large` from sentence-transformers:
- Passages/documents are encoded with the `"passage: "` prefix.
- Queries are encoded with the `"query: "` prefix.
- L2-normalized embeddings, batched, with optional progress callback and GPU auto-detection.
"""

from __future__ import annotations

from typing import Callable, Optional, Sequence
import os
import numpy as np
import torch
from sentence_transformers import SentenceTransformer

DEFAULT_EMBED_MODEL = "intfloat/multilingual-e5-large"
EMBEDDING_DIM = 1024

_embedder_instance: Optional["Embedder"] = None


def _detect_device() -> str:
    forced = os.environ.get("EMBEDDER_DEVICE")
    if forced:
        return forced
    try:
        if torch.cuda.is_available():
            free_mem, _ = torch.cuda.mem_get_info()
            # Need at least ~1.5 GB free VRAM to load multilingual-e5-large comfortably
            if free_mem >= 1.5 * 1024 * 1024 * 1024:
                return "cuda"
            return "cpu"
        mps_backend = getattr(torch.backends, "mps", None)
        if mps_backend is not None and mps_backend.is_available():
            return "mps"
    except Exception:
        pass
    return "cpu"


class Embedder:
    """Wrapper around sentence-transformers intfloat/multilingual-e5-large."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBED_MODEL,
        device: Optional[str] = None,
        batch_size: int = 16,
    ) -> None:
        self.model_name = model_name
        self.device = device or _detect_device()
        self.batch_size = batch_size
        try:
            try:
                self.model = SentenceTransformer(
                    model_name, device=self.device, local_files_only=True
                )
            except Exception:
                self.model = SentenceTransformer(model_name, device=self.device)
        except Exception as e:
            if self.device != "cpu":
                # Graceful fallback to CPU if CUDA OOM occurred
                self.device = "cpu"
                self.model = SentenceTransformer(model_name, device="cpu")
            else:
                raise e

    def encode_passages(
        self,
        texts: Sequence[str],
        batch_size: Optional[int] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> list[list[float]]:
        """Encodes document chunks with the mandatory 'passage: ' prefix in batches."""
        if not texts:
            return []

        bs = batch_size or self.batch_size
        total = len(texts)
        prefixed = [
            t if t.startswith("passage: ") else f"passage: {t}" for t in texts
        ]

        all_vecs: list[list[float]] = []
        for start_idx in range(0, total, bs):
            end_idx = min(start_idx + bs, total)
            batch = prefixed[start_idx:end_idx]
            emb: np.ndarray = self.model.encode(
                batch,
                batch_size=bs,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            )
            all_vecs.extend(emb.tolist())
            if progress_callback is not None:
                progress_callback(end_idx, total)

        return all_vecs

    encode_documents = encode_passages
    embed_documents = encode_passages

    def encode_query(self, query: str) -> list[float]:
        """Encodes a search query with the mandatory 'query: ' prefix."""
        q = query.strip()
        prefixed = q if q.startswith("query: ") else f"query: {q}"
        emb: np.ndarray = self.model.encode(
            prefixed,
            normalize_embeddings=True,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return emb.tolist()

    embed_query = encode_query


def get_embedder(model_name: str = DEFAULT_EMBED_MODEL) -> Embedder:
    """Returns a process-wide singleton Embedder so the model is loaded once."""
    global _embedder_instance
    if _embedder_instance is None or _embedder_instance.model_name != model_name:
        _embedder_instance = Embedder(model_name=model_name)
    return _embedder_instance
