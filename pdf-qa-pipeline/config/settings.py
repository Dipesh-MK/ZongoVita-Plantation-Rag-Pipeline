"""Centralized configuration for retrieval, graph context, and conversation pipeline."""

from __future__ import annotations

import os
from pathlib import Path

# Paths
PIPELINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PIPELINE_ROOT.parent

# Retrieval thresholds
DEFAULT_MIN_SCORE = float(os.environ.get("MIN_RETRIEVAL_SCORE", "0.805"))
DEFAULT_K_TOTAL = int(os.environ.get("RETRIEVAL_K_TOTAL", "6"))
DEFAULT_RRF_K = int(os.environ.get("RRF_K", "60"))

# Knowledge Graph settings
GRAPH_ENABLED = os.environ.get("GRAPH_ENABLED", "true").lower() in ("1", "true", "yes")
GRAPH_FUZZY_MIN = float(os.environ.get("GRAPH_FUZZY_MIN", "0.85"))
GRAPH_MIN_EDGE_CONF = float(os.environ.get("GRAPH_MIN_EDGE_CONF", "0.70"))
GRAPH_MIN_COSINE = float(os.environ.get("GRAPH_MIN_COSINE", "0.78"))
GRAPH_MAX_EXPANSION_TERMS = int(os.environ.get("GRAPH_MAX_EXPANSION_TERMS", "12"))
GRAPH_MAX_CHUNKS = int(os.environ.get("GRAPH_MAX_CHUNKS", "3"))

# Conversation & Stateful Engine settings
DEFAULT_NUM_CTX = int(os.environ.get("CONVERSATION_NUM_CTX", "8192"))
DEFAULT_MAX_ANSWER_WORDS = int(os.environ.get("MAX_ANSWER_WORDS", "180"))
STATE_DB_PATH = Path(os.environ.get("STATE_DB_PATH", str(PIPELINE_ROOT / "data" / "state.db")))
DEFAULT_PENDING_POLICY = os.environ.get("PENDING_POLICY", "replace").lower()
EVIDENCE_CARRYOVER = os.environ.get("EVIDENCE_CARRYOVER", "true").lower() in ("1", "true", "yes")

