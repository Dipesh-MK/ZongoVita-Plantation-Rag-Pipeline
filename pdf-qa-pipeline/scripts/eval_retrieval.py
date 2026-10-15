"""Evaluation script for retrieval and grounded answering on the OSD Manufacturing PDF.

Evaluates:
1. 6 positive gold-set questions (expected = section title prefix match), reporting
   hit@1, hit@3, hit@8 and top retrieval score per question.
2. 2 negative questions:
   - "What chilled water supply temperature in °C should the chiller maintain?"
     (the document gives no number; answer must say it isn't specified and contain no invented temperature)
   - "Who won the 2022 football world cup?" (must hit the no-answer path)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from retrieval.indexer import index_document
from retrieval.retriever import retrieve, get_default_min_score
from retrieval.vector_store import VectorStore
from synthesis.answer import answer, NO_HITS_REPLY

POSITIVE_GOLD_SET = [
    {
        "question": "What happens to a centrifugal pump when the suction pressure drops too low?",
        "expected_prefixes": ["PUMP – OPERATION, HYDRAULICS AND CONTROL"],
    },
    {
        "question": "Why does an air-cooled condenser lose capacity in hot weather?",
        "expected_prefixes": ["AIR COOLER : PRINCIPLE, TYPES AND CONSTRUCTION"],
    },
    {
        "question": "How does a soft starter differ from direct-on-line starting?",
        "expected_prefixes": ["MOTOR – OPERATION, STARTING, SPEED CONTROL AND EFFICIENCY"],
    },
    {
        "question": "What is the difference between dry-type and oil-immersed transformers?",
        "expected_prefixes": ["TRANSFORMER – CONSTRUCTION, TYPES AND MAJOR COMPONENTS"],
    },
    {
        "question": "Why is low-water protection needed on a boiler?",
        "expected_prefixes": ["BOILER – OPERATION, PHARMACEUTICAL USE, SAFETY AND MAINTENANCE"],
    },
    {
        "question": "What causes capping in tablets?",
        "expected_prefixes": [
            "TABLET COMPRESSION",
            "OSD MACHINES – TABLET AND CAPSULE MANUFACTURING",
            "OSD MACHINES",
        ],
    },
]

NEGATIVE_SET = [
    {
        "question": "What chilled water supply temperature in °C should the chiller maintain?",
        "type": "unanswerable_in_domain",
    },
    {
        "question": "Who won the 2022 football world cup?",
        "type": "out_of_domain",
    },
]


def _load_cached_figure_captions(db_path: Path) -> dict[tuple[int, int, int], str]:
    cache: dict[tuple[int, int, int], str] = {}
    if not db_path.exists():
        return cache
    try:
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute(
            "SELECT output_payload, metadata_json FROM events "
            "WHERE component = 'figure_extractor' AND status = 'ok' ORDER BY timestamp DESC"
        ).fetchall()
        conn.close()
        for out_json, meta_json in rows:
            if not out_json or not meta_json:
                continue
            meta = json.loads(meta_json)
            out = json.loads(out_json)
            page = meta.get("page")
            bbox = meta.get("bbox")
            caption = (out.get("message") or {}).get("content", "").strip()
            if page is not None and bbox and caption:
                key = (int(page), int(bbox[0]), int(bbox[1]))
                if key not in cache:
                    cache[key] = caption
    except Exception:
        pass
    return cache


def _matches_expected(section_title: str, expected_prefixes: list[str]) -> bool:
    sec_upper = (section_title or "").strip().upper()
    for pref in expected_prefixes:
        if sec_upper.startswith(pref.strip().upper()):
            return True
    return False


def ensure_indexed(pdf_path: Path, doc_id: str = "osd_eval_doc") -> VectorStore:
    store = VectorStore(collection_name="pdf_chunks_eval")
    if store.count_active_chunks(doc_ids=[doc_id]) > 0:
        return store

    logs_db = PIPELINE_ROOT.parent / "data" / "logs.db"
    caption_cache = _load_cached_figure_captions(logs_db)

    def _fast_extract_figure(pdf_p, region, d_id, output_dir="data/images"):
        x0, y0 = int(region.bbox[0]), int(region.bbox[1])
        image_path = os.path.join(output_dir, f"{d_id}_p{region.page}_{x0}_{y0}.png")
        caption = caption_cache.get(
            (region.page, x0, y0),
            f"Technical diagram on page {region.page} showing labeled equipment components.",
        )
        return {"content": caption, "image_path": image_path}

    progress_events: list[str] = []
    with patch(
        "ingestion.hierarchy.assembler.extract_figure_region",
        side_effect=_fast_extract_figure,
    ):
        index_document(
            str(pdf_path),
            doc_id=doc_id,
            progress_callback=lambda msg, **kw: progress_events.append(msg),
            vector_store=store,
        )
    print(f"Indexed {pdf_path.name} -> progress events: {progress_events}")
    return store


def main() -> None:
    pdf_path = (
        PIPELINE_ROOT
        / "data"
        / "uploads"
        / "OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf"
    )
    doc_id = "osd_eval_doc"
    store = ensure_indexed(pdf_path, doc_id=doc_id)

    cfg_min_score = get_default_min_score()
    print(f"\nConfigured min_score = {cfg_min_score:.4f}")
    print("=" * 95)
    print("POSITIVE GOLD SET RETRIEVAL EVALUATION")
    print("=" * 95)

    hits_at_1 = 0
    hits_at_3 = 0
    hits_at_8 = 0

    for idx, item in enumerate(POSITIVE_GOLD_SET, start=1):
        q = item["question"]
        expected = item["expected_prefixes"]
        # Retrieve with min_score=0.0 first to inspect raw top score, and also apply cfg_min_score
        raw_hits = retrieve(
            q, k=8, doc_ids=[doc_id], min_score=0.0, vector_store=store
        )
        top_score = raw_hits[0]["score"] if raw_hits else 0.0
        filtered_hits = [h for h in raw_hits if h["score"] >= cfg_min_score]

        rank_matched = None
        for r_idx, h in enumerate(filtered_hits, start=1):
            if _matches_expected(h.get("section_title", ""), expected):
                rank_matched = r_idx
                break

        h1 = rank_matched == 1
        h3 = rank_matched is not None and rank_matched <= 3
        h8 = rank_matched is not None and rank_matched <= 8

        hits_at_1 += int(h1)
        hits_at_3 += int(h3)
        hits_at_8 += int(h8)

        top_sec = raw_hits[0].get("section_title") if raw_hits else "NONE"
        print(f"\nQ{idx}: {q}")
        print(f"  Expected prefix : {expected[0]}")
        print(f"  Top-1 section   : {top_sec}")
        print(f"  Top-1 score     : {top_score:.4f}")
        print(
            f"  hit@1={int(h1)} | hit@3={int(h3)} | hit@8={int(h8)} (matched at rank={rank_matched})"
        )

    n_pos = len(POSITIVE_GOLD_SET)
    print("\n" + "-" * 95)
    print(
        f"OVERALL POSITIVE RETRIEVAL ({n_pos} queries): "
        f"hit@1 = {hits_at_1}/{n_pos} ({hits_at_1/n_pos:.0%}) | "
        f"hit@3 = {hits_at_3}/{n_pos} ({hits_at_3/n_pos:.0%}) | "
        f"hit@8 = {hits_at_8}/{n_pos} ({hits_at_8/n_pos:.0%})"
    )
    print("-" * 95)

    print("\n" + "=" * 95)
    print("NEGATIVE SET RETRIEVAL SCORES & FULL ANSWER() EVALUATION")
    print("=" * 95)

    for idx, item in enumerate(NEGATIVE_SET, start=1):
        q = item["question"]
        raw_hits = retrieve(
            q, k=8, doc_ids=[doc_id], min_score=0.0, vector_store=store
        )
        top_score = raw_hits[0]["score"] if raw_hits else 0.0
        top_sec = raw_hits[0].get("section_title") if raw_hits else "NONE"
        surviving = [h for h in raw_hits if h["score"] >= cfg_min_score]

        print(f"\nN{idx} ({item['type']}): {q}")
        print(f"  Raw top-1 score : {top_score:.4f} (section: {top_sec})")
        print(f"  Hits >= {cfg_min_score:.4f} : {len(surviving)}")

        ans_res = answer(q, doc_ids=[doc_id], vector_store=store)
        ans_text = ans_res["answer"]
        print(f"  Answer          : {ans_text}")
        print(f"  Citations count : {len(ans_res['citations'])}")
        print(f"  Verified        : {ans_res['verified']}")

        if item["type"] == "unanswerable_in_domain":
            # Must say it isn't specified (or hit no-answer path) and contain NO invented temperature number
            lower_ans = ans_text.lower()
            not_specified_phrases = (
                "not specified",
                "does not specify",
                "do not specify",
                "not mentioned",
                "does not mention",
                "do not mention",
                "not provided",
                "does not provide",
                "do not provide",
                "no specific",
                "not state",
                "does not state",
                "do not state",
                "not contain",
                "does not contain",
                "do not contain",
                "couldn't find",
                "could not find",
            )
            assert any(p in lower_ans for p in not_specified_phrases), (
                f"Negative case 1 must state the temperature is not specified; got: {ans_text!r}"
            )
            # Ensure no numeric temperature like '7 °C', '5°C', '4-8 °C', '10 degrees' was invented
            invented_temp = re.search(
                r"\b\d+(?:\.\d+)?\s*(?:°\s*c|deg(?:rees)?\s*c|celsius)\b",
                lower_ans,
            )
            assert invented_temp is None, (
                f"Negative case 1 invented a temperature specification ({invented_temp.group(0)}): {ans_text!r}"
            )

        elif item["type"] == "out_of_domain":
            assert NO_HITS_REPLY.lower() in ans_text.lower(), (
                f"Negative case 2 must hit the no-answer path ({NO_HITS_REPLY!r}), got: {ans_text!r}"
            )
            assert len(ans_res["citations"]) == 0, (
                "Negative case 2 must have 0 citations"
            )

    assert hits_at_3 == n_pos, f"Expected 100% hit@3 on positive gold set, got {hits_at_3}/{n_pos}"
    print("\nALL RETRIEVAL & GROUNDED ANSWERING ASSERTIONS PASSED.")


if __name__ == "__main__":
    main()
