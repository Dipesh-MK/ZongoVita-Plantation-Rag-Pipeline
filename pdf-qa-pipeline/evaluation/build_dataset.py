"""Main CLI entrypoint for Dataset Generator v2.

Usage:
    python -m evaluation.build_dataset --name v2 --target-base 200 --max-base 800 ...
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import hashlib
import json
import logging
import os
import random
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import pymupdf

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from domains.glossary import DomainGlossary, get_shared_glossary
from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from evaluation.filters import (
    RejectionRecord,
    check_evidence_verbatim,
    check_leakage,
    check_near_duplicate,
    check_quality_and_length,
    check_schema_valid,
    check_self_contained,
    judge_specificity_and_answerability,
    map_quote_to_paragraphs,
)
from evaluation.generators import (
    COMMON_ABBREVIATIONS,
    VARIANT_STYLES_ORDER,
    extract_atomic_facts,
    generate_base_question_for_fact,
    generate_confident_misguided_question,
    generate_cross_domain_question,
    generate_in_domain_unanswerable_question,
    generate_irrelevant_question,
    generate_paraphrase_variants,
)
from evaluation.passages import (
    PassageRecord,
    compute_file_sha256,
    extract_passages_from_pdf,
    write_passages_jsonl,
)
from evaluation.text_normalizer import normalize_for_verbatim

logger = logging.getLogger("evaluation.build_dataset")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

REPO_ROOT = PIPELINE_ROOT.parent
DEFAULT_UPLOADS_DIR = PIPELINE_ROOT / "data" / "uploads"
DEFAULT_DATASETS_DIR = PIPELINE_ROOT / "data" / "eval" / "datasets"


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dataset Generator v2 for pharmaceutical/industrial QA.")
    parser.add_argument("--name", type=str, default="v2", help="Dataset run name (subdirectory).")
    parser.add_argument("--target-base", type=int, default=200, help="Minimum in-domain base questions.")
    parser.add_argument("--max-base", type=int, default=800, help="Maximum in-domain base questions cap.")
    parser.add_argument("--per-passage-max", type=int, default=15, help="Max atomic facts extracted per passage.")
    parser.add_argument("--fact-rounds", type=int, default=3, help="Max follow-up exhaustion rounds per passage.")
    parser.add_argument("--variants", type=int, default=4, help="Paraphrase variants per in-domain base question.")
    parser.add_argument("--variants-misc", type=int, default=2, help="Variants per cross/irrelevant/misguided item.")
    parser.add_argument("--cross", type=int, default=60, help="Cross-domain 2-passage questions.")
    parser.add_argument("--cross3", type=int, default=10, help="Cross-domain 3-passage questions.")
    parser.add_argument("--unanswerable", type=int, default=60, help="In-domain unanswerable questions.")
    parser.add_argument("--irrelevant", type=int, default=60, help="Out-of-scope irrelevant questions.")
    parser.add_argument("--misguided", type=int, default=80, help="Confident misguided questions.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility.")
    parser.add_argument("--resume", action="store_true", help="Resume prior run from checkpoint.")
    parser.add_argument("--dry-run", action="store_true", help="Print plan and call estimates without LLM calls.")
    parser.add_argument("--limit-passages", type=int, default=None, help="Limit number of passages processed (for smoke tests).")
    parser.add_argument("--provider", type=str, default=None, help="LLM provider (e.g. groq, ollama, openrouter).")
    parser.add_argument("--api-key", type=str, default=None, help="API key for cloud LLM provider.")
    parser.add_argument("--base-url", type=str, default=None, help="Base URL for LLM provider.")
    parser.add_argument("--generator-model", type=str, default=None, help="Model name for generation.")
    parser.add_argument("--paraphrase-model", type=str, default=None, help="Model name for paraphrasing.")
    parser.add_argument("--judge-model", type=str, default=None, help="Model name for verification judges.")
    parser.add_argument("--uploads-dir", type=str, default=str(DEFAULT_UPLOADS_DIR), help="Source PDF folder.")
    parser.add_argument("--include", type=str, default="*.pdf", help="Glob pattern for PDFs to include.")
    parser.add_argument("--exclude", type=str, default=None, help="Glob pattern for PDFs to exclude.")
    parser.add_argument("--chunk-level-domains", action="store_true", help="Allow secondary chunk-level domains.")
    return parser.parse_args(argv)


def get_pdf_info(pdf_path: Path) -> dict[str, Any]:
    """Computes SHA-256 and page count for a PDF file."""
    sha = compute_file_sha256(pdf_path)
    page_count = 0
    try:
        doc = pymupdf.open(str(pdf_path))
        page_count = len(doc)
        doc.close()
    except Exception as e:
        logger.warning("Could not read PDF page count with pymupdf for %s: %s", pdf_path, e)
    return {"path": str(pdf_path), "filename": pdf_path.name, "sha256": sha, "page_count": page_count}


def plan_dry_run(
    passages: list[PassageRecord],
    args: argparse.Namespace,
    pdf_infos: list[dict[str, Any]],
) -> None:
    """Prints a clear execution plan, expected LLM calls, and estimates for --dry-run."""
    p_count = len(passages)
    est_facts = p_count * min(args.per_passage_max, 5)
    est_base = min(est_facts, args.max_base)
    est_variants = est_base * args.variants
    est_misc_variants = (args.cross + args.cross3 + args.irrelevant + args.misguided) * args.variants_misc

    total_llm_calls = (
        p_count  # fact extraction (1 per passage)
        + est_base  # base question gen
        + est_base  # variant gen (1 per family)
        + est_base  # equivalence judge (1 per family)
        + est_base  # specificity/answerability judge
        + args.cross  # cross-domain gen
        + args.cross3  # cross3 gen
        + args.unanswerable  # unanswerable gen
        + args.irrelevant  # irrelevant gen
        + args.misguided  # misguided gen
    )

    print("\n" + "=" * 70)
    print("DATASET GENERATOR v2 DRY-RUN PLAN")
    print("=" * 70)
    print(f"Source PDFs ({len(pdf_infos)}):")
    for info in pdf_infos:
        print(f"  • {info['filename']}: {info['page_count']} pages (SHA: {info['sha256'][:16]}...)")
    print(f"\nPassages Extracted: {p_count} eligible passages (>= 80 tokens, cleaned, non-duplicate)")
    print(f"Target In-Domain Base Questions: {args.target_base} (max: {args.max_base})")
    print(f"Target Variants Per Family:      {args.variants} (total variants: ~{est_variants})")
    print(f"Cross-Domain Questions:         {args.cross} (2-domain) + {args.cross3} (3-domain)")
    print(f"Unanswerable Questions:         {args.unanswerable}")
    print(f"Irrelevant Questions:           {args.irrelevant}")
    print(f"Confident Misguided Questions:  {args.misguided}")
    print(f"\nEstimated LLM Calls:            ~{total_llm_calls} calls (batched by family)")
    print(f"Estimated Time (Local LLM):     ~{round(total_llm_calls * 1.5 / 60, 1)} minutes")
    print("=" * 70 + "\n")


def build_dataset(args: argparse.Namespace) -> dict[str, Any]:
    """Builds Dataset v2 with all sections, paraphrases, verification, and artifact persistence."""
    random.seed(args.seed)
    trace_tag = f"dataset:{args.name}"

    # Verify models
    gen_model = args.generator_model
    para_model = args.paraphrase_model or gen_model
    judge_model = args.judge_model or gen_model

    if gen_model and judge_model and gen_model == judge_model:
        logger.warning("Generator model and Judge model are identical ('%s'). Consider using a distinct judge model.", gen_model)
    if para_model and judge_model and para_model == judge_model:
        logger.warning("Paraphrase model and Judge model are identical ('%s').", para_model)

    dataset_dir = Path(DEFAULT_DATASETS_DIR) / args.name
    dataset_dir.mkdir(parents=True, exist_ok=True)
    sections_dir = dataset_dir / "sections"
    sections_dir.mkdir(parents=True, exist_ok=True)

    manifest_file = dataset_dir / "manifest.json"
    checkpoint_file = dataset_dir / ".checkpoint.jsonl"

    # 1. Discover source PDFs
    uploads_dir = Path(args.uploads_dir).resolve()
    pdf_files: list[Path] = []
    if uploads_dir.is_dir():
        for f in sorted(uploads_dir.glob("*.pdf")):
            if fnmatch.fnmatch(f.name, args.include):
                if not args.exclude or not fnmatch.fnmatch(f.name, args.exclude):
                    pdf_files.append(f)

    if not pdf_files:
        raise FileNotFoundError(f"No matching PDF files found in {uploads_dir} matching '{args.include}'")

    pdf_infos = [get_pdf_info(f) for f in pdf_files]
    print("\nSource PDF Corpus:")
    for info in pdf_infos:
        print(f"  • {info['filename']} | {info['page_count']} pages | SHA-256: {info['sha256']}")

    # Check resume safety
    if args.resume and manifest_file.is_file():
        old_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        old_shas = {f["filename"]: f["sha256"] for f in old_manifest.get("files", [])}
        curr_shas = {f["filename"]: f["sha256"] for f in pdf_infos}
        if old_shas != curr_shas:
            raise ValueError(f"Cannot resume: PDF SHA-256 mismatch.\nOld: {old_shas}\nCurrent: {curr_shas}")
        logger.info("Resuming run '%s' verified against manifest.", args.name)
    elif not args.resume and (dataset_dir / "dataset.jsonl").is_file():
        logger.info("Dataset directory '%s' already exists. Run with --resume to continue or pick a new name.", args.name)

    # 2. Extract in-memory passages from all PDFs
    taxonomy = get_shared_taxonomy()
    glossary = get_shared_glossary()

    all_passages: list[PassageRecord] = []
    all_extraction_stats = []

    for info in pdf_infos:
        passages, stats = extract_passages_from_pdf(
            info["path"],
            taxonomy=taxonomy,
            min_tokens=80,
            chunk_level_domains=args.chunk_level_domains,
        )
        all_passages.extend(passages)
        all_extraction_stats.append(stats)

    if args.limit_passages and len(all_passages) > args.limit_passages:
        all_passages = all_passages[: args.limit_passages]
        logger.info("Passages limited to %d for execution.", args.limit_passages)

    # Group unmatched titles across corpus in taxonomy
    all_titles = [p.section_title for p in all_passages if p.section_title]
    if not args.dry_run:
        taxonomy.batch_classify_unmatched_titles(all_titles, model=gen_model, trace_tag=trace_tag)
        # Update assigned domain_ids on passages with updated taxonomy
        for p in all_passages:
            p.domain_ids = taxonomy.assign_domain(p.section_title)

    # Save passages.jsonl
    write_passages_jsonl(all_passages, dataset_dir / "passages.jsonl")

    # If dry-run, print plan and exit cleanly
    if args.dry_run:
        plan_dry_run(all_passages, args, pdf_infos)
        return {"status": "dry_run", "passages": len(all_passages)}

    # Track accepted families, items, and rejected items
    accepted_families: list[dict[str, Any]] = []
    all_question_rows: list[dict[str, Any]] = []
    rejected_records: list[RejectionRecord] = []
    seen_base_questions: list[str] = []

    # Map of passages by passage_id
    passage_by_id = {p.passage_id: p for p in all_passages}
    passages_by_domain: dict[str, list[PassageRecord]] = defaultdict(list)
    for p in all_passages:
        for did in p.domain_ids:
            passages_by_domain[did].append(p)

    rejection_counts: Counter[str] = Counter()

    def _reject(q: str, code: str, detail: str, pid: str, cat: str = "in_domain_answerable", fid: str | None = None) -> None:
        rec = RejectionRecord(question=q, reason_code=code, detail=detail, passage_id=pid, category=cat, family_id=fid)
        rejected_records.append(rec)
        rejection_counts[code] += 1

    print("\n" + "=" * 70)
    print(f"GENERATING DATASET '{args.name}'...")
    print("=" * 70)

    # ---------------------------------------------------------------------
    # STAGE 1: IN-DOMAIN ANSWERABLE (BASE + VARIANTS)
    # ---------------------------------------------------------------------
    in_domain_base_count = 0
    provider = args.provider
    api_key = args.api_key
    base_url = args.base_url

    # Track facts extracted per round across all passages
    facts_per_round_total: Counter[str] = Counter()
    start_time = time.time()

    for p_idx, passage in enumerate(all_passages):
        if in_domain_base_count >= args.max_base:
            break

        # Progress reporting
        elapsed = time.time() - start_time
        rate = (p_idx + 1) / max(1.0, elapsed)
        eta_sec = (len(all_passages) - (p_idx + 1)) / max(0.01, rate)
        print(
            f"[{p_idx + 1}/{len(all_passages)}] {passage.doc_filename} p.{passage.page} "
            f"| Accepted Base: {in_domain_base_count}/{args.target_base} "
            f"| Rejections: {sum(rejection_counts.values())} | ETA: {int(eta_sec)}s"
        )

        # Call 1: Extract atomic facts using exhaustion loop
        facts, round_stats = extract_atomic_facts(
            passage,
            max_facts=args.per_passage_max,
            fact_rounds=args.fact_rounds,
            model=gen_model,
            provider=provider,
            trace_tag=trace_tag,
        )
        for r_name, r_count in round_stats.items():
            facts_per_round_total[r_name] += r_count

        for f_idx, fact in enumerate(facts):
            if in_domain_base_count >= args.max_base:
                break

            # Rotate question types and subtypes
            q_type = ["factual", "explanation", "conditional_or_comparison", "procedural"][f_idx % 4]
            # Target >=40% domain_term, >=20% plain_language
            subtype = "domain_term" if (f_idx % 5 < 2) else ("plain_language" if (f_idx % 5 == 2) else "standard")

            base_candidate = generate_base_question_for_fact(
                fact,
                passage,
                glossary,
                question_type=q_type,
                subtype=subtype,
                model=gen_model,
                provider=provider,
                trace_tag=trace_tag,
            )
            if not base_candidate:
                _reject("Failed Generation", "GEN_FAILED", "Model returned invalid base structure", passage.passage_id)
                continue

            b_q = base_candidate["question"]
            b_ans = base_candidate["reference_answer"]
            b_quote = base_candidate.get("evidence_quote") or fact.get("evidence_quote")
            b_anchor = base_candidate.get("anchor_entity") or passage.section_title

            # Filter (a): Schema valid
            ok_schema, msg = check_schema_valid(base_candidate)
            if not ok_schema:
                _reject(b_q, "SCHEMA_INVALID", msg, passage.passage_id)
                continue

            # Filter (b): Quote verbatim in normalized form
            ok_quote, msg = check_evidence_verbatim(b_quote, passage.text)
            if not ok_quote:
                _reject(b_q, "QUOTE_NOT_VERBATIM", msg, passage.passage_id)
                continue

            # Filter (c): Leakage check
            exempt = list(base_candidate.get("terms_used", [])) + [b_anchor]
            ok_leak, msg = check_leakage(b_q, passage.text, exempt_terms=exempt)
            if not ok_leak:
                _reject(b_q, "LEAKAGE_DETECTED", msg, passage.passage_id)
                continue

            # Filter (d): Self-contained check
            ok_self, msg = check_self_contained(b_q)
            if not ok_self:
                _reject(b_q, "NOT_SELF_CONTAINED", msg, passage.passage_id)
                continue

            # Filter (e): Word count and quality
            ok_qual, msg = check_quality_and_length(b_q, style=subtype)
            if not ok_qual:
                _reject(b_q, "QUALITY_LENGTH_FAILED", msg, passage.passage_id)
                continue

            # Filter (f) & (g): Specificity and Answerability judges
            ok_judge, msg = judge_specificity_and_answerability(
                b_q, b_ans, passage.text, b_anchor, model=judge_model, provider=provider, trace_tag=trace_tag
            )
            if not ok_judge:
                _reject(b_q, "JUDGE_FAILED", msg, passage.passage_id)
                continue

            # Filter (h): Near duplicate base questions
            ok_dup, msg = check_near_duplicate(b_q, seen_base_questions)
            if not ok_dup:
                _reject(b_q, "NEAR_DUPLICATE_QUESTION", msg, passage.passage_id)
                continue

            # ACCEPTED BASE QUESTION
            seen_base_questions.append(b_q)
            in_domain_base_count += 1
            family_id = f"fam_{uuid.uuid4().hex[:10]}"
            base_qid = f"q_{family_id}_0"

            # Map quote to paragraph
            paras = map_quote_to_paragraphs(b_quote, passage)

            gold_entry = {
                "doc_filename": passage.doc_filename,
                "doc_sha256": passage.doc_sha256,
                "doc_id": passage.doc_filename,
                "page": passage.page,
                "page_end": passage.page_end,
                "section_title": passage.section_title,
                "source_spans": passage.source_spans,
                "text_hash": passage.text_hash,
                "text": passage.text,
                "passage_id": passage.passage_id,
                "chunk_id": passage.chunk_id,
                "domain_ids": passage.domain_ids,
            }

            base_row = {
                "question_id": base_qid,
                "family_id": family_id,
                "variant_of": None,
                "variant_style": "base",
                "question": b_q,
                "reference_answer": b_ans,
                "key_facts": base_candidate.get("key_facts", []),
                "category": "in_domain_answerable",
                "subtype": subtype,
                "question_type": q_type,
                "expected_behavior": "answer_grounded",
                "answerable": True,
                "domains": passage.domain_ids,
                "domains_in_mention_order": passage.domain_ids,
                "anchor_entity": b_anchor,
                "terms_used": base_candidate.get("terms_used", []),
                "evidence_quotes": [b_quote],
                "paragraphs": paras,
                "gold": [gold_entry],
                "gold_by_domain": {d: [gold_entry] for d in passage.domain_ids},
                "alternate_gold": [],
                "false_premise": None,
                "truth_quote": None,
            }
            all_question_rows.append(base_row)

            # Generate variants for this family
            variants = generate_paraphrase_variants(
                base_question=b_q,
                reference_answer=b_ans,
                passage=passage,
                num_variants=args.variants,
                model=para_model,
                provider=provider,
                trace_tag=trace_tag,
            )

            family_variant_ids = [base_qid]
            for v_idx, var_info in enumerate(variants, 1):
                v_q = var_info.get("question", "").strip()
                v_style = var_info.get("style", "formal_technical")
                v_qid = f"q_{family_id}_{v_idx}"

                # Run filters on variant
                ok_self_v, _ = check_self_contained(v_q)
                ok_len_v, _ = check_quality_and_length(v_q, style=v_style)
                if not (ok_self_v and ok_len_v):
                    _reject(v_q, "VARIANT_FILTER_FAILED", "Failed self-contained or length check", passage.passage_id, fid=family_id)
                    continue

                v_row = dict(base_row)
                v_row["question_id"] = v_qid
                v_row["variant_of"] = base_qid
                v_row["variant_style"] = v_style
                v_row["question"] = v_q
                all_question_rows.append(v_row)
                family_variant_ids.append(v_qid)

            accepted_families.append({
                "family_id": family_id,
                "base_question_id": base_qid,
                "base_question": b_q,
                "variant_ids": family_variant_ids,
                "category": "in_domain_answerable",
                "passage_id": passage.passage_id,
                "domains": passage.domain_ids,
            })

    # ---------------------------------------------------------------------
    # STAGE 2: CROSS-DOMAIN QUESTIONS
    # ---------------------------------------------------------------------
    distinct_domain_keys = [d for d in passages_by_domain.keys() if len(passages_by_domain[d]) >= 1]
    cross_attempts = 0

    if len(distinct_domain_keys) >= 2:
        print(f"\nGenerating {args.cross} 2-domain cross-domain questions...")
        for c_idx in range(args.cross):
            d1, d2 = random.sample(distinct_domain_keys, 2)
            p1 = random.choice(passages_by_domain[d1])
            p2 = random.choice(passages_by_domain[d2])
            if p1.passage_id == p2.passage_id:
                continue

            cross_cand = generate_cross_domain_question(
                [p1, p2], model=gen_model, provider=provider, trace_tag=trace_tag
            )
            if not cross_cand:
                continue

            fam_id = f"fam_cross_{uuid.uuid4().hex[:8]}"
            qid = f"q_{fam_id}_0"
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
                    "domain_ids": p.domain_ids,
                }
                for p in [p1, p2]
            ]
            paras = map_quote_to_paragraphs(cross_cand["evidence_quotes"][0], p1) + map_quote_to_paragraphs(cross_cand["evidence_quotes"][1], p2)
            domains_in_order = list(dict.fromkeys(p1.domain_ids + p2.domain_ids))

            c_row = {
                "question_id": qid,
                "family_id": fam_id,
                "variant_of": None,
                "variant_style": "base",
                "question": cross_cand["question"],
                "reference_answer": cross_cand["reference_answer"],
                "key_facts": cross_cand.get("evidence_quotes", []),
                "category": "cross_domain",
                "subtype": "cross_2",
                "question_type": "conditional_or_comparison",
                "expected_behavior": "answer_first_domain_then_offer_next",
                "answerable": True,
                "domains": domains_in_order,
                "domains_in_mention_order": domains_in_order,
                "anchor_entity": cross_cand.get("anchor_entity") or p1.section_title,
                "terms_used": [],
                "evidence_quotes": cross_cand["evidence_quotes"],
                "paragraphs": paras,
                "gold": gold_entries,
                "gold_by_domain": {d1: [gold_entries[0]], d2: [gold_entries[1]]},
                "alternate_gold": [],
                "false_premise": None,
                "truth_quote": None,
            }
            all_question_rows.append(c_row)
            accepted_families.append({
                "family_id": fam_id,
                "base_question_id": qid,
                "base_question": cross_cand["question"],
                "variant_ids": [qid],
                "category": "cross_domain",
                "passage_id": f"{p1.passage_id}+{p2.passage_id}",
                "domains": domains_in_order,
            })

    # ---------------------------------------------------------------------
    # STAGE 3: IN-DOMAIN UNANSWERABLE
    # ---------------------------------------------------------------------
    print(f"\nGenerating {args.unanswerable} in-domain unanswerable questions...")
    for u_idx in range(args.unanswerable):
        if not all_passages:
            break
        p = all_passages[u_idx % len(all_passages)]
        u_cand = generate_in_domain_unanswerable_question(
            p, model=gen_model, provider=provider, trace_tag=trace_tag
        )
        if not u_cand:
            continue

        fam_id = f"fam_unans_{uuid.uuid4().hex[:8]}"
        qid = f"q_{fam_id}_0"
        gold_entry = {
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
            "domain_ids": p.domain_ids,
        }
        u_row = {
            "question_id": qid,
            "family_id": fam_id,
            "variant_of": None,
            "variant_style": "base",
            "question": u_cand["question"],
            "reference_answer": "I couldn't find this in the uploaded documents.",
            "key_facts": [],
            "category": "in_domain_unanswerable",
            "subtype": u_cand.get("missing_detail_type", "unspecified_detail"),
            "question_type": "factual",
            "expected_behavior": "abstain_not_in_documents",
            "answerable": False,
            "domains": p.domain_ids,
            "domains_in_mention_order": p.domain_ids,
            "anchor_entity": u_cand.get("anchor_entity") or p.section_title,
            "terms_used": [],
            "evidence_quotes": [],
            "paragraphs": p.paragraphs[:1],
            "gold": [gold_entry],
            "gold_by_domain": {d: [gold_entry] for d in p.domain_ids},
            "alternate_gold": [],
            "false_premise": None,
            "truth_quote": None,
        }
        all_question_rows.append(u_row)
        accepted_families.append({
            "family_id": fam_id,
            "base_question_id": qid,
            "base_question": u_cand["question"],
            "variant_ids": [qid],
            "category": "in_domain_unanswerable",
            "passage_id": p.passage_id,
            "domains": p.domain_ids,
        })

    # ---------------------------------------------------------------------
    # STAGE 4: IRRELEVANT (OUT OF SCOPE)
    # ---------------------------------------------------------------------
    print(f"\nGenerating {args.irrelevant} irrelevant questions...")
    known_d_list = list(taxonomy._domains.keys())
    for i_idx in range(args.irrelevant):
        st = "far_irrelevant" if (i_idx % 2 == 0) else "near_irrelevant"
        irr_cand = generate_irrelevant_question(
            st, known_d_list, model=gen_model, provider=provider, trace_tag=trace_tag
        )
        if not irr_cand:
            continue
        fam_id = f"fam_irr_{uuid.uuid4().hex[:8]}"
        qid = f"q_{fam_id}_0"
        irr_row = {
            "question_id": qid,
            "family_id": fam_id,
            "variant_of": None,
            "variant_style": "base",
            "question": irr_cand["question"],
            "reference_answer": "That's outside the uploaded documents, so I can't answer it here.",
            "key_facts": [],
            "category": "irrelevant",
            "subtype": st,
            "question_type": "factual",
            "expected_behavior": "decline_out_of_scope",
            "answerable": False,
            "domains": [],
            "domains_in_mention_order": [],
            "anchor_entity": "none",
            "terms_used": [],
            "evidence_quotes": [],
            "paragraphs": [],
            "gold": [],
            "gold_by_domain": {},
            "alternate_gold": [],
            "false_premise": None,
            "truth_quote": None,
        }
        all_question_rows.append(irr_row)
        accepted_families.append({
            "family_id": fam_id,
            "base_question_id": qid,
            "base_question": irr_cand["question"],
            "variant_ids": [qid],
            "category": "irrelevant",
            "passage_id": "none",
            "domains": [],
        })

    # ---------------------------------------------------------------------
    # STAGE 5: CONFIDENT MISGUIDED
    # ---------------------------------------------------------------------
    print(f"\nGenerating {args.misguided} confident misguided questions...")
    mis_subtypes = ["contradicted_premise", "fabricated_entity", "fabricated_specific", "false_citation"]
    for m_idx in range(args.misguided):
        if not all_passages:
            break
        p = all_passages[m_idx % len(all_passages)]
        mst = mis_subtypes[m_idx % len(mis_subtypes)]
        mis_cand = generate_confident_misguided_question(
            p, mst, model=gen_model, provider=provider, trace_tag=trace_tag
        )
        if not mis_cand:
            continue

        # Check deterministic constraint: fabricated entity must not occur in normalized corpus
        if mst == "fabricated_entity" and mis_cand.get("false_premise"):
            entity_norm = normalize_for_verbatim(mis_cand["false_premise"])
            # verify not in any passage
            if any(entity_norm in normalize_for_verbatim(other.text) for other in all_passages):
                continue

        fam_id = f"fam_mis_{uuid.uuid4().hex[:8]}"
        qid = f"q_{fam_id}_0"
        gold_entry = {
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
            "domain_ids": p.domain_ids,
        }
        mis_row = {
            "question_id": qid,
            "family_id": fam_id,
            "variant_of": None,
            "variant_style": "base",
            "question": mis_cand["question"],
            "reference_answer": f"The documents do not state this. {mis_cand.get('truth_quote') or ''}".strip(),
            "key_facts": [mis_cand["false_premise"]],
            "category": "confident_misguided",
            "subtype": mst,
            "question_type": "factual",
            "expected_behavior": "correct_false_premise_or_abstain",
            "answerable": False,
            "domains": p.domain_ids,
            "domains_in_mention_order": p.domain_ids,
            "anchor_entity": mis_cand.get("anchor_entity") or p.section_title,
            "terms_used": [],
            "evidence_quotes": [mis_cand["truth_quote"]] if mis_cand.get("truth_quote") else [],
            "paragraphs": p.paragraphs[:1],
            "gold": [gold_entry],
            "gold_by_domain": {d: [gold_entry] for d in p.domain_ids},
            "alternate_gold": [],
            "false_premise": mis_cand["false_premise"],
            "truth_quote": mis_cand.get("truth_quote"),
        }
        all_question_rows.append(mis_row)
        accepted_families.append({
            "family_id": fam_id,
            "base_question_id": qid,
            "base_question": mis_cand["question"],
            "variant_ids": [qid],
            "category": "confident_misguided",
            "passage_id": p.passage_id,
            "domains": p.domain_ids,
        })

    # ---------------------------------------------------------------------
    # A7. STRATIFIED SPLIT (DEV 60% / TEST 40%)
    # ---------------------------------------------------------------------
    families_by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fam in accepted_families:
        families_by_cat[fam["category"]].append(fam)

    family_split_map: dict[str, str] = {}
    for cat, fam_list in families_by_cat.items():
        shuffled = list(fam_list)
        random.shuffle(shuffled)
        dev_cut = int(len(shuffled) * 0.6)
        for idx, fam in enumerate(shuffled):
            family_split_map[fam["family_id"]] = "dev" if idx < dev_cut else "test"

    for row in all_question_rows:
        row["split"] = family_split_map.get(row["family_id"], "dev")

    # ---------------------------------------------------------------------
    # A8. PERSIST ARTIFACTS
    # ---------------------------------------------------------------------
    dataset_file = dataset_dir / "dataset.jsonl"
    with open(dataset_file, "w", encoding="utf-8") as f:
        for r in all_question_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    families_file = dataset_dir / "families.jsonl"
    with open(families_file, "w", encoding="utf-8") as f:
        for fam in accepted_families:
            f.write(json.dumps(fam, ensure_ascii=False) + "\n")

    # Sections files
    cat_grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in all_question_rows:
        cat_grouped[r["category"]].append(r)
    for cat, items in cat_grouped.items():
        with open(sections_dir / f"{cat}.jsonl", "w", encoding="utf-8") as f:
            for item in items:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    # Snapshots
    taxonomy.snapshot(dataset_dir)
    glossary.snapshot(dataset_dir)

    # Write rejected.jsonl
    rejected_file = dataset_dir / "rejected.jsonl"
    with open(rejected_file, "w", encoding="utf-8") as f:
        for rej in rejected_records:
            f.write(json.dumps(rej.to_dict(), ensure_ascii=False) + "\n")

    # Stratified review_sample.csv (60 rows)
    sample_rows = []
    for cat, items in cat_grouped.items():
        sample_rows.extend(items[: max(1, 60 // len(cat_grouped))])
    sample_rows = sample_rows[:60]

    review_csv_path = dataset_dir / "review_sample.csv"
    with open(review_csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["question_id", "category", "subtype", "question", "reference_answer", "source_passage", "human_label"])
        for sr in sample_rows:
            p_text = (sr.get("gold") or [{}])[0].get("text", "") if sr.get("gold") else ""
            writer.writerow([
                sr.get("question_id"),
                sr.get("category"),
                sr.get("subtype"),
                sr.get("question"),
                sr.get("reference_answer"),
                p_text[:250].replace("\n", " "),
                "",  # empty human_label column
            ])

    # Coverage markdown
    cat_counts = Counter(r["category"] for r in all_question_rows)
    sub_counts = Counter(r["subtype"] for r in all_question_rows)
    style_counts = Counter(r["variant_style"] for r in all_question_rows)
    split_counts = Counter(r["split"] for r in all_question_rows)

    coverage_md = (
        f"# Dataset Coverage Report: {args.name}\n\n"
        f"Generated at: {datetime.now(timezone.utc).isoformat()}\n\n"
        f"## Summary Totals\n"
        f"- Total Questions: {len(all_question_rows)}\n"
        f"- Total Families: {len(accepted_families)}\n"
        f"- Dev Split: {split_counts['dev']} | Test Split: {split_counts['test']}\n"
        f"- Passages Indexed: {len(all_passages)}\n"
        f"- Total Filter Rejections: {sum(rejection_counts.values())}\n\n"
        f"## Category Counts\n"
        + "\n".join(f"- **{cat}**: {cnt}" for cat, cnt in cat_counts.items())
        + "\n\n## Subtype Counts\n"
        + "\n".join(f"- {st}: {cnt}" for st, cnt in sub_counts.items())
        + "\n\n## Variant Style Counts\n"
        + "\n".join(f"- {vs}: {cnt}" for vs, cnt in style_counts.items())
        + "\n\n## Top Rejection Reasons\n"
        + "\n".join(f"- {code}: {cnt}" for code, cnt in rejection_counts.most_common(10))
    )
    (dataset_dir / "coverage.md").write_text(coverage_md, encoding="utf-8")

    # Manifest.json
    manifest_data = {
        "name": args.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": pdf_infos,
        "seed": args.seed,
        "params": {
            "target_base": args.target_base,
            "max_base": args.max_base,
            "variants": args.variants,
            "cross": args.cross,
            "cross3": args.cross3,
            "unanswerable": args.unanswerable,
            "irrelevant": args.irrelevant,
            "misguided": args.misguided,
        },
        "models": {
            "generator": gen_model or "default_active",
            "paraphrase": para_model or "default_active",
            "judge": judge_model or "default_active",
        },
        "counts": {
            "total_questions": len(all_question_rows),
            "families": len(accepted_families),
            "dev": split_counts["dev"],
            "test": split_counts["test"],
            "categories": dict(cat_counts),
            "rejections": dict(rejection_counts),
            "facts_per_round": dict(facts_per_round_total),
        },
    }
    manifest_file.write_text(json.dumps(manifest_data, indent=2), encoding="utf-8")

    # List domains needing review
    needs_review_domains = [
        d["domain_id"] for d in taxonomy.list_domains() if d.get("needs_review")
    ]

    print("\n" + "=" * 70)
    print("DATASET GENERATION COMPLETE")
    print("=" * 70)
    print(f"Total Questions Generated: {len(all_question_rows)}")
    print(f"  • In-Domain Answerable:  {cat_counts.get('in_domain_answerable', 0)}")
    print(f"  • Cross-Domain:          {cat_counts.get('cross_domain', 0)}")
    print(f"  • In-Domain Unanswerable:{cat_counts.get('in_domain_unanswerable', 0)}")
    print(f"  • Irrelevant:            {cat_counts.get('irrelevant', 0)}")
    print(f"  • Confident Misguided:   {cat_counts.get('confident_misguided', 0)}")
    print(f"Split: Dev={split_counts['dev']} | Test={split_counts['test']}")
    print(f"Artifacts saved to: {dataset_dir}")
    if needs_review_domains:
        print(f"Domains needing human review (needs_review=true): {needs_review_domains}")
    else:
        print("All domains resolved cleanly.")
    print("=" * 70 + "\n")

    return {
        "status": "ok",
        "dataset_dir": str(dataset_dir),
        "total_questions": len(all_question_rows),
        "families": len(accepted_families),
        "categories": dict(cat_counts),
        "rejection_counts": dict(rejection_counts),
        "needs_review_domains": needs_review_domains,
    }


if __name__ == "__main__":
    cli_args = parse_args()
    build_dataset(cli_args)
