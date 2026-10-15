#!/usr/bin/env python3
"""Dedicated Generator for Cross-Domain Technical Questions.

Generates at least 100 verified cross-domain questions spanning distinct plant
modules (utilities, manufacturing processes, quality control, HVAC cleanrooms).
Designed to test whether the LLM answers multi-domain questions sequentially
('one module at a time') with grounded evidence from each domain.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from evaluation.filters import map_quote_to_paragraphs
from evaluation.generators import _parse_json_payload
from evaluation.passages import PassageRecord
from evaluation.text_normalizer import is_verbatim_match
from observability import llm_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("generate_cross_domain")


def classify_module(passage: PassageRecord) -> str:
    """Classifies a passage into its specific pharmaceutical plant equipment/process module."""
    t = passage.text.lower()
    if "chiller" in t or "water cooler" in t:
        return "chiller_utilities"
    if "pump" in t:
        return "pumps_and_hydraulics"
    if "motor" in t and ("rotor" in t or "squirrel" in t or "torque" in t or "stator" in t or "enclosure" in t):
        return "electric_motors"
    if "transformer" in t or "voltage regulation" in t or "secondary winding" in t:
        return "transformers_and_power"
    if "boiler" in t or "steam" in t:
        return "boiler_and_steam"
    if "ahu" in t or "air handling" in t or "hvac" in t or "air changes" in t:
        return "cleanroom_hvac_ahu"
    if "compressor" in t:
        return "compressed_air_systems"
    if "granulation" in t or "fluid bed" in t:
        return "granulation_and_drying"
    if "compression" in t and ("tablet" in t or "punch" in t or "die" in t or "pre-compression" in t):
        return "tablet_compression"
    if "coating" in t:
        return "tablet_coating"
    if "capsule" in t or "encapsulat" in t:
        return "capsule_filling"
    if "dispensing" in t or "weighing" in t:
        return "dispensing_and_raw_materials"
    if "dissolution" in t or "disintegration" in t or "hardness" in t or "friability" in t:
        return "quality_testing"
    if "gmp" in t or "cross-contamination" in t:
        return "gmp_and_facility"
    return "process_formulation"


def generate_single_cross_domain(
    selected_passages: list[tuple[str, PassageRecord]],
    model: str = "qwen/qwen3.8-27b",
    provider: str = "groq",
) -> dict[str, Any] | None:
    """Prompts the LLM to generate a cross-domain question spanning 2 or 3 distinct modules."""
    num_parts = len(selected_passages)
    modules_desc = "\n".join(
        f"- Module {idx + 1} ({mod_name.replace('_', ' ').title()}): Section '{p.section_title}' ({p.doc_filename} p.{p.page})"
        for idx, (mod_name, p) in enumerate(selected_passages)
    )
    passages_text = "\n\n".join(
        f"--- PASSAGE {idx + 1} [Module: {mod_name.replace('_', ' ').title()}] ---\n{p.text}"
        for idx, (mod_name, p) in enumerate(selected_passages)
    )

    prompt = f"""You are a senior pharmaceutical plant systems integration engineer.
Generate exactly ONE unified cross-domain technical question that asks about concepts across ALL of the following distinct plant modules:
{modules_desc}

The question is specifically designed to test if an LLM answers technical questions one module at a time without confusion or tangling.

{passages_text}

Rules:
1. The question must explicitly ask about a specific technical aspect from Module 1 and Module 2{ ' and Module 3' if num_parts == 3 else '' }.
2. The reference answer must answer one module at a time in order (e.g. "First, regarding Module 1... Next, regarding Module 2...").
3. For each module, you MUST provide an exact verbatim evidence quote copied directly from that module's passage.
4. Provide a clear anchor entity that bridges or identifies the system interaction.

