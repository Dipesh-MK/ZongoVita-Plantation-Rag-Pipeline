"""Dynamic domain taxonomy management and section title domain assignment.

Persisted to data/domains/domains.json and shared with the conversation runtime.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional, Sequence

from evaluation.text_normalizer import normalize_for_verbatim
from observability.logger import log_data_change

logger = logging.getLogger("domains.taxonomy")

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DOMAINS_PATH = PIPELINE_ROOT / "data" / "domains" / "domains.json"
REPO_DOMAINS_PATH = PIPELINE_ROOT.parent / "data" / "domains" / "domains.json"
DEFAULT_DOMAINS_PATH = PIPELINE_DOMAINS_PATH if PIPELINE_DOMAINS_PATH.is_file() else REPO_DOMAINS_PATH


def slugify(text: str) -> str:
    """Converts a phrase into a clean lowercase slug identifier."""
    t = unicodedata.normalize("NFKD", text).lower()
    t = re.sub(r"[^\w\s-]", "", t).strip()
    return re.sub(r"[-\s]+", "_", t)


class DomainTaxonomy:
    """Dynamic hierarchical/category domain taxonomy."""

    def __init__(self, file_path: Optional[Path | str] = None) -> None:
        self.file_path = Path(file_path or DEFAULT_DOMAINS_PATH).resolve()
        self._domains: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        """Loads existing taxonomy from disk or initializes from default canonical domains."""
        target = self.file_path if self.file_path.is_file() else DEFAULT_DOMAINS_PATH
        if target.is_file():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
                for entry in data:
                    did = entry.get("domain_id")
                    if did:
                        self._domains[did] = entry
                return
            except Exception as e:
                logger.warning("Failed to load existing domains.json from %s: %s", target, e)
        self._domains = {}

    def save(self, actor: str = "script", reason: str = "update_taxonomy") -> None:
        """Saves taxonomy to disk and logs a data_change event."""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        items = list(self._domains.values())
        items.sort(key=lambda d: d.get("domain_id", ""))
        payload = json.dumps(items, indent=2, ensure_ascii=False)
        self.file_path.write_text(payload, encoding="utf-8")
        try:
            if self.file_path in (PIPELINE_DOMAINS_PATH, REPO_DOMAINS_PATH, DEFAULT_DOMAINS_PATH):
                if PIPELINE_DOMAINS_PATH.parent.exists() and PIPELINE_DOMAINS_PATH != self.file_path:
                    PIPELINE_DOMAINS_PATH.write_text(payload, encoding="utf-8")
                if REPO_DOMAINS_PATH.parent.exists() and REPO_DOMAINS_PATH != self.file_path:
                    REPO_DOMAINS_PATH.write_text(payload, encoding="utf-8")
        except Exception:
            pass

        try:
            log_data_change(
                store="dedup_registry",
                operation="update",
                count_before=len(items),
                count_after=len(items),
                affected_count=len(items),
                affected_ids_sample=list(self._domains.keys())[:20],
                actor=actor,
                reason=reason,
                component="domains.taxonomy",
                metadata={"taxonomy_path": str(self.file_path)},
            )
        except Exception:
            pass

    def list_domains(self) -> list[dict[str, Any]]:
        """Returns all domains currently in the taxonomy."""
        return list(self._domains.values())

    def get_domain(self, domain_id: str) -> Optional[dict[str, Any]]:
        return self._domains.get(domain_id)

    def extract_prefix(self, title: str) -> str:
        """Extracts prefix before delimiters like ' –', ' -', ' :', ':'."""
        clean = title.strip()
        # Look for first occurrence of strong delimiter
        parts = re.split(r"\s+[–—]\s*|\s*:\s*|\s+-\s+", clean, maxsplit=1)
        prefix = parts[0].strip()
        # Drop common generic leading words
        prefix = re.sub(r"^(part\s+[ivx0-9]+|chapter\s+[0-9]+|section\s+[0-9]+)\s*[:–-]?\s*", "", prefix, flags=re.IGNORECASE).strip()
        return prefix or clean

    def _match_by_rule_or_alias(self, prefix: str) -> Optional[str]:
        """Tries to match prefix against existing domain IDs, labels, or aliases."""
        prefix_slug = slugify(prefix)
        norm_p = normalize_for_verbatim(prefix)

        for did, d in self._domains.items():
            if did == prefix_slug or normalize_for_verbatim(d.get("label", "")) == norm_p:
                return did
            for alias in d.get("aliases", []):
                if normalize_for_verbatim(alias) == norm_p:
                    return did

        # Substring / token inclusion check
        for did, d in self._domains.items():
            if prefix_slug.startswith(did) or did.startswith(prefix_slug):
                if len(prefix_slug) >= 4 and len(did) >= 4:
                    return did

        return None

    def add_or_update_domain(
        self,
        domain_id: str,
        label: str,
        aliases: Optional[Sequence[str]] = None,
        source_title: Optional[str] = None,
        created_by: str = "rule",
        needs_review: bool = False,
    ) -> dict[str, Any]:
        """Adds a domain or registers an alias/source_title to an existing domain."""
        did = slugify(domain_id)
        if did not in self._domains:
            self._domains[did] = {
                "domain_id": did,
                "label": label.strip() or did.replace("_", " ").title(),
                "aliases": list(set(aliases or [])),
                "source_titles": [source_title] if source_title else [],
                "needs_review": needs_review,
                "created_by": created_by,
            }
        else:
            entry = self._domains[did]
            if aliases:
                existing_aliases = set(entry.get("aliases", []))
                existing_aliases.update(aliases)
                entry["aliases"] = sorted(existing_aliases)
            if source_title and source_title not in entry.get("source_titles", []):
                entry.setdefault("source_titles", []).append(source_title)
        return self._domains[did]

    def get_section_to_domain_map(self) -> dict[str, str]:
        """Returns section_title -> domain_id mapping across all known domains."""
        mapping: dict[str, str] = {}
        for did, d in self._domains.items():
            for title in d.get("source_titles", []):
                mapping[title] = did
        return mapping

    def assign_domain(self, section_title: Optional[str]) -> list[str]:
        """Assigns domain_ids for a single section title using rules, aliases, and known domains.
        
        NEVER silently returns 'general'. On failure returns 'unclassified' (needs_review)
        and logs an error event.
        """
        if not section_title or not section_title.strip():
            logger.error("assign_domain failed: empty section_title provided; returning 'unclassified'")
            return ["unclassified"]

        clean_title = section_title.strip()
        norm_title = normalize_for_verbatim(clean_title)

        # 1. Exact or normalized match against known source_titles across all domains
        for did, d in self._domains.items():
            for st in d.get("source_titles", []):
                if normalize_for_verbatim(st) == norm_title or st.lower() == clean_title.lower():
                    return [did]

        # 2. Match by prefix / rule / alias
        prefix = self.extract_prefix(clean_title)
        matched_id = self._match_by_rule_or_alias(prefix)
        if matched_id:
            self.add_or_update_domain(matched_id, label=self._domains[matched_id].get("label", matched_id), source_title=clean_title)
            return [matched_id]

        # 3. Check keywords in clean_title against domain aliases
        for did, d in self._domains.items():
            for alias in d.get("aliases", []):
                norm_a = normalize_for_verbatim(alias)
                if len(norm_a) >= 4 and norm_a in norm_title:
                    self.add_or_update_domain(did, label=d.get("label", did), source_title=clean_title)
                    return [did]

        # 4. Fallback on failure: NEVER return 'general'. Return 'unclassified' and log error.
        logger.error("assign_domain failed for section title '%s'; returning 'unclassified'", section_title)
        try:
            log_data_change(
                store="domains_taxonomy",
                operation="unclassified_domain_assigned",
                count_before=0,
                count_after=1,
                affected_count=1,
                affected_ids_sample=[clean_title],
                actor="taxonomy",
                reason="section_title_unclassified",
                component="domains.taxonomy",
                metadata={"section_title": clean_title},
            )
        except Exception:
            pass

        return ["unclassified"]

    def batch_classify_unmatched_titles(
        self,
        titles: Sequence[str],
        *,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        trace_tag: str = "dataset:v2",
    ) -> dict[str, list[str]]:
        """Classifies all titles across the corpus in ONE batched LLM call to propose consistent domains."""
        from observability import llm_client
        from observability.logger import trace_context

        unmatched: list[str] = []
        assignments: dict[str, list[str]] = {}

        for title in titles:
            if not title:
                assignments[title] = ["general"]
                continue
            prefix = self.extract_prefix(title)
            matched = self._match_by_rule_or_alias(prefix)
            if matched:
                assignments[title] = [matched]
                self.add_or_update_domain(matched, label=self._domains[matched]["label"], source_title=title)
            else:
                unmatched.append(title)

        if not unmatched:
            self.save(actor="script", reason="taxonomy_batch_rule_sync")
            return assignments

        # Deduplicate unmatched titles
        unique_unmatched = sorted(set(unmatched))
        existing_domain_summary = [
            f"- {did}: {d.get('label')} (aliases: {', '.join(d.get('aliases', []))})"
            for did, d in self._domains.items()
        ]

        prompt = (
            "You are a pharmaceutical and industrial manufacturing equipment taxonomy architect.\n"
            "Group the following section titles into coherent, standardized manufacturing domains.\n"
            "Target roughly 15 to 25 domains total (equipment types or manufacturing process stages that a plant technician or engineer would ask about).\n"
            "Rules:\n"
            "1. Avoid one domain per section. Avoid generic mega-domains like 'process', 'equipment', or 'general'.\n"
            "2. Map to existing domains whenever possible, or create a concise snake_case domain_id.\n"
            "3. Return strict JSON format: {\"mappings\": [{\"title\": \"...\", \"domain_id\": \"...\", \"label\": \"...\", \"aliases\": [\"...\"]}]}\n\n"
            f"Existing domains:\n{chr(10).join(existing_domain_summary[:30])}\n\n"
            f"Titles to classify:\n{json.dumps(unique_unmatched, indent=2)}"
        )

        messages = [
            {"role": "system", "content": "You are a pharmaceutical ontology expert. Output JSON only."},
            {"role": "user", "content": prompt},
        ]

        try:
            with trace_context(trace_id=trace_tag, component="domains.taxonomy"):
                res = llm_client.chat(
                    messages=messages,
                    model=model,
                    provider=provider,
                    component="domains.taxonomy",
                    format="json",
                    options={"temperature": 0.0, "num_ctx": 8192},
                )
            content = ""
            if isinstance(res, dict):
                content = res.get("message", {}).get("content", "")
            else:
                content = getattr(getattr(res, "message", None), "content", str(res))

            parsed = json.loads(content)
            mappings = parsed.get("mappings", [])
            for m in mappings:
                t = m.get("title")
                did = slugify(m.get("domain_id") or "")
                lbl = m.get("label") or did.replace("_", " ").title()
                aliases = m.get("aliases") or []
                if t and did:
                    self.add_or_update_domain(
                        domain_id=did,
                        label=lbl,
                        aliases=aliases,
                        source_title=t,
                        created_by="llm",
                        needs_review=True,
                    )
                    assignments[t] = [did]
        except Exception as exc:
            logger.warning("LLM taxonomy grouping failed, falling back to rule prefix slugs: %s", exc)
            for t in unique_unmatched:
                pref = self.extract_prefix(t)
                did = slugify(pref) or "general"
                self.add_or_update_domain(did, label=pref.title(), source_title=t, created_by="rule", needs_review=False)
                assignments[t] = [did]

        # Fill any still unassigned
        for t in titles:
            if t not in assignments:
                assignments[t] = [slugify(self.extract_prefix(t)) or "general"]

        self.save(actor="script", reason="taxonomy_batch_llm_sync")
        return assignments

    def snapshot(self, target_dir: Path | str) -> Path:
        """Saves a read-only snapshot copy of domains.json into the target directory."""
        td = Path(target_dir).resolve()
        td.mkdir(parents=True, exist_ok=True)
        dest = td / "domains.json"
        items = list(self._domains.values())
        dest.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        return dest


_SHARED_TAXONOMY: Optional[DomainTaxonomy] = None


def get_shared_taxonomy(file_path: Optional[Path | str] = None) -> DomainTaxonomy:
    """Returns the shared taxonomy singleton."""
    global _SHARED_TAXONOMY
    if _SHARED_TAXONOMY is None:
        _SHARED_TAXONOMY = DomainTaxonomy(file_path)
    return _SHARED_TAXONOMY


get_domain_taxonomy = get_shared_taxonomy

