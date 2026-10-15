"""Smoke script for Stage 3 Stateful Grounded Conversation Engine.

Runs the 6 required scenarios:
1. Single-domain question.
2. Pump + motor question (first domain only, ends with closing line offer).
3. "yes" (continue with the second domain in the pending queue).
4. Irrelevant question (out of scope decline without calling answer LLM).
5. In-scope question about a detail the PDFs lack (not in documents template).
6. Question with a fabricated entity (premise guard detection).
"""

from __future__ import annotations

import json
import uuid

from conversation.engine import converse
from conversation.session_state import get_state_manager


def run_smoke() -> None:
    session_id = f"smoke-stage3-{uuid.uuid4().hex[:8]}"
    state_mgr = get_state_manager()
    print("=" * 86)
    print(f"STARTING STAGE 3 SMOKE TEST | Session: {session_id}")
    print("=" * 86)

    scenarios = [
        (
            "1. SINGLE-DOMAIN QUESTION",
            "What is the basic working principle and air movement conditioning of an Air Handling Unit (AHU)?",
        ),
        (
            "2. MULTI-DOMAIN (PUMP + MOTOR)",
            "How do centrifugal pumps operate, and how are electric motors wired?",
        ),
        (
            "3. CONFIRMATION ('yes')",
            "yes",
        ),
        (
            "4. IRRELEVANT QUESTION",
            "What is the quantum teleportation cryptographic protocol for alien spacecraft navigation?",
        ),
        (
            "5. IN-SCOPE QUESTION MISSING DETAIL",
            "What is the exact serial number and paint thickness calibration of the AHU fan casing?",
        ),
        (
            "6. QUESTION WITH FABRICATED ENTITY",
            "What is the maximum operating pressure of the HyperDrive-Omega-9000 at 50000 rpm in cleanrooms?",
        ),
    ]

    for title, user_msg in scenarios:
        msg_id = f"msg-{uuid.uuid4().hex[:8]}"
        print(f"\n{'-' * 86}")
        print(f"SCENARIO: {title}")
        print(f"USER: {user_msg}")
        print(f"{'-' * 86}")

        res = converse(session_id=session_id, message_id=msg_id, user_message=user_msg)

        print(f"Outcome Type    : {res.outcome_type}")
        print(f"State Summary   : {res.state_summary.get('state')}")
        print(f"Domains Answered: {res.domains_answered}")
        print(f"Flags           : {res.flags}")
        print(f"Citations Count : {len(res.citations)}")
        for idx, cit in enumerate(res.citations, 1):
            print(f"  [{idx}] {cit['doc_title']} | {cit['section_title']} (p. {cit['page_numbers']})")
        print(f"Pending Topics  : {[p.get('topic_phrase') for p in res.pending]}")
        print(f"Timings         : {res.timings}")
        print(f"\nASSISTANT ANSWER:\n{res.answer}")

    print("\n" + "=" * 86)
    print("STAGE 3 SMOKE TEST COMPLETED SUCCESSFULLY")
    print("=" * 86)


if __name__ == "__main__":
    run_smoke()
