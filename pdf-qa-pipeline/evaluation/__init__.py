"""Evaluation and dataset generation package for pharmaceutical and industrial Q&A."""

from __future__ import annotations

from evaluation.text_normalizer import (
    clean_passage_lines,
    is_verbatim_match,
    normalize_for_verbatim,
)

__all__ = [
    "normalize_for_verbatim",
    "is_verbatim_match",
    "clean_passage_lines",
]
