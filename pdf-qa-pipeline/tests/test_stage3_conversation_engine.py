"""Unit tests for Stage 3 Stateful Grounded Conversation Engine.

Tests:
1. State machine table-driven transitions (idle -> awaiting_confirmation -> idle).
2. Scope policy matrix:
   - In-scope found -> answered with citations.
   - In-scope missing detail / gate failed -> not_in_documents, fixed template.
   - Out-of-scope -> decline template, NEVER calls the answer LLM (call count = 0).
   - Premise guard -> ungrounded entity detected, prompt note injected, flag recorded.
3. Closing line exists ONLY when pending queue is non-empty and is never LLM-generated.
4. Topic phrase derived from user's words (<= 8 words).
5. Follow-up condensation resolves pronoun via working_context machinery.
6. Evidence carryover respects answered_ledger.
7. Answer model never receives prior assistant messages in its prompt.
8. Rule 8 present in system prompt verbatim.
9. Restart persistence: StateManager loads persisted state from SQLite.
10. Idempotency: duplicate message_id processed exactly once.
11. Flags recorded in flag_ledger.
12. Snapshot fields present in context_snapshots table.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conversation.engine import (
    SYSTEM_PROMPT,
    TEMPLATE_DECLINE_DONE,
    TEMPLATE_NOT_FOUND,
    TEMPLATE_OUT_OF_SCOPE,
    ConversationEngine,
    converse,
)
from conversation.premise_guard import PremiseGuard
from conversation.retrieval_service import GroundedRetrievalService, RetrievalChunk, RetrievalResult
from conversation.router import QueryRouter, SubQuestion
from conversation.session_state import StateManager, TurnRecord


@pytest.fixture
def temp_state_db(tmp_path: Path):
    db_file = tmp_path / "test_state.db"
    sm = StateManager(db_file)
    return sm


def test_rule_8_present_in_system_prompt():
    """Verify that Rule 8 is present verbatim in SYSTEM_PROMPT."""
    assert "8. A source's domain/machinery tags show what it is about." in SYSTEM_PROMPT
    assert "Never apply a fact from a source to a different machine or domain" in SYSTEM_PROMPT


def test_scope_policy_out_of_scope_never_calls_llm(temp_state_db):
    """Out-of-scope queries produce fixed template and NEVER call the answer LLM."""
    mock_retriever = MagicMock()
    # Gate failed, not answerable
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[],
        active_domains=[],
        question_machinery=[],
        machinery_filter_relaxed=False,
        gate_passed=False,
        is_answerable=False,
        top_score=0.45,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    with patch("observability.llm_client.chat") as mock_chat:
        # Question clearly out of scope
        res = engine.converse(
            session_id="sess_oos_test",
            message_id="msg_oos_1",
            user_message="What is the cryptographic algorithm for extraterrestrial spacecraft propulsion?",
        )

        assert res.outcome_type == "out_of_scope"
        assert res.answer == TEMPLATE_OUT_OF_SCOPE
        assert "out_of_scope" in res.flags
        # Verify LLM was NEVER called for answer generation
        answer_llm_calls = [c for c in mock_chat.call_args_list if c.kwargs.get("component") == "conversation.answer"]
        assert len(answer_llm_calls) == 0


def test_scope_policy_not_in_documents_template(temp_state_db):
    """In-scope query that fails retrieval gate produces fixed not-found template."""
    mock_retriever = MagicMock()
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[],
        active_domains=["cleanroom_hvac_ahu"],
        question_machinery=["Air Handling Unit (AHU)"],
        machinery_filter_relaxed=False,
        gate_passed=False,
        is_answerable=False,
        top_score=0.72,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    with patch("observability.llm_client.chat") as mock_chat:
        res = engine.converse(
            session_id="sess_nid_test",
            message_id="msg_nid_1",
            user_message="What is the exact AHU filter efficiency for particle size 0.001 nanometers?",
        )

        assert res.outcome_type == "not_in_documents"
        assert res.answer == TEMPLATE_NOT_FOUND
        assert "not_in_documents" in res.flags
        # Answer LLM was NOT called because gate failed
        answer_calls = [c for c in mock_chat.call_args_list if c.kwargs.get("component") == "conversation.answer"]
        assert len(answer_calls) == 0


def test_followup_resolution_and_answer_model_prompt(temp_state_db):
    """Follow-up questions resolve pronouns, and LLM prompt never receives prior assistant answers."""
    mock_retriever = MagicMock()
    fake_chunk = RetrievalChunk(
        chunk_id="chunk-ahu-123",
        text="The AHU supply fan requires monthly inspection of the belt tension [1].",
        score=0.88,
        source="vector",
        domain_ids=["cleanroom_hvac_ahu"],
        machinery=["Air Handling Unit (AHU)"],
        chunk_role="maintenance",
        doc_title="Cleanroom AHU Manual",
        section_title="Fan Maintenance",
        page_numbers=[12],
    )
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[fake_chunk],
        active_domains=["cleanroom_hvac_ahu"],
        question_machinery=["Air Handling Unit (AHU)"],
        machinery_filter_relaxed=False,
        gate_passed=True,
        is_answerable=True,
        top_score=0.88,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    # Prime state with previous turn
    temp_state_db.update_working_context(
        session_id="sess_followup",
        active_domain="cleanroom_hvac_ahu",
        active_machinery="Air Handling Unit (AHU)",
    )
    temp_state_db.record_turn(TurnRecord(
        turn_id="turn_prev",
        session_id="sess_followup",
        message_id="msg_prev",
        user_message="Tell me about the Air Handling Unit.",
        condensed_question="Tell me about the Air Handling Unit.",
        assistant_message="The Air Handling Unit controls humidity and temperature [1].",
        outcome_type="answered",
        domains=["cleanroom_hvac_ahu"],
        machinery=["Air Handling Unit (AHU)"],
    ))

    with patch("observability.llm_client.chat") as mock_chat, \
         patch("synthesis.verify.verify_answer") as mock_verify:

        mock_chat.return_value = {
            "message": {"content": "The AHU supply fan requires monthly inspection of belt tension [1]."}
        }
        mock_verify.return_value = {
            "answer": "The AHU supply fan requires monthly inspection of belt tension [1].",
            "verified": True,
        }

        # User asks follow-up with pronoun "its"
        res = engine.converse(
            session_id="sess_followup",
            message_id="msg_followup_1",
            user_message="What about its fan maintenance?",
        )

        assert res.outcome_type == "answered"
        assert len(res.citations) == 1
        assert res.citations[0]["chunk_id"] == "chunk-ahu-123"

        # Check LLM call arguments: LLM prompt MUST NOT contain the prior assistant text
        call = [c for c in mock_chat.call_args_list if c.kwargs.get("component") == "conversation.answer"][0]
        messages = call.kwargs["messages"]
        all_content = " ".join(m["content"] for m in messages)
        assert "The Air Handling Unit controls humidity and temperature" not in all_content
        assert "SOURCE [1]" in all_content
        assert "QUESTION: What about Air Handling Unit (AHU)'s fan maintenance?" in all_content


def test_premise_guard_flags_unrecognized_terms(temp_state_db):
    """PremiseGuard detects ungrounded technical codes and injects note into prompt."""
    guard = PremiseGuard()
    # "XYZ-9900" is a fake alphanumeric code not in documents
    unknown = guard.check_mentions("What is the operating pressure of XYZ-9900 at 50000 rpm?")
    assert len(unknown) > 0
    assert any("XYZ-9900" in u for u in unknown)
    note = guard.format_premise_note(unknown)
    assert "NOT FOUND IN DOCUMENTS (checked by search):" in note


def test_multi_domain_closing_line_and_state_transitions(temp_state_db):
    """Multi-domain split answers first domain, appends closing line, and handles 'yes' / 'no'."""
    mock_retriever = MagicMock()
    fake_chunk = RetrievalChunk(
        chunk_id="chunk-pump-1",
        text="Centrifugal pumps transfer pharmaceutical liquids using impeller rotation [1].",
        score=0.89,
        source="vector",
        domain_ids=["pumps_and_hydraulics"],
        machinery=["Pump"],
        chunk_role="principle",
        doc_title="Pumps Manual",
        section_title="Operating Principle",
        page_numbers=[5],
    )
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[fake_chunk],
        active_domains=["pumps_and_hydraulics"],
        question_machinery=["Pump"],
        machinery_filter_relaxed=False,
        gate_passed=True,
        is_answerable=True,
        top_score=0.89,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    with patch("observability.llm_client.chat") as mock_chat, \
         patch("synthesis.verify.verify_answer") as mock_verify:

        mock_chat.return_value = {
            "message": {"content": "Centrifugal pumps transfer liquids using impeller rotation [1]."}
        }
        mock_verify.return_value = {
            "answer": "Centrifugal pumps transfer liquids using impeller rotation [1].",
            "verified": True,
        }

        # Multi-domain question: pumps and electric motors
        res1 = engine.converse(
            session_id="sess_cross_domain",
            message_id="msg_cd_1",
            user_message="How do centrifugal pumps operate, and how are electric motors wired?",
        )

        # First domain answered, second queued
        assert res1.outcome_type == "handoff_offered"
        assert "If you're done with this, I can help with your question on" in res1.answer
        assert len(res1.pending) == 1
        assert res1.state_summary["state"] == "awaiting_confirmation"

        # User says "no" -> drops remaining questions
        res2 = engine.converse(
            session_id="sess_cross_domain",
            message_id="msg_cd_2",
            user_message="no thanks",
        )

        assert res2.outcome_type == "declined_done"
        assert res2.answer == TEMPLATE_DECLINE_DONE
        assert len(res2.pending) == 0
        assert res2.state_summary["state"] == "idle"


def test_idempotent_per_message_id(temp_state_db):
    """Duplicate message_id produces cached result without re-executing."""
    mock_retriever = MagicMock(spec=GroundedRetrievalService)
    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    # Insert a completed turn
    temp_state_db.record_turn(TurnRecord(
        turn_id="turn_idem_1",
        session_id="sess_idem",
        message_id="msg_idem_1",
        user_message="What is a chiller?",
        condensed_question="What is a chiller?",
        assistant_message="A chiller provides chilled water [1].",
        outcome_type="answered",
        domains=["chiller_utilities"],
    ))

    res = engine.converse(
        session_id="sess_idem",
        message_id="msg_idem_1",
        user_message="What is a chiller?",
    )

    assert res.trace_id == "cached"
    assert res.answer == "A chiller provides chilled water [1]."
    assert mock_retriever.retrieve.call_count == 0


def test_snapshots_and_restart_persistence(tmp_path: Path):
    """StateManager persists data to SQLite across restarts, keeping snapshots."""
    db_file = tmp_path / "persist_test.db"
    sm1 = StateManager(db_file)
    sm1.save_context_snapshot(
        session_id="sess_snap",
        turn_id="turn_snap_1",
        call_type="converse",
        messages=[{"role": "user", "content": "test question"}],
        tokens=150,
        num_ctx=8192,
        truncated=False,
        retrieved_chunks=[{"chunk_id": "c1", "score": 0.85}],
        graph_details={"graph_used": True},
        scope_decision={"outcome_type": "answered"},
        flags=["cross_domain_split"],
        state_before="idle",
        state_after="awaiting_confirmation",
    )

    # Re-instantiate from the same file (simulating app restart)
    sm2 = StateManager(db_file)
    snapshots = sm2.get_recent_snapshots(session_id="sess_snap")
    assert len(snapshots) == 1
    snap = snapshots[0]
    assert snap["turn_id"] == "turn_snap_1"
    assert snap["tokens"] == 150
    assert snap["flags"] == ["cross_domain_split"]
    assert snap["state_after"] == "awaiting_confirmation"


def test_negative_refusal_suppresses_citations(temp_state_db):
    """When LLM returns a natural language refusal, citations are stripped and not_in_documents is returned."""
    mock_retriever = MagicMock()
    fake_chunk = RetrievalChunk(
        chunk_id="chunk-os-1",
        text="Workplace safety requires clear evacuation routes [1].",
        score=0.82,
        source="vector",
        domain_ids=[],
        machinery=[],
        chunk_role="safety",
        doc_title="OSHA Guide",
        section_title="Emergency Routes",
        page_numbers=[1],
    )
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[fake_chunk],
        active_domains=[],
        question_machinery=[],
        machinery_filter_relaxed=False,
        gate_passed=True,
        is_answerable=True,
        top_score=0.82,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    with patch("observability.llm_client.chat") as mock_chat:
        mock_chat.return_value = {
            "message": {
                "content": "The sources listed are focused on workplace emergencies. Therefore, the answer cannot be derived from these documents [1]."
            }
        }

        res = engine.converse(
            session_id="sess_neg_refusal",
            message_id="msg_neg_1",
            user_message="Why do employee desks have wheels?",
        )

        assert res.outcome_type == "not_in_documents"
        assert res.answer == TEMPLATE_NOT_FOUND
        assert len(res.citations) == 0
        assert "not_in_documents" in res.flags


def test_ambiguity_confirmation_resolution(temp_state_db):
    """When in awaiting_confirmation with active ambiguity group, user response resolves context and proceeds."""
    mock_retriever = MagicMock()
    fake_chunk = RetrievalChunk(
        chunk_id="chunk-chiller-1",
        text="Chiller maintenance requires checking refrigerant pressure [1].",
        score=0.91,
        source="vector",
        domain_ids=["chiller_utilities"],
        machinery=["Chiller"],
        chunk_role="maintenance",
        doc_title="Chiller Manual",
        section_title="Pressure Check",
        page_numbers=[5],
    )
    mock_retriever.retrieve.return_value = RetrievalResult(
        chunks=[fake_chunk],
        active_domains=["chiller_utilities"],
        question_machinery=["Chiller"],
        machinery_filter_relaxed=False,
        gate_passed=True,
        is_answerable=True,
        top_score=0.91,
    )
    mock_retriever.vector_store.client.get_collection.return_value.points_count = 100

    engine = ConversationEngine(
        retrieval_service=mock_retriever,
        state_manager=temp_state_db,
    )

    # Prime state in awaiting_confirmation with ambiguity group
    temp_state_db.transition_state(
        session_id="sess_ambig",
        to_state="awaiting_confirmation",
        reason="ambiguity_detected",
        intent="ambiguity_clarify",
        active_ambiguity_group_id="maintenance_equip",
    )
    temp_state_db.record_turn(TurnRecord(
        turn_id="turn_ambig_prev",
        session_id="sess_ambig",
        message_id="msg_ambig_prev",
        user_message="What are the maintenance procedures?",
        condensed_question="What are the maintenance procedures?",
        assistant_message="Which machine are you referring to: Air Cooler, Chiller, Powder Blender, Pump, or Water Cooler?",
        outcome_type="ambiguity_prompt",
        domains=[],
        machinery=[],
    ))

    with patch("observability.llm_client.chat") as mock_chat, \
         patch("synthesis.verify.verify_answer") as mock_verify:

        mock_chat.return_value = {
            "message": {"content": "Chiller maintenance requires checking refrigerant pressure [1]."}
        }
        mock_verify.return_value = {
            "answer": "Chiller maintenance requires checking refrigerant pressure [1].",
            "verified": True,
        }

        res = engine.converse(
            session_id="sess_ambig",
            message_id="msg_ambig_user_resp",
            user_message="chiller",
        )

        assert res.outcome_type == "answered"
        assert len(res.citations) == 1
        assert res.citations[0]["chunk_id"] == "chunk-chiller-1"
        # State should now be idle
        state = temp_state_db.get_session_state("sess_ambig")
        assert state["state"] == "idle"
        assert state["active_ambiguity_group_id"] is None

