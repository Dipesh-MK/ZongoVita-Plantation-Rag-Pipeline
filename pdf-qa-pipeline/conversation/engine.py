"""Stateful Grounded Conversation Engine.

Implements converse() with:
- Deterministic scope policy and premise guard.
- One-domain-at-a-time execution with closing line offers.
- Strict grounding on chunk text only (graph/glossary/memory are never evidence).
- Verification and numeric check post-processing.
- Idempotency per message_id, per-session locking, and context snapshots.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from config.settings import (
    DEFAULT_MAX_ANSWER_WORDS,
    DEFAULT_NUM_CTX,
    DEFAULT_PENDING_POLICY,
    EVIDENCE_CARRYOVER,
)
from conversation.premise_guard import PremiseGuard
from conversation.retrieval_service import GroundedRetrievalService, RetrievalResult, get_retrieval_service
from conversation.router import QueryRouter
from conversation.session_state import (
    PendingItem,
    StateManager,
    TurnRecord,
    get_state_manager,
)
from domains.taxonomy import get_domain_taxonomy
from domains.term_index import get_term_index
from observability import llm_client
from observability.logger import log_step, log_tool_call, trace_context
from synthesis.verify import verify_answer


logger = logging.getLogger("conversation.engine")

# Fixed code-generated templates (NEVER LLM generated)
TEMPLATE_NOT_FOUND = "I couldn't find this in the uploaded documents."
TEMPLATE_OUT_OF_SCOPE = "That's outside the uploaded documents, so I can't answer it here."
TEMPLATE_NOTHING_INDEXED = "No documents have been ingested yet."
TEMPLATE_DECLINE_DONE = "Understood, I've dropped the remaining question(s)."

# Verbatim system prompt specified in Rule 3.5
SYSTEM_PROMPT = """You answer questions using ONLY the numbered SOURCES provided.
1. Every sentence must be supported by at least one source and end with its marker(s), e.g. [1] or [1][3].
2. Use no outside knowledge. Add no general advice, examples, background, definitions or caveats that are not in the sources.
3. If the sources answer only part of the question, answer that part, then state in ONE sentence what the documents do not specify. If they do not answer at all, reply exactly: NOT_FOUND
4. If the question assumes something the sources contradict or do not state, say what the sources actually say about it (cited) and do not adopt the assumption. If it relies on a term or number listed under "NOT FOUND IN DOCUMENTS", say the documents do not mention it and do not adopt it.
5. Graph hints show how sources relate; a claim is supported ONLY by source text.
6. Do not greet, restate the question, summarize, offer help or ask questions.
7. Never invent numbers, units, names or standards.
8. A source's domain/machinery tags show what it is about. Never apply a fact from a source to a different machine or domain than the one that source is tagged with."""

FILLER_PHRASES = [
    re.compile(r"^(?:sure|certainly|absolutely|of course)[,!.\s]+", re.IGNORECASE),
    re.compile(r"^(?:based on the (?:provided )?documents?|according to the (?:provided )?sources?)[,!.\s]+", re.IGNORECASE),
    re.compile(r"(?:hope this helps|let me know if you need anything else|feel free to ask)[.!]*$", re.IGNORECASE),
    re.compile(r"^(?:as an ai|as an assistant)[,!.\s]+", re.IGNORECASE),
]

NEGATIVE_REFUSAL_RE = re.compile(
    r"(?:"
    r"cannot be derived from (?:these|the) (?:documents|sources)|"
    r"not related to the question|"
    r"(?:sources|documents|provided text) (?:do not|does not|cannot) (?:discuss|mention|contain|provide|address)|"
    r"not mentioned in (?:the|these) (?:documents|sources)|"
    r"not found in (?:the|these) (?:documents|sources)|"
    r"no information (?:is provided|found|available) in (?:the|these) (?:documents|sources)|"
    r"answer cannot be found|"
    r"neither of the sources|"
    r"none of the (?:sources|documents) (?:contain|mention|discuss)|"
    r"unable to answer (?:based on|from) (?:the|these) (?:sources|documents)"
    r")",
    re.IGNORECASE,
)


from dataclasses import asdict, dataclass, field


@dataclass
class Citation:
    chunk_id: str
    doc_title: str
    section_title: str
    page_numbers: list[int]
    text_snippet: str
    source_index: int


@dataclass
class ConverseResult:
    answer: str
    outcome_type: str
    citations: list[dict[str, Any]]
    retrieved: list[dict[str, Any]]
    domains_answered: list[str]
    pending: list[dict[str, Any]]
    flags: list[str]
    state_summary: dict[str, Any]
    trace_id: str
    timings: dict[str, float]
    sentence_verdicts: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_session_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _get_session_lock(session_id: str) -> threading.Lock:
    with _locks_guard:
        if session_id not in _session_locks:
            _session_locks[session_id] = threading.Lock()
        return _session_locks[session_id]


