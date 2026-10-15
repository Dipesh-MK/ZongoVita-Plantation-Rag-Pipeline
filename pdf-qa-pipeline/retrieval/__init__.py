"""Retrieval package: embeddings, embedded Qdrant vector store, retriever, and document indexer."""

from retrieval.embedder import Embedder, get_embedder, DEFAULT_EMBED_MODEL, EMBEDDING_DIM
from retrieval.vector_store import VectorStore, get_qdrant_client, DEFAULT_COLLECTION
from retrieval.retriever import retrieve, get_default_min_score, DEFAULT_MIN_SCORE
from retrieval.indexer import index_document, index_refined_chunks

__all__ = [
    "Embedder",
    "get_embedder",
    "DEFAULT_EMBED_MODEL",
    "EMBEDDING_DIM",
    "VectorStore",
    "get_qdrant_client",
    "DEFAULT_COLLECTION",
    "retrieve",
    "get_default_min_score",
    "DEFAULT_MIN_SCORE",
    "index_document",
    "index_refined_chunks",
]
