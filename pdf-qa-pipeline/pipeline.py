"""Top-level pipeline entrypoint module exposing index_document(pdf_path, doc_id)."""

from retrieval.indexer import index_document, index_refined_chunks

__all__ = ["index_document", "index_refined_chunks"]
