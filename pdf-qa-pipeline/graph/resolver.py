"""Incremental entity resolution and canonicalization for the Knowledge Graph.

Normalizes entity names (case, punctuation, hyphens, articles, English plurals),
merges incrementally into existing nodes in GraphStore by canonical name or alias
without ever requiring a full graph rebuild, and persists surface aliases.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from graph.store import ALLOWED_NODE_TYPES, GraphStore, make_node_id

_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)

# Words ending in 's' that should NOT be stripped of trailing 's'
_SINGULAR_S_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "process",
        "gas",
        "stress",
        "loss",
        "glass",
        "status",
        "analysis",
        "basis",
        "series",
        "species",
        "apparatus",
        "mass",
        "pass",
        "bypass",
        "excess",
        "access",
        "progress",
        "stainless",
        "class",
        "brass",
        "debris",
        "electrolysis",
        "diagnosis",
    }
)

_IRREGULAR_PLURALS: dict[str, str] = {
    "impellers": "impeller",
    "pumps": "pump",
    "utilities": "utility",
    "cavities": "cavity",
    "processes": "process",
    "gases": "gas",
    "losses": "loss",
    "stresses": "stress",
    "passes": "pass",
    "bypasses": "bypass",
    "valves": "valve",
    "seals": "seal",
    "bearings": "bearing",
    "motors": "motor",
    "boilers": "boiler",
    "coolers": "cooler",
    "chillers": "chiller",
    "compressors": "compressor",
    "transformers": "transformer",
    "couplings": "coupling",
    "casings": "casing",
    "shafts": "shaft",
    "coils": "coil",
    "jackets": "jacket",
    "exchangers": "exchanger",
    "switches": "switch",
    "gauges": "gauge",
    "sensors": "sensor",
    "filters": "filter",
    "strainers": "strainer",
}


def _singularize_word(word: str) -> str:
    """Singularizes an individual lowercase English token safely."""
    if len(word) <= 3 or word in _SINGULAR_S_EXCEPTIONS:
        return word
    if word in _IRREGULAR_PLURALS:
        return _IRREGULAR_PLURALS[word]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]
    if word.endswith("ves") and len(word) > 4:
        # e.g., halves -> half, but valves is in _IRREGULAR_PLURALS
        return word[:-3] + "f"
    if (
        word.endswith("s")
        and not word.endswith(("ss", "us", "is", "os", "ous"))
    ):
        return word[:-1]
    return word


def normalize_entity_name(raw_name: str) -> str:
    """Normalizes an entity mention to its canonical form.

    Steps:
    1. Lowercase & strip whitespace
    2. Replace hyphens/underscores/slashes with spaces
    3. Strip remaining punctuation
    4. Strip leading articles ('the ', 'a ', 'an ')
    5. Singularize tokens (especially head nouns like 'centrifugal pumps' -> 'centrifugal pump')
    """
    if not raw_name:
        return ""
    text = raw_name.strip().lower()
    text = text.replace("-", " ").replace("_", " ").replace("/", " ")
    text = _PUNCT_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    text = _LEADING_ARTICLE_RE.sub("", text).strip()
    if not text:
        return ""

    tokens = [_singularize_word(tok) for tok in text.split(" ") if tok]
    return " ".join(tokens)


class EntityResolver:
    """Incrementally resolves and merges entity mentions into a GraphStore."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store
        # In-memory index of normalized_alias_or_name -> canonical_name for fast incremental lookup
        self._alias_to_canonical: dict[str, str] = {}
        self._warm_cache()

    def _warm_cache(self) -> None:
        """Loads existing canonical names and aliases from GraphStore into lookup cache."""
        for node in self.store.list_nodes(active_only=False):
            canon = node["canonical_name"]
            self._alias_to_canonical[canon] = canon
            self._alias_to_canonical[normalize_entity_name(canon)] = canon
            for alias in node.get("aliases", []):
                self._alias_to_canonical[alias.strip().lower()] = canon
                norm_alias = normalize_entity_name(alias)
                if norm_alias:
                    self._alias_to_canonical[norm_alias] = canon

    def resolve(
        self,
        raw_name: str,
        node_type: str,
    ) -> dict[str, Any]:
        """Resolves a raw entity string and type to a persisted canonical node in GraphStore.

        If a node already exists with the normalized canonical name or with a matching
        alias, merges the raw surface form into that node's aliases. Otherwise creates
        a new canonical node.
        """
        if node_type not in ALLOWED_NODE_TYPES:
            raise ValueError(f"Unsupported node_type: {node_type}")

        surface = raw_name.strip()
        norm_name = normalize_entity_name(surface)
        if not norm_name:
            raise ValueError(f"Entity name '{raw_name}' normalized to empty string.")

        # Check cache for existing canonical match via canonical name or alias
        matched_canonical: Optional[str] = (
            self._alias_to_canonical.get(norm_name)
            or self._alias_to_canonical.get(surface.lower())
        )

        if matched_canonical:
            existing_node = self.store.get_node_by_canonical_name(matched_canonical)
            if existing_node:
                updated = self.store.upsert_node(
                    node_id=existing_node["node_id"],
                    canonical_name=existing_node["canonical_name"],
                    node_type=existing_node["type"],
                    aliases=[*existing_node.get("aliases", []), surface, norm_name],
                )
                self._alias_to_canonical[surface.lower()] = updated["canonical_name"]
                self._alias_to_canonical[norm_name] = updated["canonical_name"]
                return updated

        # Check store directly in case another process wrote to SQLite
        direct_node = self.store.get_node_by_canonical_name(norm_name)
        if direct_node:
            updated = self.store.upsert_node(
                node_id=direct_node["node_id"],
                canonical_name=direct_node["canonical_name"],
                node_type=direct_node["type"],
                aliases=[*direct_node.get("aliases", []), surface, norm_name],
            )
            self._alias_to_canonical[surface.lower()] = updated["canonical_name"]
            self._alias_to_canonical[norm_name] = updated["canonical_name"]
            return updated

        # Create new canonical node
        node_id = make_node_id(norm_name, node_type)
        created = self.store.upsert_node(
            node_id=node_id,
            canonical_name=norm_name,
            node_type=node_type,
            aliases=[surface, norm_name],
        )
        self._alias_to_canonical[surface.lower()] = created["canonical_name"]
        self._alias_to_canonical[norm_name] = created["canonical_name"]
        return created
