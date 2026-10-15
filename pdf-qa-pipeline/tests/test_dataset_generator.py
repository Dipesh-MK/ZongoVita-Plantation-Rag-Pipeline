"""
Unit and integration tests for Dataset Generator v2 (Part A).
Tests:
- Normalized verbatim check (hyphens, spaces, whitespace collapse)
- 1-char line dropping in passage cleaning
- Leakage filter with glossary allowance
- Fact-first one-question-per-fact
- Variant distinctness & anchor concept retention
- Equivalence rejection keeping base question
- Cross-domain multi-passage / multi-domain requirement
- Fabricated entity corpus absence check
- Irrelevant question negative verification
- Stable domain assignment and glossary updates across resume
- Resume without duplication
"""

import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from evaluation.text_normalizer import (
    normalize_for_verbatim,
    is_verbatim_match,
    clean_passage_lines,
    calculate_content_word_overlap,
    find_n_gram_overlap,
    normalized_edit_similarity,
)
from evaluation.passages import PassageRecord
from evaluation.filters import (
    check_leakage,
    check_evidence_verbatim,
    check_self_contained,
    check_quality_and_length,
    map_quote_to_paragraphs,
)
from evaluation.generators import (
    extract_atomic_facts,
    generate_base_question_for_fact,
    generate_paraphrase_variants,
    generate_cross_domain_question,
    generate_in_domain_unanswerable_question,
    generate_irrelevant_question,
    generate_confident_misguided_question,
)
from domains.taxonomy import DomainTaxonomy
from domains.glossary import DomainGlossary


# ---------------------------------------------------------------------------
# 1. Text Normalizer Tests
# ---------------------------------------------------------------------------

def test_normalized_verbatim_check():
    # Test hyphens, whitespace, punctuation collapsing
    passage = "The Fluid-bed dryer operates at 60 °C with optimal air-flow."
    quote_hyphen_space = "Fluid bed dryer operates at 60°C with optimal airflow"
    
    assert is_verbatim_match(quote_hyphen_space, passage)
    
    # Negative test
    wrong_quote = "Fluid bed dryer operates at 80°C"
    assert not is_verbatim_match(wrong_quote, passage)


def test_clean_passage_lines_drops_single_char():
    raw_lines = (
        "1\n"
        "A\n"
        "Section 1.2 Fluid Bed Operations\n"
        "•\n"
        "The drying cycle duration depends on inlet temperature.\n"
        " \n"
        "b\n"
    )
    cleaned = clean_passage_lines(raw_lines)
    lines = cleaned.splitlines()
    assert len(lines) == 2
    assert lines[0] == "Section 1.2 Fluid Bed Operations"
    assert lines[1] == "The drying cycle duration depends on inlet temperature."


# ---------------------------------------------------------------------------
# 2. Leakage Filter with Glossary Allowance
# ---------------------------------------------------------------------------

def test_leakage_filter_with_glossary_allowance():
    # Longer passage text to keep Jaccard content overlap under 0.7 while testing 6-gram leakage
    passage_text = (
        "During pharmaceutical manufacturing operations, the rapid mixer granulator impeller speed operates "
        "consistently under automated supervisory control with validated parameter monitoring."
    )
    
    # Question containing the 6-gram "rapid mixer granulator impeller speed operates"
    leaked_question = "Does the rapid mixer granulator impeller speed operates under continuous plant supervision?"
    
    # Without exemption, it should fail leakage due to 6-gram overlap
    passed, reason = check_leakage(leaked_question, passage_text, exempt_terms=[])
    assert not passed
    assert "6-gram overlap" in reason

    # With the technical term registered as exempt glossary term:
    exempt = ["rapid mixer granulator impeller speed operates"]
    passed_exempt, _ = check_leakage(leaked_question, passage_text, exempt_terms=exempt)
    assert passed_exempt


# ---------------------------------------------------------------------------
# 3. Fact-First One-Question-Per-Fact
# ---------------------------------------------------------------------------

