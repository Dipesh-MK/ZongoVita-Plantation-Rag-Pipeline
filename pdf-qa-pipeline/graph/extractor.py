"""LLM-based Knowledge Graph triple extractor for text and figure-caption chunks.

All LLM calls are routed through observability.llm_client.chat() so they are
recorded in data/logs.db under the active trace_id.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from observability import llm_client
from observability.logger import log_step
from storage.models import Chunk
from graph.store import ALLOWED_NODE_TYPES, ALLOWED_RELATIONS

logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """You are an exact Industrial & Pharmaceutical Engineering Knowledge Graph extraction engine.
Your task is to extract factual directed entity-relation triples ONLY from the provided chunk text.

STRICT RULES:
1. Extract ONLY facts explicitly stated in the provided text. NEVER infer or add facts from outside model knowledge.
2. Output MUST be a valid JSON array of objects and NOTHING ELSE (no markdown fences, no commentary, no explanation).
3. Every object in the JSON array MUST have these exact 5 keys:
   {"subject": "<string>", "subject_type": "<type>", "relation": "<relation>", "object": "<string>", "object_type": "<type>"}
4. Allowed entity types ("subject_type" and "object_type"):
   - "equipment" (e.g., centrifugal pump, positive-displacement pump, boiler, water cooler, motor, transformer, heat exchanger, chiller)
   - "component" (e.g., impeller, mechanical seal, bearing, shaft, casing, suction valve, coupling, cooling coil)
   - "parameter" (e.g., pump head, flow rate, suction pressure, temperature, vibration, speed, voltage)
   - "failure_mode" (e.g., cavitation, corrosion, misalignment, dry running, dead-heading, leakage, imbalance, wear, blockage)
   - "process" (e.g., priming, preventive maintenance, sterilization, cleaning in place, flow control, heat transfer)
   - "utility" (e.g., chilled water, hot water, steam, condenser water, compressed air, cooling water, electrical power)
5. Allowed relations ("relation"):
   - "part_of" (component is part of equipment, e.g., impeller -> part_of -> centrifugal pump)
   - "monitored_by" (equipment/component/process is monitored by parameter/component)
   - "causes" (failure_mode/parameter/event causes another failure_mode/effect, e.g., cavitation -> causes -> vibration)
   - "damages" (failure_mode/condition damages a component or equipment, e.g., cavitation -> damages -> impeller; dead-heading -> damages -> mechanical seal)
   - "requires" (equipment/process requires a utility, parameter, or process, e.g., centrifugal pump -> requires -> priming)
   - "used_in" (equipment/component/utility is used in a process or utility system)
   - "controlled_by" (parameter/equipment/flow is controlled by a component or process)
6. Directionality matters:
   - Passive voice such as "Impellers can be damaged by cavitation" MUST be oriented actively as:
     {"subject": "cavitation", "subject_type": "failure_mode", "relation": "damages", "object": "impeller", "object_type": "component"}
   - Containment such as "A centrifugal pump contains an impeller mounted on a shaft inside a casing" MUST be oriented as:
     {"subject": "impeller", "subject_type": "component", "relation": "part_of", "object": "centrifugal pump", "object_type": "equipment"}
7. Keep entity names concise, singular, and lowercase (e.g., "centrifugal pump", "impeller", "cavitation").
8. Return at most 8 of the highest-confidence, most specific triples stated in the chunk (avoid generic nouns like "equipment" or "system"). If no valid triples are stated in the text, return []."""

RETRY_JSON_PROMPT_TEMPLATE = """Your previous response was not valid JSON matching the required schema.
Return ONLY a raw JSON array of objects with keys:
"subject", "subject_type", "relation", "object", "object_type"
Allowed types: equipment, component, parameter, failure_mode, process, utility.
Allowed relations: part_of, monitored_by, causes, damages, requires, used_in, controlled_by.

Previous invalid output:
{raw_output}

Corrected JSON array:"""

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _parse_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Parses a JSON array from LLM output, stripping optional markdown fences."""
    cleaned = raw_text.strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # First try direct JSON parse
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        # Some models with format="json" wrap arrays in {"triples": [...]} or {"items": [...]}
        if isinstance(parsed, dict):
            for v in parsed.values():
                if isinstance(v, list):
                    return [item for item in v if isinstance(item, dict)]
            # Or a single triple object
            if {"subject", "relation", "object"}.issubset(parsed.keys()):
                return [parsed]
    except json.JSONDecodeError:
        pass

    # Fallback: locate outermost [...] bracket span if surrounded by stray text
    start_idx = cleaned.find("[")
    end_idx = cleaned.rfind("]")
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        candidate = cleaned[start_idx : end_idx + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]

    raise ValueError(f"Malformed JSON output from LLM: {raw_text[:250]}")


