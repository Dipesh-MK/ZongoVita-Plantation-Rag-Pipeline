"""Synthesis package: grounded answer generation and post-generation claim verification."""

from synthesis.answer import answer, NO_DOCS_REPLY, NO_HITS_REPLY
from synthesis.verify import verify_answer, split_into_sentences

__all__ = [
    "answer",
    "NO_DOCS_REPLY",
    "NO_HITS_REPLY",
    "verify_answer",
    "split_into_sentences",
]