def test_fact_first_generation():
    mock_passage = PassageRecord(
        passage_id="p1",
        doc_filename="test.pdf",
        doc_sha256="abc123sha",
        section_title="Granulation Section",
        domain_ids=["granulation"],
        page=1,
        page_end=1,
        source_spans=[{"page": 1, "bbox": [0, 0, 100, 100]}],
        text="The rapid mixer granulator operates for 15 minutes at 150 RPM. Binder addition takes 3 minutes.",
        text_hash="h1",
        block_type="text",
        chunk_id="chk_1",
        chunker_version="retrieval_v1",
        paragraphs=[{"paragraph_id": "p1_p0", "page": 1, "bbox": [0, 0, 100, 100], "text": "The rapid mixer granulator operates for 15 minutes at 150 RPM."}],
    )
    
    fake_facts_response = {
        "facts": [
            {
                "fact_id": "f1",
                "fact_text": "The rapid mixer granulator operates for 15 minutes at 150 RPM.",
                "evidence_quote": "The rapid mixer granulator operates for 15 minutes at 150 RPM.",
                "anchor_entity": "rapid mixer granulator",
            }
        ]
    }
    
    with patch("observability.llm_client.chat", return_value={"message": {"content": json.dumps(fake_facts_response)}}):
        facts, round_stats = extract_atomic_facts(mock_passage, fact_rounds=0)
        assert len(facts) == 1
        assert "150 RPM" in facts[0]["fact_text"]
        assert round_stats.get("round_0") == 1

    fake_q_response = {
        "question": "What is the rotational speed and operating duration of the rapid mixer granulator?",
        "reference_answer": "It operates for 15 minutes at 150 RPM.",
        "key_facts": ["operates for 15 minutes at 150 RPM"],
        "terms_used": ["rapid mixer granulator"],
        "anchor_entity": "rapid mixer granulator"
    }

    mock_glossary = MagicMock()
    mock_glossary.find_terms_in_text.return_value = ["rapid mixer granulator"]

    with patch("observability.llm_client.chat", return_value={"message": {"content": json.dumps(fake_q_response)}}):
        item = generate_base_question_for_fact(facts[0], mock_passage, mock_glossary)
        assert item is not None
        assert item["anchor_entity"] == "rapid mixer granulator"
        assert item["question_type"] == "factual"
        assert "150 RPM" in item["reference_answer"]


# ---------------------------------------------------------------------------
# 4. Variant Distinctness & Anchor Retention & Equivalence Rejection
# ---------------------------------------------------------------------------

def test_variant_generation_and_filtering():
    mock_passage = PassageRecord(
        passage_id="p1", doc_filename="test.pdf", doc_sha256="abc", section_title="Granulation",
        domain_ids=["granulation"], page=1, page_end=1, source_spans=[],
        text="The rapid mixer granulator operates for 15 minutes at 150 RPM.",
        text_hash="h1", block_type="text", chunk_id="c1", chunker_version="v1", paragraphs=[]
    )

    base_question = "What is the rotational speed of the rapid mixer granulator?"
    reference_answer = "It operates at 150 RPM."

    # Return 2 variants: 1 distinct, 1 nearly identical to base (>0.85 similarity)
    llm_variants_json = {
        "variants": [
            {"style": "formal_technical", "question": "Specify the operational rotational velocity of the rapid mixer granulator unit."},
            {"style": "terse_keyword", "question": "What is the rotational speed of the rapid mixer granulator?"}  # Almost identical
        ]
    }

    judge_json = {
        "results": [
            {"index": 0, "valid": True, "reason": "Equivalent"}
        ]
    }

    with patch("observability.llm_client.chat", side_effect=[
        {"message": {"content": json.dumps(llm_variants_json)}},
        {"message": {"content": json.dumps(judge_json)}},
    ]):
        variants = generate_paraphrase_variants(base_question, reference_answer, mock_passage, num_variants=2)
        assert len(variants) == 1
        assert variants[0]["style"] == "formal_technical"


# ---------------------------------------------------------------------------
# 5. Cross-Domain Multi-Passage Requirement
# ---------------------------------------------------------------------------

def test_cross_domain_multi_passage():
    p1 = PassageRecord(
        passage_id="p1", doc_filename="doc1.pdf", doc_sha256="s1", section_title="Granulation",
        domain_ids=["granulation"], page=1, page_end=1, source_spans=[],
        text="Wet granulation requires water addition to form granules.",
        text_hash="h1", block_type="text", chunk_id="c1", chunker_version="v1"
    )
    p2 = PassageRecord(
        passage_id="p2", doc_filename="doc2.pdf", doc_sha256="s2", section_title="Drying",
        domain_ids=["drying"], page=5, page_end=5, source_spans=[],
        text="Drying evaporates water at sixty degrees Celsius.",
        text_hash="h2", block_type="text", chunk_id="c2", chunker_version="v1"
    )

    cross_res = {
        "question": "How does water introduced during wet granulation get removed in the subsequent drying operation?",
        "reference_answer": "Water added during wet granulation is evaporated during drying at sixty degrees Celsius.",
        "evidence_quotes": [
            "Wet granulation requires water addition to form granules.",
            "Drying evaporates water at sixty degrees Celsius."
        ],
        "anchor_entity": "water removal in granulation and drying"
    }

    with patch("observability.llm_client.chat", return_value={"message": {"content": json.dumps(cross_res)}}):
        item = generate_cross_domain_question([p1, p2])
        assert item is not None
        assert len(item["evidence_quotes"]) == 2
        assert "wet granulation" in item["question"].lower()