class ConversationEngine:
    """End-to-end stateful grounded conversation engine."""

    def __init__(
        self,
        retrieval_service: Optional[GroundedRetrievalService] = None,
        state_manager: Optional[StateManager] = None,
        num_ctx: int = DEFAULT_NUM_CTX,
        max_answer_words: int = DEFAULT_MAX_ANSWER_WORDS,
    ):
        self.retrieval_service = retrieval_service or get_retrieval_service()
        self.state_manager = state_manager or get_state_manager()
        self.router = QueryRouter()
        self.premise_guard = PremiseGuard()
        self.taxonomy = get_domain_taxonomy()
        self.term_index = get_term_index()
        self.num_ctx = num_ctx
        self.max_answer_words = max_answer_words

    def _clean_filler(self, text: str) -> tuple[str, bool]:
        cleaned = text.strip()
        changed = False
        for pat in FILLER_PHRASES:
            new_text = pat.sub("", cleaned).strip()
            if new_text != cleaned:
                cleaned = new_text
                changed = True
        return cleaned, changed

    def _check_numbers_in_chunks(self, text: str, chunk_texts: list[str]) -> bool:
        """Returns False if answer introduces numbers not found in chunk texts."""
        numbers_in_answer = re.findall(r"\b\d+(?:\.\d+)?\b", text)
        if not numbers_in_answer:
            return True
        all_chunks = " ".join(chunk_texts)
        for num in numbers_in_answer:
            if num not in all_chunks:
                return False
        return True

    def converse(
        self,
        session_id: str,
        message_id: str,
        user_message: str,
        *,
        graph_enabled: Optional[bool] = None,
        step_callback: Optional[Callable[[str], None]] = None,
        user_roles: Optional[Sequence[str]] = None,
        user_role: Optional[str] = None,
    ) -> ConverseResult:
        effective_roles = list(user_roles) if user_roles else ([user_role] if user_role else None)
        lock = _get_session_lock(session_id)
        with lock:
            if step_callback:
                step_callback("Analyzing question & conversation context...")
            start_total = time.perf_counter()
            timings: dict[str, float] = {}

            # 1. Idempotency check per message_id
            existing_turn = self.state_manager.get_turn_by_message_id(message_id)
            if existing_turn:
                logger.info("Returning cached turn for message_id=%s", message_id)
                session_state = self.state_manager.get_session_state(session_id)
                pending = [asdict(p) for p in self.state_manager.get_pending_queue(session_id)]
                return ConverseResult(
                    answer=existing_turn.assistant_message,
                    outcome_type=existing_turn.outcome_type,
                    citations=[],
                    retrieved=[],
                    domains_answered=existing_turn.domains,
                    pending=pending,
                    flags=[],
                    state_summary=session_state,
                    trace_id="cached",
                    timings={"cached": 0.0},
                )

            with trace_context(
                component="conversation.engine",
                step_name="converse",
                input_payload={"session_id": session_id, "message_id": message_id, "user_message": user_message},
                log_root_step=True,
            ) as trace_id:
                turn_id = str(uuid.uuid4())
                flags: list[str] = []
                cur_state_data = self.state_manager.get_session_state(session_id)
                cur_state = cur_state_data["state"]

                # 2. Check state machine: awaiting_confirmation handling
                if cur_state == "awaiting_confirmation":
                    # Check if responding to an ambiguous machinery prompt
                    if cur_state_data.get("active_ambiguity_group_id"):
                        recent_turns = self.state_manager.get_recent_turns(session_id, limit=2)
                        trimmed_user = user_message.strip()
                        if recent_turns and len(trimmed_user.split()) <= 6 and not any(w in trimmed_user.lower() for w in ("cancel", "stop", "nevermind", "quit")):
                            prev_q = recent_turns[0].condensed_question or recent_turns[0].user_message
                            merged_q = f"{prev_q} regarding {trimmed_user}"
                            logger.info("Resolved ambiguity question: %s", merged_q)
                            self.state_manager.transition_state(
                                session_id=session_id,
                                to_state="idle",
                                reason="ambiguity_resolved",
                                intent="ambiguity_choice",
                                turn_id=turn_id,
                                trace_id=trace_id,
                            )
                            return self._process_subquestion(
                                session_id=session_id,
                                turn_id=turn_id,
                                message_id=message_id,
                                user_message=user_message,
                                sub_q_text=merged_q,
                                domain_id=None,
                                bridge_terms=[],
                                graph_enabled=graph_enabled,
                                trace_id=trace_id,
                                start_total=start_total,
                                from_state="idle",
                                timings_accum=timings,
                                flags_accum=flags,
                                step_callback=step_callback,
                                user_roles=effective_roles,
                            )

                    intent = self.router.classify_confirmation_intent(user_message)
                    logger.info("Awaiting confirmation intent classified: %s", intent)

                    if intent == "continue":
                        next_item = self.state_manager.pop_next_pending(session_id)
                        if not next_item:
                            self.state_manager.transition_state(
                                session_id=session_id,
                                to_state="idle",
                                reason="queue_empty",
                                intent="continue",
                                turn_id=turn_id,
                                trace_id=trace_id,
                            )
                            # Fall through to process as regular message
                        else:
                            # Process the popped sub-question!
                            return self._process_subquestion(
                                session_id=session_id,
                                turn_id=turn_id,
                                message_id=message_id,
                                user_message=user_message,
                                sub_q_text=next_item.sub_question,
                                domain_id=next_item.domain_id,
                                bridge_terms=next_item.bridge_terms,
                                graph_enabled=graph_enabled,
                                trace_id=trace_id,
                                start_total=start_total,
                                from_state="awaiting_confirmation",
                                is_popped_continue=True,
                                user_roles=effective_roles,
                            )

                    elif intent == "decline_done":
                        self.state_manager.clear_pending_queue(session_id)
                        self.state_manager.transition_state(
                            session_id=session_id,
                            to_state="idle",
                            reason="user_declined",
                            intent="decline_done",
                            turn_id=turn_id,
                            trace_id=trace_id,
                        )
                        turn_rec = TurnRecord(
                            turn_id=turn_id,
                            session_id=session_id,
                            message_id=message_id,
                            user_message=user_message,
                            condensed_question=user_message,
                            assistant_message=TEMPLATE_DECLINE_DONE,
                            outcome_type="declined_done",
                        )
                        self.state_manager.record_turn(turn_rec)
                        elapsed_total = (time.perf_counter() - start_total) * 1000.0
                        return ConverseResult(
                            answer=TEMPLATE_DECLINE_DONE,
                            outcome_type="declined_done",
                            citations=[],
                            retrieved=[],
                            domains_answered=[],
                            pending=[],
                            flags=[],
                            state_summary=self.state_manager.get_session_state(session_id),
                            trace_id=trace_id,
                            timings={"total_ms": elapsed_total},
                        )

                    elif intent == "clarification":
                        pending_items = self.state_manager.get_pending_queue(session_id)
                        topic = pending_items[0].topic_phrase if pending_items else "the remaining topic"
                        clarify_answer = f"The next question in the queue is regarding {topic}. Would you like me to answer that now?"
                        turn_rec = TurnRecord(
                            turn_id=turn_id,
                            session_id=session_id,
                            message_id=message_id,
                            user_message=user_message,
                            condensed_question=user_message,
                            assistant_message=clarify_answer,
                            outcome_type="handoff_offered",
                        )
                        self.state_manager.record_turn(turn_rec)
                        elapsed_total = (time.perf_counter() - start_total) * 1000.0
                        return ConverseResult(
                            answer=clarify_answer,
                            outcome_type="handoff_offered",
                            citations=[],
                            retrieved=[],
                            domains_answered=[],
                            pending=[asdict(p) for p in pending_items],
                            flags=[],
                            state_summary=self.state_manager.get_session_state(session_id),
                            trace_id=trace_id,
                            timings={"total_ms": elapsed_total},
                        )

                    else:
                        # new_question: handle pending_policy
                        pending_policy = DEFAULT_PENDING_POLICY
                        if pending_policy == "replace":
                            self.state_manager.clear_pending_queue(session_id)
                        self.state_manager.transition_state(
                            session_id=session_id,
                            to_state="idle",
                            reason="new_question_received",
                            intent="new_question",
                            turn_id=turn_id,
                            trace_id=trace_id,
                        )

                # Check for meta / capability questions before dense retrieval
                if self.router.is_capability_query(user_message):
                    return self._generate_capability_response(
                        session_id=session_id,
                        turn_id=turn_id,
                        message_id=message_id,
                        user_message=user_message,
                        user_roles=effective_roles,
                        trace_id=trace_id,
                        start_total=start_total,
                        step_callback=step_callback,
                    )

                # 3. Memory packet & Condensation
                t0 = time.perf_counter()
                mem_packet = self.state_manager.get_memory_packet(session_id)
                condensed_question, is_followup = self.router.condense_followup(
                    user_message=user_message,
                    working_context=mem_packet.working_context,
                    recent_turns=mem_packet.recent_turns,
                )
                timings["condense_ms"] = (time.perf_counter() - t0) * 1000.0

                # 4. Decomposition & Domain Detection
                t0 = time.perf_counter()
                decomp = self.router.decompose(
                    question=condensed_question,
                    scope_summary=mem_packet.scope_summary,
                    session_id=session_id,
                )
                timings["decompose_ms"] = (time.perf_counter() - t0) * 1000.0

                # If multi-domain split occurred
                if len(decomp.sub_questions) > 1:
                    flags.append("cross_domain_split")
                    # Queue remaining subquestions
                    rem_items: list[PendingItem] = []
                    for idx, sq in enumerate(decomp.sub_questions[1:]):
                        rem_items.append(
                            PendingItem(
                                domain_id=sq.domain_id,
                                sub_question=sq.sub_question,
                                topic_phrase=sq.topic_phrase,
                                original_question=user_message,
                                bridge_terms=sq.bridge_terms,
                                created_turn=turn_id,
                                queue_order=idx,
                            )
                        )
                    self.state_manager.set_pending_queue(session_id, rem_items)

                first_subq = decomp.sub_questions[0] if decomp.sub_questions else None
                first_domain = first_subq.domain_id if first_subq else None
                first_text = first_subq.sub_question if first_subq else condensed_question

                return self._process_subquestion(
                    session_id=session_id,
                    turn_id=turn_id,
                    message_id=message_id,
                    user_message=user_message,
                    sub_q_text=first_text,
                    domain_id=first_domain,
                    bridge_terms=[],
                    graph_enabled=graph_enabled,
                    trace_id=trace_id,
                    start_total=start_total,
                    from_state="idle",
                    decomp_out_of_scope=decomp.out_of_scope,
                    timings_accum=timings,
                    flags_accum=flags,
                    step_callback=step_callback,
                    user_roles=effective_roles,
                )

    def _process_subquestion(
        self,
        session_id: str,
        turn_id: str,
        message_id: str,
        user_message: str,
        sub_q_text: str,
        domain_id: Optional[str],
        bridge_terms: list[str],
        graph_enabled: Optional[bool],
        trace_id: str,
        start_total: float,
        from_state: str,
        decomp_out_of_scope: bool = False,
        is_popped_continue: bool = False,
        timings_accum: Optional[dict[str, float]] = None,
        flags_accum: Optional[list[str]] = None,
        step_callback: Optional[Callable[[str], None]] = None,
        user_roles: Optional[Sequence[str]] = None,
    ) -> ConverseResult:
        timings = dict(timings_accum or {})
        flags = list(flags_accum or [])

        # Evidence carryover: if validated follow-up, fetch candidate chunks from answered_ledger
        candidate_chunk_ids: list[str] = []
        if EVIDENCE_CARRYOVER and domain_id:
            candidate_chunk_ids = self.state_manager.get_answered_chunks_for_domain(
                session_id=session_id,
                domain=domain_id,
                limit=2,
            )

        # Retrieval invocation
        if step_callback:
            step_callback("Retrieving evidence from technical manuals...")
        t0 = time.perf_counter()
        ret_res: RetrievalResult = self.retrieval_service.retrieve(
            question=sub_q_text,
            active_domain=domain_id,
            graph_enabled=graph_enabled,
            session_id=session_id,
            trace_id=trace_id,
            user_roles=user_roles,
        )
        timings["retrieval_ms"] = (time.perf_counter() - t0) * 1000.0

        if ret_res.graph_used and step_callback:
            step_callback("Traversing Knowledge Graph relationships...")

        if ret_res.machinery_filter_relaxed:
            flags.append("machinery_filter_relaxed")
        if not ret_res.graph_used and ret_res.graph_reason != "disabled_by_config":
            flags.append("graph_unavailable")

        # Check Ambiguity Disambiguation
        if ret_res.needs_disambiguation and ret_res.disambiguation_options:
            flags.append("ambiguous_machinery")
            options_str = ", ".join(ret_res.disambiguation_options)
            disambig_answer = (
                f"Multiple machines have similar maintenance and safety procedures in the documents. "
                f"Which machine would you like to know about: {options_str}?"
            )
            self.state_manager.transition_state(
                session_id=session_id,
                to_state="awaiting_confirmation",
                reason="ambiguous_machinery",
                intent="disambiguate",
                turn_id=turn_id,
                trace_id=trace_id,
                active_ambiguity_group_id=ret_res.ambiguity_group_id,
                pending_clarification=disambig_answer,
            )
            turn_rec = TurnRecord(
                turn_id=turn_id,
                session_id=session_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                assistant_message=disambig_answer,
                outcome_type="partial",
            )
            self.state_manager.record_turn(turn_rec)
            self.state_manager.record_flags(session_id, turn_id, flags, "ambiguous machinery")
            elapsed_total = (time.perf_counter() - start_total) * 1000.0
            timings["total_ms"] = elapsed_total
            return ConverseResult(
                answer=disambig_answer,
                outcome_type="partial",
                citations=[],
                retrieved=[asdict(c) for c in ret_res.chunks],
                domains_answered=[],
                pending=[asdict(p) for p in self.state_manager.get_pending_queue(session_id)],
                flags=flags,
                state_summary=self.state_manager.get_session_state(session_id),
                trace_id=trace_id,
                timings=timings,
            )

        # SCOPE POLICY (Deterministic, in code before any answer generation)
        gate_passed = ret_res.gate_passed

        assigned = self.taxonomy.assign_domain(sub_q_text)
        assigned_list = assigned if isinstance(assigned, list) else [assigned]
        has_taxonomy_match = any(d and d != "unclassified" for d in assigned_list)

        matched_terms = [
            t for t in self.term_index.match_terms(sub_q_text)
            if any(did and did != "general" for did in t.get("domain_ids", []))
        ]

        has_retrieval_evidence = bool(ret_res.hits and any(float(h.get("score", 0.0)) >= 0.68 for h in ret_res.hits))

        term_domain_match = bool(
            domain_id
            or ret_res.active_domains
            or ret_res.question_machinery
            or matched_terms
            or has_taxonomy_match
            or has_retrieval_evidence
        )


        # Check if vector store has any documents ingested at all
        vstore = self.retrieval_service.vector_store
        try:
            coll_info = vstore.client.get_collection(vstore.collection_name)
            points_count = coll_info.points_count
        except Exception:
            points_count = 0

        if points_count == 0:
            answer = TEMPLATE_NOTHING_INDEXED
            outcome_type = "not_in_documents"
            flags.append("not_in_documents")
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
            )

        # OUT_OF_SCOPE: not gate_passed AND not term_domain_match
        if not gate_passed and not term_domain_match:
            answer = TEMPLATE_OUT_OF_SCOPE
            outcome_type = "out_of_scope"
            flags.append("out_of_scope")
            logger.info("Deterministic scope policy: OUT_OF_SCOPE. No LLM call.")
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
            )

        # NOT_IN_DOCUMENTS: term_domain_match but not gate_passed
        if not gate_passed:
            answer = TEMPLATE_NOT_FOUND
            outcome_type = "not_in_documents"
            flags.append("not_in_documents")
            logger.info("Deterministic scope policy: NOT_IN_DOCUMENTS. Gate failed (score=%.4f).", ret_res.top_score)
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
            )


        # ANSWERABLE: gate passed -> Prepare Grounded Generation
        # Premise Guard: check for specific-looking mentions not in documents
        chunk_texts = [c.text for c in ret_res.chunks]
        unknown_mentions = self.premise_guard.check_mentions(
            question=sub_q_text,
            active_chunk_texts=chunk_texts,
        )
        premise_note = ""
        if unknown_mentions:
            flags.append("unrecognized_terms")
            premise_note = self.premise_guard.format_premise_note(unknown_mentions)

        # Build Numbered Sources
        sources_by_idx: dict[int, dict[str, Any]] = {}
        source_blocks: list[str] = []
        for idx, chunk in enumerate(ret_res.chunks, 1):
            d_str = ", ".join(chunk.domain_ids) or "general"
            m_str = ", ".join(chunk.machinery) or "none"
            tag_header = f"[domain: {d_str} | machinery: {m_str} | role: {chunk.chunk_role}]"
            source_blocks.append(f"SOURCE [{idx}] {tag_header} {chunk.doc_title} | {chunk.section_title}\n{chunk.text}")
            sources_by_idx[idx] = {
                "chunk_id": chunk.chunk_id,
                "doc_id": chunk.doc_id,
                "doc_title": chunk.doc_title,
                "section_title": chunk.section_title,
                "page_numbers": chunk.page_numbers,
                "text": chunk.text,
                "content": chunk.text,
                "source_type": getattr(chunk, "source_type", None) or "pdf",
                "source_url": getattr(chunk, "source_url", None),
                "canonical_url": getattr(chunk, "canonical_url", None),
                "page_title": getattr(chunk, "page_title", None),
                "heading_anchor": getattr(chunk, "heading_anchor", None),
                "retrieved_at": getattr(chunk, "retrieved_at", None),
            }

        # Build prompt messages
        prompt_parts: list[str] = []
        prompt_parts.append("\n\n".join(source_blocks))
        if premise_note:
            prompt_parts.append(f"\n{premise_note}")
        if ret_res.graph_used and ret_res.graph_expansion_terms:
            hints = ", ".join(ret_res.graph_expansion_terms)
            prompt_parts.append(f"\nGRAPH HINTS (relationships only, not evidence):\nRelated entities: {hints}")
        prompt_parts.append(f"\nQUESTION: {sub_q_text}\nAnswer factually from the source text above. Every sentence must end with its citation marker (e.g. [1]).")

        user_prompt_content = "\n".join(prompt_parts)
        llm_messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt_content},
        ]

        # Token budget check
        approx_tokens = len(SYSTEM_PROMPT.split()) * 2 + len(user_prompt_content.split()) * 2
        truncated = False
        if approx_tokens > 0.9 * self.num_ctx:
            logger.warning("Prompt tokens (%d) exceed 90%% of num_ctx (%d)!", approx_tokens, self.num_ctx)
            truncated = True

        # Call LLM through observability client
        if step_callback:
            step_callback("Synthesizing grounded response...")
        t0 = time.perf_counter()
        raw_answer = ""
        prompt_tokens = approx_tokens
        try:
            resp = llm_client.chat(
                messages=llm_messages,
                component="conversation.answer",
                metadata={"session_id": session_id, "tag": f"chat:{session_id}"},
                options={
                    "temperature": 0.1,
                    "num_ctx": self.num_ctx,
                    "num_predict": 512,
                    "repeat_penalty": 1.1,
                },
            )
            if isinstance(resp, dict):
                msg = resp.get("message")
                if not msg and "choices" in resp and resp["choices"]:
                    msg = resp["choices"][0].get("message")
                raw_answer = str(msg.get("content", "") if isinstance(msg, dict) else (msg or "")).strip()
            else:
                msg = getattr(resp, "message", None)
                raw_answer = str(getattr(msg, "content", "") if msg else resp).strip()
            prompt_tokens = getattr(resp, "prompt_eval_count", None) or approx_tokens
        except Exception as exc:
            logger.error("LLM call failed: %s", exc)
            raw_answer = "NOT_FOUND"
        timings["llm_answer_ms"] = (time.perf_counter() - t0) * 1000.0

        # Post-Processing
        # 1. NOT_FOUND check
        if raw_answer == "NOT_FOUND" or "NOT_FOUND" in raw_answer[:30]:
            answer = TEMPLATE_NOT_FOUND
            outcome_type = "not_in_documents"
            flags.append("not_in_documents")
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
                llm_messages=llm_messages,
                tokens=prompt_tokens,
                truncated=truncated,
            )

        # 2. Filler phrase lint
        cleaned_answer, filler_stripped = self._clean_filler(raw_answer)
        if filler_stripped:
            logger.info("Stripped conversational filler phrases from answer.")

        # Check for natural language negative refusal
        if NEGATIVE_REFUSAL_RE.search(cleaned_answer) and "does not specify" not in cleaned_answer.lower():
            logger.info("Natural language negative refusal detected; returning not_in_documents with no citations.")
            answer = TEMPLATE_NOT_FOUND
            outcome_type = "not_in_documents"
            flags.append("not_in_documents")
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
                llm_messages=llm_messages,
                tokens=prompt_tokens,
                truncated=truncated,
            )

        # 3. Numeric verification
        num_ok = self._check_numbers_in_chunks(cleaned_answer, chunk_texts)
        if not num_ok:
            flags.append("false_premise_corrected")

        # 4. Sentence-level Grounding Verification
        if step_callback:
            step_callback("Verifying grounding & cross-checking citations...")
        t0 = time.perf_counter()
        verify_res = verify_answer(
            answer_text=cleaned_answer,
            sources_by_index=sources_by_idx,
            verify_mode="strip",
        )
        timings["verify_ms"] = (time.perf_counter() - t0) * 1000.0

        verified_text = verify_res.get("answer", "").strip()
        if not verified_text:
            flags.append("verification_stripped")
            flags.append("not_in_documents")
            answer = TEMPLATE_NOT_FOUND
            outcome_type = "not_in_documents"
            return self._finalize_outcome(
                session_id=session_id,
                turn_id=turn_id,
                message_id=message_id,
                user_message=user_message,
                condensed_question=sub_q_text,
                answer=answer,
                outcome_type=outcome_type,
                citations=[],
                retrieved_chunks=ret_res.chunks,
                domains=[domain_id] if domain_id else [],
                machinery=ret_res.question_machinery,
                flags=flags,
                timings=timings,
                trace_id=trace_id,
                start_total=start_total,
                llm_messages=llm_messages,
                tokens=prompt_tokens,
                truncated=truncated,
            )

        # 5. Extract citations actually referenced in verified answer
        if NEGATIVE_REFUSAL_RE.search(verified_text) and "does not specify" not in verified_text.lower():
            referenced_indices = set()
            verified_text = re.sub(r"\s*\[\d+\]+", "", verified_text)
        else:
            referenced_indices = set(int(x) for x in re.findall(r"\[(\d+)\]", verified_text))
            if not referenced_indices and sources_by_idx:
                # Check lexical overlap against retrieved sources
                ans_lower = verified_text.lower()
                for s_idx, s_info in sources_by_idx.items():
                    s_words = [w for w in re.findall(r"\b\w{4,}\b", (s_info.get("text") or "").lower())]
                    overlap = sum(1 for w in s_words if w in ans_lower)
                    if overlap >= 3:
                        referenced_indices.add(s_idx)
                if not referenced_indices and 1 in sources_by_idx:
                    referenced_indices.add(1)
                # Append citation marker to the answer text
                marker_str = "".join(f"[{i}]" for i in sorted(list(referenced_indices)))
                verified_text = f"{verified_text.rstrip('. ')} {marker_str}."
        citations: list[dict[str, Any]] = []
        cited_chunk_ids: list[str] = []
        for idx in sorted(list(referenced_indices)):
            if idx in sources_by_idx:
                s = sources_by_idx[idx]
                p_start = s["page_numbers"][0] if s["page_numbers"] else 0
                p_end = s["page_numbers"][-1] if s["page_numbers"] else 0
                c_text = s["text"] or ""
                resolved_doc_id = s.get("doc_id", "")
                if not resolved_doc_id or not c_text or not s["page_numbers"]:
                    try:
                        from chat_store import chat_store
                        c_info = chat_store.get_chunk(s["chunk_id"])
                        if c_info:
                            if not resolved_doc_id:
                                resolved_doc_id = c_info.get("doc_id", "")
                            if not c_text:
                                c_text = c_info.get("content", "")
                            if not s["page_numbers"] and c_info.get("page") is not None:
                                p_start = c_info["page"]
                                p_end = p_start
                                s["page_numbers"] = [p_start]
                    except Exception:
                        pass
                citations.append({
                    "chunk_id": s["chunk_id"],
                    "doc_id": resolved_doc_id,
                    "doc_title": s["doc_title"],
                    "section_title": s["section_title"],
                    "page": p_start,
                    "page_end": p_end,
                    "page_numbers": s["page_numbers"],
                    "snippet": (c_text[:300] + "...") if len(c_text) > 300 else c_text,
                    "content": c_text,
                    "index": idx,
                    "source_index": idx,
                    "source_type": s.get("source_type", "pdf"),
                    "source_url": s.get("source_url"),
                    "canonical_url": s.get("canonical_url"),
                    "page_title": s.get("page_title"),
                    "heading_anchor": s.get("heading_anchor"),
                    "retrieved_at": s.get("retrieved_at"),
                })
                cited_chunk_ids.append(s["chunk_id"])

        outcome_type = "answered"
        if not citations and (NEGATIVE_REFUSAL_RE.search(verified_text) or not verified_text):
            outcome_type = "not_in_documents"
            flags.append("not_in_documents")
        elif unknown_mentions:
            outcome_type = "premise_corrected"
            flags.append("false_premise_corrected")
        elif "does not specify" in verified_text.lower() or "not specified" in verified_text.lower():
            outcome_type = "partial"

        # Record to answered_ledger for evidence carryover
        if domain_id:
            self.state_manager.record_answered(
                session_id=session_id,
                domain=domain_id,
                sub_question=sub_q_text,
                chunk_ids=cited_chunk_ids,
                machinery=ret_res.question_machinery,
                turn_id=turn_id,
            )

        # Update working context
        active_mach = ret_res.question_machinery[0] if ret_res.question_machinery else None
        self.state_manager.update_working_context(
            session_id=session_id,
            active_domain=domain_id,
            active_machinery=active_mach,
            last_chunk_ids=cited_chunk_ids,
        )

        return self._finalize_outcome(
            session_id=session_id,
            turn_id=turn_id,
            message_id=message_id,
            user_message=user_message,
            condensed_question=sub_q_text,
            answer=verified_text,
            outcome_type=outcome_type,
            citations=citations,
            retrieved_chunks=ret_res.chunks,
            domains=[domain_id] if domain_id else [],
            machinery=ret_res.question_machinery,
            flags=flags,
            timings=timings,
            trace_id=trace_id,
            start_total=start_total,
            llm_messages=llm_messages,
            tokens=prompt_tokens,
            truncated=truncated,
            sentence_verdicts=verify_res.get("sentence_verdicts", []),
        )

    def _finalize_outcome(
        self,
        session_id: str,
        turn_id: str,
        message_id: str,
        user_message: str,
        condensed_question: str,
        answer: str,
        outcome_type: str,
        citations: list[dict[str, Any]],
        retrieved_chunks: list[Any],
        domains: list[str],
        machinery: list[str],
        flags: list[str],
        timings: dict[str, float],
        trace_id: str,
        start_total: float,
        llm_messages: Optional[list[dict[str, Any]]] = None,
        tokens: int = 0,
        truncated: bool = False,
        sentence_verdicts: Optional[list[dict[str, Any]]] = None,
    ) -> ConverseResult:
        # Check pending queue to append CLOSING LINE offer
        pending_items = self.state_manager.get_pending_queue(session_id)
        final_answer = answer
        to_state = "idle"

        if pending_items and outcome_type in ("answered", "partial", "premise_corrected"):
            next_topic = pending_items[0].topic_phrase
            closing_line = f"If you're done with this, I can help with your question on {next_topic}. Want me to go ahead?"
            final_answer = f"{answer}\n\n{closing_line}"
            outcome_type = "handoff_offered"
            to_state = "awaiting_confirmation"

        # State transition
        cur_state = self.state_manager.get_session_state(session_id)["state"]
        self.state_manager.transition_state(
            session_id=session_id,
            to_state=to_state,
            reason=f"outcome_{outcome_type}",
            intent="converse",
            turn_id=turn_id,
            trace_id=trace_id,
        )

        # Record Turn
        turn_rec = TurnRecord(
            turn_id=turn_id,
            session_id=session_id,
            message_id=message_id,
            user_message=user_message,
            condensed_question=condensed_question,
            assistant_message=final_answer,
            outcome_type=outcome_type,
            domains=domains,
            machinery=machinery,
            chunk_ids_cited=[c["chunk_id"] for c in citations],
        )
        self.state_manager.record_turn(turn_rec)
        if flags:
            self.state_manager.record_flags(session_id, turn_id, flags)

        # Save Context Snapshot (for live state viewer and audit)
        scope_decision = {
            "outcome_type": outcome_type,
            "gate_passed": bool(citations) or outcome_type in ("answered", "partial", "premise_corrected", "handoff_offered"),
            "domains": domains,
            "machinery": machinery,
        }
        retrieved_dicts = [asdict(c) if hasattr(c, "chunk_id") else c for c in retrieved_chunks]
        self.state_manager.save_context_snapshot(
            session_id=session_id,
            turn_id=turn_id,
            call_type="converse",
            messages=llm_messages or [{"role": "user", "content": user_message}],
            tokens=tokens,
            num_ctx=self.num_ctx,
            truncated=truncated,
            retrieved_chunks=retrieved_dicts,
            graph_details={},
            scope_decision=scope_decision,
            flags=flags,
            state_before=cur_state,
            state_after=to_state,
            trace_id=trace_id,
        )

        elapsed_total = (time.perf_counter() - start_total) * 1000.0
        timings["total_ms"] = elapsed_total

        return ConverseResult(
            answer=final_answer,
            outcome_type=outcome_type,
            citations=citations,
            retrieved=retrieved_dicts,
            domains_answered=domains,
            pending=[asdict(p) for p in pending_items],
            flags=flags,
            state_summary=self.state_manager.get_session_state(session_id),
            trace_id=trace_id,
            timings=timings,
            sentence_verdicts=sentence_verdicts or [],
        )

    def _get_accessible_docs_for_roles(self, user_roles: Optional[Sequence[str]]) -> list[dict[str, Any]]:
        db_path = Path(__file__).resolve().parents[2] / "pdf-qa-webapp" / "backend" / "data" / "webapp.db"
        if not db_path.exists():
            return []
        effective = set(r.strip().lower() for r in (user_roles or ["all"]) if r and r.strip())
        if not effective:
            effective = {"all"}
        is_admin = "admin" in effective or "all" in effective
        docs: list[dict[str, Any]] = []
        try:
            import sqlite3
            with sqlite3.connect(str(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute("SELECT filename, doc_type, allowed_roles FROM documents WHERE status = 'active'").fetchall()
                for r in rows:
                    raw_roles = r["allowed_roles"]
                    try:
                        allowed = set(x.strip().lower() for x in json.loads(raw_roles)) if raw_roles else {"all"}
                    except Exception:
                        allowed = {"all"}
                    if is_admin or "all" in allowed or bool(effective.intersection(allowed)):
                        docs.append({
                            "filename": r["filename"],
                            "doc_type": r["doc_type"],
                            "allowed_roles": list(allowed),
                        })
        except Exception as e:
            logger.warning("Failed to query documents for capability prompt: %s", e)
        return docs

    def _generate_capability_response(
        self,
        session_id: str,
        turn_id: str,
        message_id: str,
        user_message: str,
        user_roles: Optional[Sequence[str]],
        trace_id: str,
        start_total: float,
        step_callback: Optional[Callable[[str], None]] = None,
    ) -> ConverseResult:
        if step_callback:
            step_callback("Consulting role-based capability directory...")

        roles_list = [r.strip() for r in (user_roles or ["all"]) if r and r.strip()]
        if not roles_list:
            roles_list = ["all"]
        role_label = ", ".join(roles_list)

        accessible_docs = self._get_accessible_docs_for_roles(roles_list)
        if accessible_docs:
            docs_lines = []
            for d in accessible_docs:
                clean_name = d["filename"].replace("_", " ").replace(".pdf", "").title()
                docs_lines.append(f"- **{clean_name}** (`{d['filename']}`)")
            docs_summary = "\n".join(docs_lines)
        else:
            docs_summary = "General standard operating procedures and regulatory guidelines."

        system_prompt = (
            "You are ZongoVita, an enterprise AI assistant for grounded technical documentation, Standard Operating Procedures (SOPs), and regulatory compliance.\n"
            "The user is asking about your capabilities, identity, or what they can ask you.\n\n"
            f"Active User Role: {role_label}\n"
            "Documents and manuals accessible to this user's role in the system:\n"
            f"{docs_summary}\n\n"
            "Guidelines for your response:\n"
            "1. Introduce yourself as ZongoVita, the grounded documentation and technical assistant.\n"
            f"2. Acknowledge the user's active role ({role_label}) and explain that document access is governed by Role-Based Access Control (RBAC).\n"
            "3. Clearly list the specific documents, manuals, and domains they can currently search and query based on their role permissions.\n"
            "4. Provide 3 to 4 realistic, high-value example questions they can ask right now based on those accessible documents.\n"
            "5. Mention that all your answers are strictly grounded in the ingested files with verifiable inline citations.\n"
            "6. Keep the response organized, engaging, and professional using clear markdown bullet points."
        )

        try:
            resp = llm_client.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
                component="conversation.capability",
                metadata={"session_id": session_id, "tag": f"chat:{session_id}" if session_id else "chat"},
                options={"temperature": 0.3},
            )
            answer = (resp.get("content") or "").strip()
            if not answer:
                answer = (
                    f"Hello! I am ZongoVita, your grounded documentation assistant.\n\n"
                    f"You are currently operating under the **{role_label}** role. You have access to:\n"
                    f"{docs_summary}\n\n"
                    f"You can ask me technical, operational, or regulatory questions grounded in these materials."
                )
        except Exception as exc:
            logger.error("Capability LLM call failed: %s", exc)
            answer = (
                f"Hello! I am ZongoVita, your grounded technical documentation assistant.\n\n"
                f"Under your active role (**{role_label}**), you have access to the following indexed documents:\n"
                f"{docs_summary}\n\n"
                f"Feel free to ask questions regarding procedures, standards, and equipment covered in these manuals."
            )

        turn_rec = TurnRecord(
            turn_id=turn_id,
            session_id=session_id,
            message_id=message_id,
            user_message=user_message,
            condensed_question=user_message,
            assistant_message=answer,
            outcome_type="capability_answered",
        )
        self.state_manager.record_turn(turn_rec)

        elapsed_total = (time.perf_counter() - start_total) * 1000.0
        return ConverseResult(
            answer=answer,
            outcome_type="capability_answered",
            citations=[],
            retrieved=[],
            domains_answered=[],
            pending=[asdict(p) for p in self.state_manager.get_pending_queue(session_id)],
            flags=["capability_overview"],
            state_summary=self.state_manager.get_session_state(session_id),
            trace_id=trace_id,
            timings={"total_ms": elapsed_total},
        )


_global_engine: Optional[ConversationEngine] = None


def get_conversation_engine() -> ConversationEngine:
    global _global_engine
    if _global_engine is None:
        _global_engine = ConversationEngine()
    return _global_engine


def converse(
    session_id: str,
    message_id: str,
    user_message: str,
    *,
    graph_enabled: Optional[bool] = None,
    step_callback: Optional[Callable[[str], None]] = None,
    user_roles: Optional[Sequence[str]] = None,
    user_role: Optional[str] = None,
) -> ConverseResult:
    """Public programmatic conversation entrypoint."""
    engine = get_conversation_engine()
    return engine.converse(
        session_id=session_id,
        message_id=message_id,
        user_message=user_message,
        graph_enabled=graph_enabled,
        step_callback=step_callback,
        user_roles=user_roles,
        user_role=user_role,
    )
