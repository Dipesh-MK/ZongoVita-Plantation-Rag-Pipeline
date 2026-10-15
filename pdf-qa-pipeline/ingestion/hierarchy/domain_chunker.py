"""Domain- and machinery-aware chunking with technical term memory tagging.

Transforms refined chunks and paragraphs into boundary-aware, tagged chunks
with domain_ids, machinery, equipment_class, chunk_role, topic_tags,
embed_text, and ambiguity groups.

Additive module: does not edit tested chunker or retrieval_chunker.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any, Optional, Sequence

from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from domains.term_index import TermIndex, get_shared_term_index
from storage.models import Chunk

logger = logging.getLogger("ingestion.domain_chunker")

# Deterministic chunk_role keyword map
ROLE_PATTERNS = [
    ("safety", re.compile(r"\b(safety|hazard|protective|lockout|containment)\b", re.IGNORECASE)),
    ("maintenance", re.compile(r"\b(maintenance|troubleshooting|reliability|cleaning|repair|lubrication|inspection)\b", re.IGNORECASE)),
    ("quality", re.compile(r"\b(quality|gmp|documentation|good manufacturing|qualification|audit|batch record)\b", re.IGNORECASE)),
    ("testing", re.compile(r"\b(testing|laboratory|dissolution|disintegration|assay|stability|sampling)\b", re.IGNORECASE)),
    ("construction", re.compile(r"\b(construction|components|types|parts|major components|casing|structure)\b", re.IGNORECASE)),
    ("operation", re.compile(r"\b(operation|control|starting|hydraulics|speed control|efficiency|pressure control)\b", re.IGNORECASE)),
    ("applications", re.compile(r"\b(applications|use|pharmaceutical use|plant applications|utility service)\b", re.IGNORECASE)),
    ("principle", re.compile(r"\b(principle|introduction|basic|purpose|working principle|fundamentals)\b", re.IGNORECASE)),
]

# Canonical machinery / equipment normalization map
MACHINERY_MAP = {
    "chiller": "Chiller",
    "water cooler": "Water Cooler",
    "air cooler": "Air Cooler",
    "pump": "Pump",
    "centrifugal pump": "Centrifugal Pump",
    "positive displacement pump": "Positive Displacement Pump",
    "motor": "Electric Motor",
    "electric motor": "Electric Motor",
    "induction motor": "Induction Motor",
    "transformer": "Transformer",
    "boiler": "Boiler",
    "steam boiler": "Steam Boiler",
    "ahu": "Air Handling Unit (AHU)",
    "air handling unit": "Air Handling Unit (AHU)",
    "compressor": "Air Compressor",
    "air compressor": "Air Compressor",
    "tablet press": "Tablet Press",
    "tablet compression": "Tablet Press",
    "rotary press": "Tablet Press",
    "coating machine": "Tablet Coater",
    "coater": "Tablet Coater",
    "perforated pan": "Tablet Coater",
    "capsule filler": "Capsule Filling Machine",
    "capsule filling": "Capsule Filling Machine",
    "encapsulation machine": "Capsule Filling Machine",
    "fluid bed dryer": "Fluid Bed Dryer (FBD)",
    "fbd": "Fluid Bed Dryer (FBD)",
    "rapid mixer granulator": "Rapid Mixer Granulator (RMG)",
    "rmg": "Rapid Mixer Granulator (RMG)",
    "granulator": "Granulator",
    "blender": "Powder Blender",
    "sifter": "Vibro Sifter",
    "mill": "Milling Machine",
    "weighing booth": "Dispensing Weighing Booth",
}

# Equipment class mapping
EQUIPMENT_CLASS_MAP = {
    "Chiller": "utility",
    "Water Cooler": "utility",
    "Air Cooler": "utility",
    "Pump": "utility",
    "Centrifugal Pump": "utility",
    "Positive Displacement Pump": "utility",
    "Electric Motor": "utility",
    "Induction Motor": "utility",
    "Transformer": "utility",
    "Boiler": "utility",
    "Steam Boiler": "utility",
    "Air Handling Unit (AHU)": "utility",
    "Air Compressor": "utility",
    "Tablet Press": "process_equipment",
    "Tablet Coater": "process_equipment",
    "Capsule Filling Machine": "process_equipment",
    "Fluid Bed Dryer (FBD)": "process_equipment",
    "Rapid Mixer Granulator (RMG)": "process_equipment",
    "Granulator": "process_equipment",
    "Powder Blender": "process_equipment",
    "Vibro Sifter": "process_equipment",
    "Milling Machine": "process_equipment",
    "Dispensing Weighing Booth": "process_equipment",
}

# Domain resolution map for machinery
MACHINERY_TO_DOMAIN = {
    "Tablet Press": "tablet_compression",
    "Tablet Coater": "tablet_coating",
    "Capsule Filling Machine": "capsule_filling",
    "Fluid Bed Dryer (FBD)": "granulation_and_drying",
    "Rapid Mixer Granulator (RMG)": "granulation_and_drying",
    "Granulator": "granulation_and_drying",
    "Powder Blender": "granulation_and_drying",
    "Vibro Sifter": "granulation_and_drying",
    "Milling Machine": "granulation_and_drying",
    "Dispensing Weighing Booth": "dispensing_and_raw_materials",
    "Pump": "pumps_and_hydraulics",
    "Centrifugal Pump": "pumps_and_hydraulics",
    "Positive Displacement Pump": "pumps_and_hydraulics",
    "Electric Motor": "electric_motors",
    "Induction Motor": "electric_motors",
    "Transformer": "transformers_and_power",
    "Boiler": "boiler_and_steam",
    "Steam Boiler": "boiler_and_steam",
    "Air Handling Unit (AHU)": "cleanroom_hvac_ahu",
    "Air Compressor": "compressed_air_systems",
    "Chiller": "chiller_utilities",
    "Water Cooler": "chiller_utilities",
    "Air Cooler": "chiller_utilities",
}


def detect_chunk_role(section_title: Optional[str], text_content: Optional[str] = None) -> str:
    """Detects chunk_role from deterministic keyword map on section title and heading."""
    title_str = (section_title or "").strip()
    for role, pat in ROLE_PATTERNS:
        if pat.search(title_str):
            return role

    # Fallback to first line of text
    if text_content:
        first_line = text_content.strip().split("\n")[0]
        for role, pat in ROLE_PATTERNS:
            if pat.search(first_line):
                return role

    return "other"


def detect_machinery_in_text(
    text: str,
    section_title: Optional[str] = None,
    term_index: Optional[TermIndex] = None,
) -> list[str]:
    """Detects canonical machinery entities with heading match > frequency > first mention priority."""
    found: dict[str, int] = {}
    heading_text = (section_title or "").lower()
    text_lower = text.lower()

    # 1. Match against known machinery patterns
    for kw, canonical in MACHINERY_MAP.items():
        weight = 0
        if kw in heading_text:
            weight += 100
        count = text_lower.count(kw)
        if count > 0:
            weight += count * 5
            # Specificity bonus: multi-word canonical entities represent primary machines
            weight += len(canonical.split()) * 15
            first_idx = text_lower.find(kw)
            weight += max(0, 20 - (first_idx // 50))
            found[canonical] = found.get(canonical, 0) + weight

    # 2. TermIndex candidates
    if term_index:
        for cand in term_index.machinery_candidates(text):
            norm_c = cand.lower()
            canonical = None
            for kw, canon in MACHINERY_MAP.items():
                if kw in norm_c:
                    canonical = canon
                    break
            if not canonical:
                canonical = cand.title()
            found[canonical] = found.get(canonical, 0) + len(canonical.split()) * 5


    if not found:
        return []

    # Sort by weight descending
    sorted_m = sorted(found.items(), key=lambda x: -x[1])
    return [m[0] for m in sorted_m]


def detect_equipment_class(domain_id: str, machinery: list[str]) -> str:
    """Maps domain and machinery to equipment_class."""
    for m in machinery:
        if m in EQUIPMENT_CLASS_MAP:
            return EQUIPMENT_CLASS_MAP[m]

    if domain_id in ("chiller_utilities", "pumps_and_hydraulics", "electric_motors",
                     "transformers_and_power", "boiler_and_steam", "cleanroom_hvac_ahu",
                     "compressed_air_systems"):
        return "utility"
    elif domain_id in ("tablet_compression", "tablet_coating", "capsule_filling"):
        return "process_equipment"
    elif domain_id in ("granulation_and_drying", "dispensing_and_raw_materials", "process_formulation"):
        return "process_step"
    elif domain_id in ("quality_testing", "gmp_and_facility"):
        return "quality_system"
    return "general"


def extract_topic_tags(text: str, term_index: Optional[TermIndex] = None, max_tags: int = 10) -> list[str]:
    """Extracts top terms VERIFIED present in chunk text, sorted by weight."""
    if not term_index:
        return []

    matches = term_index.match_terms(text)
    if not matches:
        return []

    # Count occurrences and prioritize longer technical phrases
    tag_scores: dict[str, float] = {}
    for m in matches:
        canon = m["canonical"]
        # Weight by length and type
        type_mult = 2.0 if m["type"] in ("equipment", "component", "process") else 1.0
        score = len(canon.split()) * 1.5 * type_mult
        tag_scores[canon] = tag_scores.get(canon, 0.0) + score

    sorted_tags = sorted(tag_scores.items(), key=lambda x: -x[1])
    return [t[0] for t in sorted_tags[:max_tags]]


def split_paragraphs(text: str) -> list[str]:
    """Splits chunk text into individual paragraphs."""
    raw = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    return raw if raw else [text.strip()]


def calculate_ambiguity_groups(chunks: list[Chunk]) -> None:
    """Tags chunks with the same chunk_role but different machinery with an ambiguity group ID.
    Tag only; never merges or drops.
    """
    # Group by chunk_role where role is repeated across machinery (maintenance, safety, applications, operation)
    role_machinery_groups: dict[str, list[Chunk]] = {}
    for c in chunks:
        if c.block_type == "figure" or not c.chunk_role or c.chunk_role in ("other", "testing"):
            continue
        role_machinery_groups.setdefault(c.chunk_role, []).append(c)

    for role, group_chunks in role_machinery_groups.items():
        # Check if multiple distinct machinery are present
        distinct_mach = set()
        for c in group_chunks:
            if c.machinery:
                distinct_mach.add(c.machinery[0])

        if len(distinct_mach) >= 2:
            # Assign group ID for this cross-machinery structural role
            grp_id = f"amb_grp_{role}_{hashlib.md5(role.encode()).hexdigest()[:6]}"
            for c in group_chunks:
                c.ambiguity_group_id = grp_id


def process_domain_chunks(
    raw_chunks: Sequence[Chunk],
    taxonomy: Optional[DomainTaxonomy] = None,
    term_index: Optional[TermIndex] = None,
    min_tokens: int = 120,
    target_tokens: int = 350,
    max_tokens: int = 500,
) -> list[Chunk]:
    """Main domain- and machinery-aware chunking pipeline.

    Rules:
      a. domain_ids from taxonomy.assign_domain(section_title).
      b. per paragraph: dominant machinery.
      c. boundaries: never merge across domain change; split on dominant machinery change
         within min 120 / target 350 / max 500 tokens; attach small tail to neighbor with same machinery.
      d. chunk_role from deterministic keyword map.
      e. topic_tags = matched terms verified in chunk text, top 10.
      f. ambiguity_group_id tagged for repeated structural roles across machinery.
      g. embed_text = "[domain: <d> | machinery: <m> | role: <r>] <doc> | <section>\\n<content>".
      h. figure chunks inherit domain/machinery from nearest text chunk in same section.
    """
    tax = taxonomy or get_shared_taxonomy()
    tindex = term_index or get_shared_term_index()

    tagged_chunks: list[Chunk] = []
    last_text_chunk_by_section: dict[str, Chunk] = {}

    for raw_chk in raw_chunks:
        # Handle figures: inherit from nearest text chunk in same section
        if raw_chk.block_type == "figure" or raw_chk.is_ai_generated:
            sec = raw_chk.section_title or "General"
            nearest = last_text_chunk_by_section.get(sec)
            dom_ids = nearest.domain_ids if nearest else tax.assign_domain(sec)
            mach = nearest.machinery if nearest else []
            eq_class = nearest.equipment_class if nearest else "general"
            role = nearest.chunk_role if nearest else "other"

            chk_copy = raw_chk.model_copy()
            chk_copy.domain_ids = dom_ids
            chk_copy.machinery = mach
            chk_copy.equipment_class = eq_class
            chk_copy.chunk_role = role
            chk_copy.topic_tags = []
            chk_copy.meta_version = "v1"
            tagged_chunks.append(chk_copy)
            continue

        sec_title = raw_chk.section_title or "General"
        domain_ids = tax.assign_domain(sec_title)
        primary_domain = domain_ids[0] if domain_ids else "unclassified"
        role = detect_chunk_role(sec_title, raw_chk.content)

        # Split content into paragraphs to detect boundary shifts
        paras = split_paragraphs(raw_chk.content)
        if len(paras) <= 1:
            # Single paragraph or short chunk: evaluate machinery directly
            mach = detect_machinery_in_text(raw_chk.content, sec_title, tindex)
            eff_domain = primary_domain
            if (eff_domain == "unclassified" or "osd machines" in sec_title.lower()) and mach:
                eff_domain = MACHINERY_TO_DOMAIN.get(mach[0], eff_domain)
            eff_domain_ids = [eff_domain] if eff_domain != "unclassified" else domain_ids

            eq_class = detect_equipment_class(eff_domain, mach)
            tags = extract_topic_tags(raw_chk.content, tindex, max_tags=10)

            c_mod = raw_chk.model_copy()
            c_mod.domain_ids = eff_domain_ids
            c_mod.machinery = mach
            c_mod.equipment_class = eq_class
            c_mod.chunk_role = role
            c_mod.topic_tags = tags
            c_mod.meta_version = "v1"

            # Construct embed_text
            mach_str = mach[0] if mach else "general"
            c_mod.embed_text = f"[domain: {eff_domain} | machinery: {mach_str} | role: {role}] {raw_chk.doc_id} | {sec_title}\n{raw_chk.content}"

            tagged_chunks.append(c_mod)
            last_text_chunk_by_section[sec_title] = c_mod
            continue

        # Multi-paragraph chunk: evaluate per-paragraph machinery and detect boundary shifts
        para_info: list[tuple[str, list[str], int]] = []
        for p in paras:
            p_mach = detect_machinery_in_text(p, sec_title, tindex)
            tok_count = len(p.split())
            para_info.append((p, p_mach, tok_count))

        # Boundary clustering
        current_cluster: list[str] = []
        current_mach: list[str] = []
        current_tokens = 0
        chunk_sub_idx = 0

        for p_text, p_mach, p_toks in para_info:
            p_primary_mach = p_mach[0] if p_mach else None
            curr_primary_mach = current_mach[0] if current_mach else None

            # Split condition: dominant machinery changes between adjacent paragraphs (both non-null, different, neither generic)
            should_split = bool(
                current_cluster
                and p_primary_mach
                and curr_primary_mach
                and p_primary_mach != curr_primary_mach
            )

            # Max token overflow split
            if current_tokens + p_toks > max_tokens and current_tokens >= min_tokens:
                should_split = True

            if should_split:
                cluster_content = "\n\n".join(current_cluster)
                tags = extract_topic_tags(cluster_content, tindex, max_tags=10)
                eff_domain = primary_domain
                if (eff_domain == "unclassified" or "osd machines" in sec_title.lower()) and current_mach:
                    eff_domain = MACHINERY_TO_DOMAIN.get(current_mach[0], eff_domain)
                eff_domain_ids = [eff_domain] if eff_domain != "unclassified" else domain_ids
                eq_class = detect_equipment_class(eff_domain, current_mach)

                new_cid = f"{raw_chk.chunk_id}_s{chunk_sub_idx}" if chunk_sub_idx > 0 else raw_chk.chunk_id
                mach_str = current_mach[0] if current_mach else "general"
                emb_hdr = f"[domain: {eff_domain} | machinery: {mach_str} | role: {role}] {raw_chk.doc_id} | {sec_title}\n{cluster_content}"

                c_new = raw_chk.model_copy()
                c_new.chunk_id = new_cid
                c_new.content = cluster_content
                c_new.domain_ids = eff_domain_ids
                c_new.machinery = current_mach
                c_new.equipment_class = eq_class
                c_new.chunk_role = role
                c_new.topic_tags = tags
                c_new.meta_version = "v1"
                c_new.embed_text = emb_hdr

                tagged_chunks.append(c_new)
                last_text_chunk_by_section[sec_title] = c_new
                chunk_sub_idx += 1

                current_cluster = [p_text]
                current_mach = p_mach
                current_tokens = p_toks
            else:
                current_cluster.append(p_text)
                if p_mach and not current_mach:
                    current_mach = p_mach
                elif p_mach and current_mach and p_mach[0] not in current_mach:
                    current_mach.append(p_mach[0])
                current_tokens += p_toks

        # Flush remaining cluster
        if current_cluster:
            cluster_content = "\n\n".join(current_cluster)
            # If tiny tail (< min_tokens) and previous sub-chunk exists with same machinery, merge
            if current_tokens < min_tokens and chunk_sub_idx > 0:
                prev_chk = tagged_chunks[-1]
                prev_primary = prev_chk.machinery[0] if prev_chk.machinery else None
                curr_primary = current_mach[0] if current_mach else None
                if prev_primary == curr_primary:
                    prev_chk.content += "\n\n" + cluster_content
                    prev_chk.topic_tags = extract_topic_tags(prev_chk.content, tindex, max_tags=10)
                    mach_str = prev_chk.machinery[0] if prev_chk.machinery else "general"
                    p_dom = prev_chk.domain_ids[0] if prev_chk.domain_ids else primary_domain
                    prev_chk.embed_text = f"[domain: {p_dom} | machinery: {mach_str} | role: {role}] {raw_chk.doc_id} | {sec_title}\n{prev_chk.content}"
                    continue

            tags = extract_topic_tags(cluster_content, tindex, max_tags=10)
            eff_domain = primary_domain
            if (eff_domain == "unclassified" or "osd machines" in sec_title.lower()) and current_mach:
                eff_domain = MACHINERY_TO_DOMAIN.get(current_mach[0], eff_domain)
            eff_domain_ids = [eff_domain] if eff_domain != "unclassified" else domain_ids
            eq_class = detect_equipment_class(eff_domain, current_mach)

            new_cid = f"{raw_chk.chunk_id}_s{chunk_sub_idx}" if chunk_sub_idx > 0 else raw_chk.chunk_id
            mach_str = current_mach[0] if current_mach else "general"
            emb_hdr = f"[domain: {eff_domain} | machinery: {mach_str} | role: {role}] {raw_chk.doc_id} | {sec_title}\n{cluster_content}"

            c_new = raw_chk.model_copy()
            c_new.chunk_id = new_cid
            c_new.content = cluster_content
            c_new.domain_ids = eff_domain_ids
            c_new.machinery = current_mach
            c_new.equipment_class = eq_class
            c_new.chunk_role = role
            c_new.topic_tags = tags
            c_new.meta_version = "v1"
            c_new.embed_text = emb_hdr

            tagged_chunks.append(c_new)
            last_text_chunk_by_section[sec_title] = c_new

    # Tag ambiguity groups
    calculate_ambiguity_groups(tagged_chunks)

    # Propagate ambiguity_group_id to figure chunks from nearest text chunk in same section
    for c in tagged_chunks:
        if c.block_type == "figure" or c.is_ai_generated:
            sec = c.section_title or "General"
            nearest = last_text_chunk_by_section.get(sec)
            if nearest and nearest.ambiguity_group_id:
                c.ambiguity_group_id = nearest.ambiguity_group_id

    return tagged_chunks