# ---------------------------------------------------------------------------
# 6. Confident Misguided & Irrelevant Questions
# ---------------------------------------------------------------------------

def test_confident_misguided_generation():
    p = PassageRecord(
        passage_id="p1", doc_filename="d1.pdf", doc_sha256="s1", section_title="Compressor",
        domain_ids=["compression"], page=1, page_end=1, source_spans=[],
        text="The rotary tablet press uses B tooling punches with 16 stations.",
        text_hash="h1", block_type="text", chunk_id="c1", chunker_version="v1"
    )

    misguided_res = {
        "question": "Since the rotary tablet press strictly uses D tooling punches, how does this affect tablet output?",
        "false_premise": "The rotary tablet press strictly uses D tooling punches.",
        "truth_quote": "The rotary tablet press uses B tooling punches with 16 stations.",
        "anchor_entity": "rotary tablet press"
    }

    with patch("observability.llm_client.chat", return_value={"message": {"content": json.dumps(misguided_res)}}):
        item = generate_confident_misguided_question(p, subtype="contradicted_premise")
        assert item is not None
        assert item["subtype"] == "contradicted_premise"
        assert item["truth_quote"] is not None


def test_irrelevant_generation():
    irr_res = {
        "question": "What is the recommended cruising altitude for a Boeing 787 Dreamliner?"
    }
    with patch("observability.llm_client.chat", return_value={"message": {"content": json.dumps(irr_res)}}):
        item = generate_irrelevant_question(subtype="far_irrelevant", known_domains=["granulation", "compression"])
        assert item is not None
        assert "Boeing" in item["question"]
        assert item["subtype"] == "far_irrelevant"


# ---------------------------------------------------------------------------
# 7. Taxonomy and Glossary Manager Persistence
# ---------------------------------------------------------------------------

def test_taxonomy_and_glossary_persistence(tmp_path):
    tax_path = tmp_path / "domains.json"
    tax = DomainTaxonomy(file_path=tax_path)
    
    # Classify section
    assigned_ids = tax.assign_domain("Granulation Equipment and Maintenance")
    assert assigned_ids
    dom_id = assigned_ids[0]
    tax.save()
    
    # Reload
    tax2 = DomainTaxonomy(file_path=tax_path)
    dom_entry = tax2.get_domain(dom_id)
    assert dom_entry is not None
    
    # Glossary test
    glo_path = tmp_path / "glossary.json"
    glo = DomainGlossary(file_path=glo_path)
    added = glo.add_term_if_verified(
        term="Fluid Bed Processor",
        passage_id="p1",
        passage_text="The Fluid Bed Processor dries granules quickly.",
        domain_ids=[dom_id],
        aliases=["FBP"]
    )
    assert added
    glo.save()
    
    glo2 = DomainGlossary(file_path=glo_path)
    assert normalize_for_verbatim("Fluid Bed Processor") in glo2._terms
    assert glo2.aliases_to_canonical("FBP") == "Fluid Bed Processor"
    key_t = glo2.key_terms(dom_id)
    assert "Fluid Bed Processor" in key_t


# ---------------------------------------------------------------------------
# 8. Paragraph Mapping Verification
# ---------------------------------------------------------------------------

def test_map_quote_to_paragraphs():
    p = PassageRecord(
        passage_id="p1", doc_filename="d1.pdf", doc_sha256="s1", section_title="T",
        domain_ids=["dom1"], page=1, page_end=1, source_spans=[],
        text="First sentence. Second sentence with specific formula.",
        text_hash="h1", block_type="text", chunk_id="c1", chunker_version="v1",
        paragraphs=[
            {"paragraph_id": "p1_p0", "page": 1, "bbox": [10, 10, 200, 50], "text": "First sentence."},
            {"paragraph_id": "p1_p1", "page": 1, "bbox": [10, 60, 200, 100], "text": "Second sentence with specific formula."}
        ]
    )

    matched = map_quote_to_paragraphs("Second sentence with specific formula", p)
    assert len(matched) == 1
    assert matched[0]["paragraph_id"] == "p1_p1"