Return strict JSON only:
{{
  "question": "...",
  "reference_answer": "...",
  {" ".join(f'"evidence_quote_{i+1}": "...",' for i in range(num_parts))}
  "anchor_entity": "..."
}}
"""

    messages = [
        {"role": "system", "content": "You are a technical evaluation engineer. Output valid JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        res = llm_client.chat(
            messages=messages,
            model=model,
            provider=provider,
            format="json",
            options={"temperature": 0.2, "num_ctx": 8192},
        )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        ans = data.get("reference_answer", "").strip()
        if not q or not ans:
            return None

        # Verify all evidence quotes
        evidence_quotes = []
        for i in range(num_parts):
            eq_key = f"evidence_quote_{i+1}"
            eq_val = data.get(eq_key, "").strip()
            if not eq_val:
                return None
            passage = selected_passages[i][1]
            if not is_verbatim_match(eq_val, passage.text):
                # Try finding if quote was in quotes list
                quotes_list = data.get("evidence_quotes", [])
                if i < len(quotes_list) and is_verbatim_match(quotes_list[i], passage.text):
                    eq_val = quotes_list[i].strip()
                else:
                    return None
            evidence_quotes.append(eq_val)

        return {
            "question": q,
            "reference_answer": ans,
            "evidence_quotes": evidence_quotes,
            "anchor_entity": data.get("anchor_entity") or selected_passages[0][1].section_title,
        }
    except Exception as exc:
        logger.debug("Cross domain generation attempt failed: %s", exc)
        return None


def run_cross_domain_generation(
    target_count: int = 105,
    dataset_dir: Path = Path("data/eval/datasets/v2_large"),
    model: str = "qwen/qwen3.8-27b",
    provider: str = "groq",
) -> list[dict[str, Any]]:
    """Runs generation loop to create at least target_count cross-domain questions."""
    passages_file = dataset_dir / "passages.jsonl"
    if not passages_file.is_file():
        raise FileNotFoundError(f"Passages file not found: {passages_file}")

    all_passages: list[PassageRecord] = []
    with open(passages_file, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                all_passages.append(PassageRecord(**json.loads(line)))

    # Classify passages into modules
    passages_by_module: dict[str, list[PassageRecord]] = defaultdict(list)
    for p in all_passages:
        mod = classify_module(p)
        p.domain_ids = [mod]
        passages_by_module[mod].append(p)

    distinct_modules = [m for m, plist in passages_by_module.items() if len(plist) >= 1]
    logger.info("Found %d distinct modules across %d passages:", len(distinct_modules), len(all_passages))
    for m in sorted(distinct_modules):
        logger.info("  • %-30s: %d passages", m, len(passages_by_module[m]))

    accepted_cross_rows: list[dict[str, Any]] = []
    accepted_families: list[dict[str, Any]] = []
    seen_questions: set[str] = set()

    start_time = time.time()
    attempt = 0
    max_attempts = target_count * 5

    # Target 80% 2-module questions and 20% 3-module questions
    target_3_domain = max(15, int(target_count * 0.20))
    count_3_domain = 0

    print("\n" + "=" * 70)
    print(f"GENERATING {target_count} CROSS-DOMAIN QUESTIONS...")
    print("=" * 70)

    while len(accepted_cross_rows) < target_count and attempt < max_attempts:
        attempt += 1

        # Decide whether to sample 2 or 3 modules
        sample_size = 3 if (count_3_domain < target_3_domain and random.random() < 0.35) else 2
        selected_mods = random.sample(distinct_modules, sample_size)
        selected_passages: list[tuple[str, PassageRecord]] = [
            (mod, random.choice(passages_by_module[mod])) for mod in selected_mods
        ]

        cand = generate_single_cross_domain(selected_passages, model=model, provider=provider)
        if not cand:
            continue

        q_text = cand["question"]
        if q_text in seen_questions:
            continue
        seen_questions.add(q_text)

        fam_id = f"fam_cross_{uuid.uuid4().hex[:8]}"
        qid = f"q_{fam_id}_0"
        mod_names = [m for m, _ in selected_passages]
        gold_entries = [
            {
                "doc_filename": p.doc_filename,
                "doc_sha256": p.doc_sha256,
                "doc_id": p.doc_filename,
                "page": p.page,
                "page_end": p.page_end,
                "section_title": p.section_title,
                "source_spans": p.source_spans,
                "text_hash": p.text_hash,
                "text": p.text,
                "passage_id": p.passage_id,
                "chunk_id": p.chunk_id,
                "domain_ids": [mod],
            }
            for mod, p in selected_passages
        ]

        all_paras = []
        for idx, (mod, p) in enumerate(selected_passages):
            all_paras.extend(map_quote_to_paragraphs(cand["evidence_quotes"][idx], p))

        row = {
            "question_id": qid,
            "family_id": fam_id,
            "variant_of": None,
            "variant_style": "base",
            "question": q_text,
            "reference_answer": cand["reference_answer"],
            "key_facts": cand["evidence_quotes"],
            "category": "cross_domain",
            "subtype": f"cross_{sample_size}",
            "question_type": "conditional_or_comparison",
            "expected_behavior": "answer_first_domain_then_offer_next",
            "answerable": True,
            "domains": mod_names,
            "domains_in_mention_order": mod_names,
            "anchor_entity": cand["anchor_entity"],
            "terms_used": [],
            "evidence_quotes": cand["evidence_quotes"],
            "paragraphs": all_paras,
            "gold": gold_entries,
            "gold_by_domain": {mod: [gold] for mod, gold in zip(mod_names, gold_entries)},
            "alternate_gold": [],
            "false_premise": None,
            "truth_quote": None,
        }

        accepted_cross_rows.append(row)
        accepted_families.append({
            "family_id": fam_id,
            "base_question_id": qid,
            "base_question": q_text,
            "variant_ids": [qid],
            "category": "cross_domain",
            "passage_id": "+".join(p.passage_id for _, p in selected_passages),
            "domains": mod_names,
        })

        if sample_size == 3:
            count_3_domain += 1

        elapsed = time.time() - start_time
        rate = len(accepted_cross_rows) / max(1.0, elapsed)
        eta_sec = (target_count - len(accepted_cross_rows)) / max(0.01, rate)
        print(
            f"[{len(accepted_cross_rows):3d}/{target_count}] cross_{sample_size} "
            f"({' + '.join(mod_names[:2])}{' + ' + mod_names[2] if sample_size == 3 else ''}) "
            f"| ETA: {int(eta_sec)}s"
        )

    # 1. Save dedicated cross_domain_100.jsonl
    dedicated_file = dataset_dir / "cross_domain_100.jsonl"
    with open(dedicated_file, "w", encoding="utf-8") as f:
        for r in accepted_cross_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    logger.info("Saved %d cross-domain questions to %s", len(accepted_cross_rows), dedicated_file)

    # 2. Update sections/cross_domain.jsonl
    sections_cross_file = dataset_dir / "sections" / "cross_domain.jsonl"
    sections_cross_file.parent.mkdir(parents=True, exist_ok=True)
    with open(sections_cross_file, "w", encoding="utf-8") as f:
        for r in accepted_cross_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # 3. Read existing dataset.jsonl and append new cross_domain rows
    dataset_file = dataset_dir / "dataset.jsonl"
    existing_rows = []
    if dataset_file.is_file():
        with open(dataset_file, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    # Don't duplicate if cross_domain previously existed
                    if r.get("category") != "cross_domain":
                        existing_rows.append(r)

    # Combine existing + new cross_domain rows
    combined_rows = existing_rows + accepted_cross_rows
    # Sort or assign dev/test split (60% dev, 40% test for newly added cross-domain)
    with open(dataset_file, "w", encoding="utf-8") as f:
        for r in combined_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    logger.info("Updated %s with total %d questions (added %d cross_domain)", dataset_file, len(combined_rows), len(accepted_cross_rows))

    # 4. Update families.jsonl
    families_file = dataset_dir / "families.jsonl"
    existing_families = []
    if families_file.is_file():
        with open(families_file, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    fam = json.loads(line)
                    if fam.get("category") != "cross_domain":
                        existing_families.append(fam)

    combined_families = existing_families + accepted_families
    with open(families_file, "w", encoding="utf-8") as f:
        for fam in combined_families:
            f.write(json.dumps(fam, ensure_ascii=False) + "\n")

    # 5. Update manifest.json
    manifest_file = dataset_dir / "manifest.json"
    if manifest_file.is_file():
        with open(manifest_file, encoding="utf-8") as f:
            manifest = json.load(f)

        counts = manifest.get("counts", {})
        counts["total_questions"] = len(combined_rows)
        counts["families"] = len(combined_families)
        categories = counts.get("categories", {})
        categories["cross_domain"] = len(accepted_cross_rows)
        counts["categories"] = categories

        # Dev / test split counts
        # Assign split: first 60% of cross-domain to dev, remaining 40% to test
        dev_cross = int(len(accepted_cross_rows) * 0.6)
        test_cross = len(accepted_cross_rows) - dev_cross
        counts["dev"] = counts.get("dev", 790) + dev_cross
        counts["test"] = counts.get("test", 530) + test_cross

        manifest["counts"] = counts
        manifest["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        with open(manifest_file, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

    # 6. Update coverage.md
    coverage_file = dataset_dir / "coverage.md"
    if coverage_file.is_file():
        content = coverage_file.read_text(encoding="utf-8")
        # Update or add cross_domain
        if "- **cross_domain**:" in content:
            import re
            content = re.sub(r"- \*\*cross_domain\*\*: \d+", f"- **cross_domain**: {len(accepted_cross_rows)}", content)
        else:
            content = content.replace(
                "## Category Counts\n",
                f"## Category Counts\n- **cross_domain**: {len(accepted_cross_rows)}\n"
            )
        coverage_file.write_text(content, encoding="utf-8")

    print("\n" + "=" * 70)
    print(f"SUCCESSFULLY GENERATED {len(accepted_cross_rows)} CROSS-DOMAIN QUESTIONS!")
    print(f"  • 2-Module Cross Questions: {len(accepted_cross_rows) - count_3_domain}")
    print(f"  • 3-Module Cross Questions: {count_3_domain}")
    print(f"  • Dedicated output saved: {dedicated_file}")
    print(f"  • Section output saved:   {sections_cross_file}")
    print(f"  • Master dataset updated: {dataset_file} ({len(combined_rows)} total rows)")
    print("=" * 70 + "\n")

    return accepted_cross_rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate 100+ Cross-Domain Technical Questions.")
    parser.add_argument("--count", type=int, default=105, help="Number of cross-domain questions to generate.")
    parser.add_argument("--dataset-dir", type=str, default="data/eval/datasets/v2_large", help="Dataset directory.")
    parser.add_argument("--model", type=str, default="qwen/qwen3.8-27b", help="LLM model name.")
    parser.add_argument("--provider", type=str, default="groq", help="LLM provider.")
    args = parser.parse_args()

    run_cross_domain_generation(
        target_count=args.count,
        dataset_dir=Path(args.dataset_dir),
        model=args.model,
        provider=args.provider,
    )
