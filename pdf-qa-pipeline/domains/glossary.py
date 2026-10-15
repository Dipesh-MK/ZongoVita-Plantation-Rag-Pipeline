"""Shared domain glossary and key terms registry for evaluation and conversation engine.

Persisted to data/domains/glossary.json. Every term is verified verbatim against source passages.
Exposes key_terms(domain_id, top_n) and aliases_to_canonical(mention).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Optional, Sequence

from evaluation.text_normalizer import is_verbatim_match, normalize_for_verbatim
from observability.logger import log_data_change

logger = logging.getLogger("domains.glossary")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GLOSSARY_PATH = REPO_ROOT / "data" / "domains" / "glossary.json"


class DomainGlossary:
    """Incremental glossary of technical terms verified verbatim across corpus passages."""

    def __init__(self, file_path: Optional[Path | str] = None) -> None:
        self.file_path = Path(file_path or DEFAULT_GLOSSARY_PATH).resolve()
        self._terms: dict[str, dict[str, Any]] = {}  # normalized term -> dict
        self._canonical_lookup: dict[str, str] = {}  # normalized alias/term -> canonical term
        self.load()

    def load(self) -> None:
        """Loads existing glossary from disk or initializes empty."""
        if self.file_path.is_file():
            try:
                data = json.loads(self.file_path.read_text(encoding="utf-8"))
                for entry in data:
                    t = entry.get("term")
                    if t:
                        norm = normalize_for_verbatim(t)
                        self._terms[norm] = entry
                        self._canonical_lookup[norm] = t
                        for a in entry.get("aliases", []):
                            self._canonical_lookup[normalize_for_verbatim(a)] = t
                return
            except Exception as e:
                logger.warning("Failed to load glossary from %s: %s", self.file_path, e)
        self._terms = {}
        self._canonical_lookup = {}

    def save(self, actor: str = "script", reason: str = "update_glossary") -> None:
        """Saves glossary to disk and logs a data_change event."""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        items = list(self._terms.values())
        items.sort(key=lambda x: (-x.get("count", 0), x.get("term", "")))
        self.file_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")

        try:
            log_data_change(
                store="dedup_registry",
                operation="update",
                count_before=len(items),
                count_after=len(items),
                affected_count=len(items),
                affected_ids_sample=[x.get("term", "") for x in items[:20]],
                actor=actor,
                reason=reason,
                component="domains.glossary",
                metadata={"glossary_path": str(self.file_path)},
            )
        except Exception:
            pass

    def list_terms(self) -> list[dict[str, Any]]:
        """Returns all terms currently in the glossary."""
        return list(self._terms.values())

    def add_term_if_verified(
        self,
        term: str,
        passage_id: str,
        passage_text: str,
        domain_ids: Sequence[str],
        aliases: Optional[Sequence[str]] = None,
    ) -> bool:
        """Adds or updates a term only if it appears verbatim in passage_text in normalized form."""
        clean_term = term.strip()
        if len(clean_term) < 2 or not re.search(r"[a-zA-Z]", clean_term):
            return False

        # Verbatim check in normalized form
        if not is_verbatim_match(clean_term, passage_text):
            return False

        norm = normalize_for_verbatim(clean_term)
        if norm not in self._terms:
            entry = {
                "term": clean_term,
                "domain_ids": list(set(domain_ids)),
                "passage_ids": [passage_id],
                "count": 1,
                "aliases": list(set(aliases or [])),
            }
            self._terms[norm] = entry
            self._canonical_lookup[norm] = clean_term
            for a in aliases or []:
                self._canonical_lookup[normalize_for_verbatim(a)] = clean_term
        else:
            entry = self._terms[norm]
            if passage_id not in entry["passage_ids"]:
                entry["passage_ids"].append(passage_id)
                entry["count"] = entry.get("count", 0) + 1
            for d in domain_ids:
                if d not in entry["domain_ids"]:
                    entry["domain_ids"].append(d)
            if aliases:
                existing = set(entry.get("aliases", []))
                existing.update(aliases)
                entry["aliases"] = sorted(existing)
                for a in aliases:
                    self._canonical_lookup[normalize_for_verbatim(a)] = entry["term"]
        return True

    def find_terms_in_text(self, text: str) -> list[str]:
        """Finds all verified glossary terms that appear in text."""
        norm_text = normalize_for_verbatim(text)
        found: list[str] = []
        for norm_t, entry in self._terms.items():
            if norm_t in norm_text:
                found.append(entry["term"])
        return found

    def aliases_to_canonical(self, mention: str) -> str:
        """Resolves a mention or alias to its canonical term name."""
        norm = normalize_for_verbatim(mention)
        return self._canonical_lookup.get(norm, mention.strip())

    def key_terms(
        self,
        domain_id: str,
        top_n: int = 15,
        graph_store: Optional[Any] = None,
    ) -> list[str]:
        """Returns domain key terms = glossary terms UNION graph nodes of relevant types."""
        terms_with_counts: list[tuple[str, int]] = []

        # 1. Terms from glossary matching domain_id
        for entry in self._terms.values():
            if domain_id in entry.get("domain_ids", []) or not domain_id:
                terms_with_counts.append((entry["term"], entry.get("count", 1)))

        seen = {normalize_for_verbatim(t): t for t, _ in terms_with_counts}

        # 2. Graph nodes of relevant types if graph_store is available
        if graph_store is not None:
            try:
                allowed_types = {
                    "equipment",
                    "component",
                    "parameter",
                    "failure_mode",
                    "process",
                    "utility",
                }
                nodes = graph_store.list_nodes(active_only=True)
                for nd in nodes:
                    if nd.get("type") in allowed_types:
                        canon = nd.get("canonical_name", "")
                        norm_c = normalize_for_verbatim(canon)
                        if norm_c and norm_c not in seen:
                            seen[norm_c] = canon
                            terms_with_counts.append((canon, 2))
            except Exception as e:
                logger.debug("Could not query graph store for key_terms: %s", e)

        # Sort by count desc, then length desc
        terms_with_counts.sort(key=lambda x: (-x[1], -len(x[0]), x[0]))
        return [t for t, _ in terms_with_counts[:top_n]]

    def snapshot(self, target_dir: Path | str) -> Path:
        """Saves a read-only snapshot copy of glossary.json into the target directory."""
        td = Path(target_dir).resolve()
        td.mkdir(parents=True, exist_ok=True)
        dest = td / "glossary.json"
        items = list(self._terms.values())
        dest.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        return dest


_SHARED_GLOSSARY: Optional[DomainGlossary] = None


def get_shared_glossary(file_path: Optional[Path | str] = None) -> DomainGlossary:
    """Returns the shared glossary singleton."""
    global _SHARED_GLOSSARY
    if _SHARED_GLOSSARY is None:
        _SHARED_GLOSSARY = DomainGlossary(file_path)
    return _SHARED_GLOSSARY