def validate_and_filter_triples(raw_items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Validates extracted triples against allowed node types and relations, dropping invalid entries."""
    valid_triples: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    for item in raw_items:
        if not isinstance(item, dict):
            continue

        subj = str(item.get("subject") or "").strip()
        subj_type = str(item.get("subject_type") or "").strip().lower()
        rel = str(item.get("relation") or "").strip().lower()
        obj = str(item.get("object") or "").strip()
        obj_type = str(item.get("object_type") or "").strip().lower()

        if not subj or not obj:
            continue
        if subj_type not in ALLOWED_NODE_TYPES:
            continue
        if obj_type not in ALLOWED_NODE_TYPES:
            continue
        if rel not in ALLOWED_RELATIONS:
            continue
        if subj.lower() == obj.lower():
            continue

        # Normalize passive-voice inversion from small local models:
        # e.g. ("impeller" [component], "damages", "cavitation" [failure_mode])
        # -> ("cavitation" [failure_mode], "damages", "impeller" [component])
        if (
            rel in ("damages", "causes")
            and subj_type in ("component", "equipment")
            and obj_type == "failure_mode"
        ):
            subj, obj = obj, subj
            subj_type, obj_type = obj_type, subj_type

        key = (subj.lower(), subj_type, rel, obj.lower(), obj_type)
        if key in seen:
            continue
        seen.add(key)

        valid_triples.append(
            {
                "subject": subj,
                "subject_type": subj_type,
                "relation": rel,
                "object": obj,
                "object_type": obj_type,
            }
        )

    return valid_triples


def extract_from_chunk(
    chunk: Chunk,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
) -> list[dict[str, str]]:
    """Extracts validated knowledge graph triples from a single text or figure chunk.

    - Skips table chunks (`block_type == "table"`).
    - Calls the active LLM through `observability.llm_client.chat`.
    - Retries once on malformed JSON.
    - Logs extraction failures via `observability.logger.log_step`.
    """
    if chunk.block_type not in ("text", "figure"):
        return []

    content = (chunk.content or "").strip()
    if not content:
        return []

    user_prompt = (
        f"Extract up to 8 explicit factual triples from the following {chunk.block_type} chunk "
        f"(doc_id={chunk.doc_id}, page={chunk.page}).\n\n"
        f"CHUNK TEXT:\n\"\"\"\n{content}\n\"\"\"\n\n"
        "Return ONLY a JSON array of objects with keys: "
        '[{"subject": "...", "subject_type": "...", "relation": "...", "object": "...", "object_type": "..."}]'
    )

    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    metadata = {
        "chunk_id": chunk.chunk_id,
        "doc_id": chunk.doc_id,
        "page": chunk.page,
        "block_type": chunk.block_type,
    }

    try:
        response = llm_client.chat(
            messages=messages,
            model=model,
            provider=provider,
            component="graph.extractor",
            metadata={**metadata, "attempt": 1},
            options={"temperature": 0.0, "num_predict": 600},
        )
        raw_output = (response.get("message") or {}).get("content", "")
    except Exception as exc:
        log_step(
            component="graph.extractor",
            step_name="extract_from_chunk_llm_error",
            event_type="error",
            status="error",
            error=f"{type(exc).__name__}: {exc}",
            input_payload=metadata,
        )
        logger.warning("LLM extraction failed for chunk %s: %s", chunk.chunk_id, exc)
        return []

    # Parse JSON, retry once on malformed JSON
    try:
        raw_items = _parse_json_array(raw_output)
    except Exception as parse_err:
        logger.info(
            "Malformed JSON on chunk %s (attempt 1); retrying once: %s",
            chunk.chunk_id,
            parse_err,
        )
        retry_messages = [
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": RETRY_JSON_PROMPT_TEMPLATE.format(raw_output=raw_output[:2000]),
            },
        ]
        try:
            retry_resp = llm_client.chat(
                messages=retry_messages,
                model=model,
                provider=provider,
                component="graph.extractor",
                metadata={**metadata, "attempt": 2, "retry_reason": "malformed_json"},
                options={"temperature": 0.0},
            )
            retry_output = (retry_resp.get("message") or {}).get("content", "")
            raw_items = _parse_json_array(retry_output)
        except Exception as retry_err:
            log_step(
                component="graph.extractor",
                step_name="extract_from_chunk_malformed_json",
                event_type="error",
                status="error",
                error=f"Malformed JSON after retry: {retry_err}",
                input_payload=metadata,
                output_payload=raw_output[:1000],
            )
            logger.warning(
                "Dropping chunk %s after malformed JSON retry failure: %s",
                chunk.chunk_id,
                retry_err,
            )
            return []

    valid_triples = validate_and_filter_triples(raw_items)
    return valid_triples
