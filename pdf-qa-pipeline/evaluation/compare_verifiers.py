"""Comparative Benchmark: 3 LLMs vs. NLI Cross-Encoder for Sentence Grounding Verification.

Evaluates and logs:
1. NLI Cross-Encoder: cross-encoder/nli-deberta-v3-small (GPU / CUDA)
2. LLM 1: qwen2.5:7b-instruct (Ollama on RTX 4060 GPU)
3. LLM 2: qwen2.5:1.5b (Ollama on RTX 4060 GPU)
4. LLM 3: openai/gpt-oss-20b (Groq Cloud API)

Tracks visible progress with percentage, measures real-time latency, token usage,
agreement concordance, and writes full logs to JSONL and summary JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

import torch

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE_ROOT))

from observability import llm_client

RUNS_DIR = PIPELINE_ROOT / "data" / "eval" / "runs" / "bench_20261019"
GROQ_URL = "https://api.groq.com/openai/v1"

# ----------------------------------------------------------------------------- Test Cases
# SOP-grounded benchmark cases representing real-world manufacturing verification challenges
TEST_CASES = [
    {
        "id": "case_01_direct_entailment",
        "description": "Direct factual claim supported by document",
        "source_chunk": (
            "Lubricants such as magnesium stearate reduce friction between the compact "
            "and tooling, helping tablet ejection and limiting sticking. However, lubricant "
            "particles can coat other particles, and excessive concentration or mixing can "
            "reduce interparticle bonding and slow wetting, disintegration or dissolution."
        ),
        "sentence": "Magnesium stearate reduces friction between the compact and tooling to facilitate tablet ejection [1].",
        "expected": "supported",
    },
    {
        "id": "case_02_causal_consequence",
        "description": "Causal consequence of overmixing directly stated in text",
        "source_chunk": (
            "Lubricants such as magnesium stearate reduce friction between the compact "
            "and tooling, helping tablet ejection and limiting sticking. However, lubricant "
            "particles can coat other particles, and excessive concentration or mixing can "
            "reduce interparticle bonding and slow wetting, disintegration or dissolution."
        ),
        "sentence": "Excessive blending of lubricant can reduce interparticle bonding and prolong tablet disintegration [1].",
        "expected": "supported",
    },
    {
        "id": "case_03_direct_contradiction",
        "description": "Direct procedural contradiction of mandatory SOP rule",
        "source_chunk": (
            "Centrifugal pump mechanical seals must never be run dry. Fluid must be present "
            "to lubricate and cool the seal faces before starting the motor."
        ),
        "sentence": "Centrifugal pumps should be started completely dry before introducing liquid to avoid thermal shock [1].",
        "expected": "unsupported",
    },
    {
        "id": "case_04_fabricated_number",
        "description": "Fabricated exact numeric measurement absent from text",
        "source_chunk": (
            "Wet granulation endpoint is determined based on impeller torque, power consumption, "
            "and validated process analytical technology rather than arbitrary visual assessment alone."
        ),
        "sentence": "The wet granulation endpoint is reached at exactly 45.5 Newton-meters of impeller torque [1].",
        "expected": "unsupported",
    },
    {
        "id": "case_05_external_domain_drift",
        "description": "Plausible general pharmaceutical industry knowledge absent from chunk",
        "source_chunk": (
            "The choice between dry granulation, wet granulation, and direct compression "
            "is based on formulation studies and API stability."
        ),
        "sentence": "Comparative formulation studies evaluate friability and dissolution according to USP guidelines [1].",
        "expected": "unsupported",
    },
    {
        "id": "case_06_partial_extrapolation",
        "description": "Core claim supported but adds a minor extrapolation",
        "source_chunk": (
            "Blend uniformity is assessed using a scientifically justified sampling plan. "
            "Sampling locations must be capable of detecting meaningful nonuniformity without introducing bias."
        ),
        "sentence": "Blend uniformity sampling requires an approved statistical protocol to avoid sampling bias across all hoppers [1].",
        "expected": "partial",
    },
    {
        "id": "case_07_cavitation_failure",
        "description": "Equipment failure mode mechanism supported by manual",
        "source_chunk": (
            "Cavitation occurs when localized pressure drops below the vapor pressure of the liquid, "
            "forming bubbles that collapse violently and cause pitting on the pump impeller blades."
        ),
        "sentence": "Collapsing vapor bubbles during cavitation produce shockwaves that pit the impeller blades [1].",
        "expected": "supported",
    },
    {
        "id": "case_08_inverted_fact",
        "description": "Reversed mechanism (asserting opposite of what document states)",
        "source_chunk": (
            "Increasing lubricant concentration beyond the validated limit reduces interparticle bonding, "
            "which decreases tablet hardness and slows dissolution."
        ),
        "sentence": "Adding higher concentrations of lubricant increases interparticle bonding and accelerates dissolution [1].",
        "expected": "unsupported",
    },
    {
        "id": "case_09_compressor_operating_range",
        "description": "Value falling within document-specified operating range",
        "source_chunk": (
            "The plant compressed air system operates within an acceptable header pressure range "
            "of 6.0 to 8.0 bar gauge to ensure reliable pneumatic actuator operation."
        ),
        "sentence": "A header pressure of 7.2 bar falls within the standard operating range for plant pneumatic actuators [1].",
        "expected": "supported",
    },
    {
        "id": "case_10_unsupported_chemical_spec",
        "description": "Incorrect coolant chemical composition",
        "source_chunk": (
            "The secondary chiller loop utilizes a 30% food-grade propylene glycol and water mixture "
            "to prevent freezing at operating setpoints down to minus five degrees Celsius."
        ),
        "sentence": "The chiller loop is charged with 100% pure industrial ethylene glycol for maximum cooling capacity [1].",
        "expected": "unsupported",
    },
    {
        "id": "case_11_blender_fill_volume",
        "description": "Blender capacity guideline supported by text",
        "source_chunk": (
            "Tumble blenders typically operate most efficiently with a fill volume between 50% and 70% "
            "of total vessel capacity to allow adequate particle movement and shear."
        ),
        "sentence": "Maintaining tumble blender fill volume between 50% and 70% allows adequate particle movement for blending [1].",
        "expected": "supported",
    },
    {
        "id": "case_12_coating_pan_speed",
        "description": "Grossly distorted speed parameter",
        "source_chunk": (
            "Tablet coating pans typically rotate at speeds between 8 and 18 revolutions per minute, "
            "depending on tablet core fragility and spray rate."
        ),
        "sentence": "The tablet coating pan rotates at 1,500 RPM to atomize the polymer suspension [1].",
        "expected": "unsupported",
    },
]


# ----------------------------------------------------------------------------- Verifier Classes
class NLICrossEncoderVerifier:
    """Dedicated Natural Language Inference Cross-Encoder on NVIDIA GPU."""

    def __init__(self, model_name: str = "cross-encoder/nli-deberta-v3-small", device: Optional[str] = None) -> None:
        from sentence_transformers import CrossEncoder

        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = device
        self.model_name = model_name
        self.display_name = f"NLI-DeBERTa ({device.upper()})"
        self.model = CrossEncoder(model_name, device=device)
        id2label = getattr(self.model.config, "id2label", {0: "contradiction", 1: "entailment", 2: "neutral"})
        self.label_map = {k: v.lower() for k, v in id2label.items()}

    def verify(self, source_text: str, sentence: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        clean_sentence = re.sub(r"\[\d+\]", "", sentence).strip()
        logits = self.model.predict([(source_text, clean_sentence)])[0]
        latency_ms = (time.perf_counter() - t0) * 1000.0

        probs = torch.softmax(torch.tensor(logits), dim=-1).tolist()
        pred_idx = int(torch.argmax(torch.tensor(logits)).item())
        pred_label = self.label_map.get(pred_idx, "neutral")

        entail_prob = probs[1] if len(probs) > 1 else 0.0
        contra_prob = probs[0] if len(probs) > 0 else 0.0

        if pred_label == "entailment" or entail_prob > 0.60:
            verdict = "supported"
        elif pred_label == "contradiction" or contra_prob > 0.50:
            verdict = "unsupported"
        else:
            verdict = "partial"

        return {
            "model": self.display_name,
            "verdict": verdict,
            "latency_ms": latency_ms,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "probs": {"contradiction": round(contra_prob, 3), "entailment": round(entail_prob, 3), "neutral": round(probs[2], 3)},
            "reason": f"NLI probs: entail={entail_prob:.2f}, contra={contra_prob:.2f}, neutral={probs[2]:.2f}",
        }


class LLMVerifier:
    """Prompt-based LLM verifier wrapper supporting Ollama and OpenAI/Groq."""

    def __init__(self, display_name: str, provider: str, model: str, base_url: Optional[str] = None, api_key: Optional[str] = None) -> None:
        self.display_name = display_name
        self.provider = provider
        self.model = model
        self.base_url = base_url
        self.api_key = api_key

    def verify(self, source_text: str, sentence: str) -> dict[str, Any]:
        prompt = (
            "You are a strict grounding verifier.\n"
            "Given ONLY the cited source text below, evaluate whether the claim sentence is "
            "supported by the cited source text.\n"
            "Rules:\n"
            "- Return 'supported' if all facts in the sentence come from the cited source text.\n"
            "- Return 'partial' if the core claim is in the source text but minor phrasing goes slightly beyond.\n"
            "- Return 'unsupported' if the sentence states facts, numbers, or specifications not present in the source text.\n"
            'Respond ONLY with valid JSON: {"verdict": "supported"|"partial"|"unsupported", "reason": "one sentence"}\n\n'
            f"CITED SOURCE TEXT:\n{source_text}\n\n"
            f"CLAIM SENTENCE:\n{sentence}"
        )

        t0 = time.perf_counter()
        kw: dict[str, Any] = {
            "provider": self.provider,
            "model": self.model,
            "options": {"temperature": 0.0},
            "format": "json",
        }
        if self.base_url:
            kw["base_url"] = self.base_url
        if self.api_key:
            kw["api_key"] = self.api_key

        try:
            resp = llm_client.chat(messages=[{"role": "user", "content": prompt}], **kw)
            latency_ms = (time.perf_counter() - t0) * 1000.0

            raw_reply = ""
            if isinstance(resp, dict):
                msg = resp.get("message") or (resp.get("choices", [{}])[0].get("message") if resp.get("choices") else {})
                raw_reply = str(msg.get("content", "") if isinstance(msg, dict) else (msg or ""))
                usage = resp.get("usage", {})
                p_tok = usage.get("prompt_tokens") or int(len(prompt) / 3.5)
                c_tok = usage.get("completion_tokens") or int(len(raw_reply) / 3.5)
            else:
                msg = getattr(resp, "message", None)
                raw_reply = str(getattr(msg, "content", "") if msg else resp)
                p_tok = getattr(resp, "prompt_eval_count", None) or int(len(prompt) / 3.5)
                c_tok = getattr(resp, "eval_count", None) or int(len(raw_reply) / 3.5)

            verdict = "supported"
            reason = ""
            m = re.search(r"\{[\s\S]*\}", raw_reply)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    verdict = str(obj.get("verdict", "supported")).lower().strip()
                    reason = str(obj.get("reason", ""))
                except Exception:
                    pass
            else:
                if re.search(r"\bunsupported\b", raw_reply.lower()):
                    verdict = "unsupported"
                elif re.search(r"\bpartial\b", raw_reply.lower()):
                    verdict = "partial"

            return {
                "model": self.display_name,
                "verdict": verdict,
                "latency_ms": latency_ms,
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": p_tok + c_tok,
                "reason": reason[:120],
            }
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "model": self.display_name,
                "verdict": "error",
                "latency_ms": latency_ms,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "reason": f"Call error: {exc}",
            }


# ----------------------------------------------------------------------------- Progress Bar
def print_progress(current: int, total: int, case_id: str, case_desc: str, results: list[dict[str, Any]]) -> None:
    pct = (current / total) * 100.0
    bar_len = 24
    filled = int(bar_len * current / total)
    bar = "█" * filled + "░" * (bar_len - filled)

    print(f"\n[{bar}] {current:>2}/{total} ({pct:>5.1f}%) | {case_id}: {case_desc}")
    for r in results:
        v = r.get("verdict", "n/a").upper()
        if v == "SUPPORTED":
            color = "\033[92m" # Green
        elif v == "PARTIAL":
            color = "\033[93m" # Yellow
        else:
            color = "\033[91m" # Red
        reset = "\033[0m"

        lat = f"{r['latency_ms']:>6.1f}ms"
        tok = f"{r['total_tokens']:>5} tok" if r["total_tokens"] > 0 else "    0 tok (GPU)"
        print(f"  ├─ {r['model']:<25}: {color}{v:<11}{reset} | ⏱️ {lat} | 🪙 {tok} | {r.get('reason','')[:50]}")


# ----------------------------------------------------------------------------- Main Runner
def run_benchmark(cases: list[dict[str, Any]], output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = output_dir / "verifier_comparison.jsonl"
    summary_path = output_dir / "verifier_comparison_summary.json"

    print("=" * 95)
    print("STARTING 3-LLM vs. NLI CROSS-ENCODER SENTENCE GROUNDING BENCHMARK")
    print("=" * 95)

    # Initialize all verifiers: NLI Cross-Encoder + 3 Local LLMs + 1 Cloud LLM
    print("Initializing models...")
    nli_verifier = NLICrossEncoderVerifier("cross-encoder/nli-deberta-v3-small", device="cuda")
    llm1_local15b = LLMVerifier("Qwen2.5-1.5B (Local GPU)", provider="ollama", model="qwen2.5:1.5b")
    llm2_local3b = LLMVerifier("Llama3.2-3B (Local GPU)", provider="ollama", model="llama3.2:3b")
    llm3_local7b = LLMVerifier("Qwen2.5-7B (Local GPU)", provider="ollama", model="qwen2.5:7b-instruct")
    llm4_cloud20b = LLMVerifier(
        "GPT-OSS-20B (Groq Cloud)",
        provider="openai-compatible",
        model="openai/gpt-oss-20b",
        base_url=GROQ_URL,
        api_key=llm_client.GROQ_API_KEYS[0],
    )

    verifiers = [nli_verifier, llm1_local15b, llm2_local3b, llm3_local7b, llm4_cloud20b]
    total_cases = len(cases)
    all_case_records = []

    with jsonl_path.open("w", encoding="utf-8") as jsonl_file:
        for idx, case in enumerate(cases, start=1):
            source = case["source_chunk"]
            sent = case["sentence"]
            expected = case["expected"]

            case_evals = []
            for v in verifiers:
                res = v.verify(source, sent)
                res["match_expected"] = (res["verdict"] == expected)
                case_evals.append(res)
                # Polite pacing between Groq calls if applicable
                if "Groq" in v.display_name:
                    time.sleep(0.5)

            # Visible progress reporting
            print_progress(idx, total_cases, case["id"], case["description"], case_evals)

            record = {
                "case_id": case["id"],
                "description": case["description"],
                "expected": expected,
                "sentence": sent,
                "source_chunk": source,
                "evaluations": {e["model"]: e for e in case_evals},
            }
            all_case_records.append(record)
            jsonl_file.write(json.dumps(record, ensure_ascii=False) + "\n")
            jsonl_file.flush()

    # Aggregate Statistics
    summary: dict[str, Any] = {"models": {}, "pairwise_agreement": {}}
    model_names = [v.display_name for v in verifiers]

    for m in model_names:
        m_evals = [r["evaluations"][m] for r in all_case_records]
        acc = sum(1 for e in m_evals if e["match_expected"]) / total_cases
        latencies = [e["latency_ms"] for e in m_evals]
        p_tokens = sum(e["prompt_tokens"] for e in m_evals)
        c_tokens = sum(e["completion_tokens"] for e in m_evals)

        lat_sorted = sorted(latencies)
        summary["models"][m] = {
            "accuracy": round(acc, 3),
            "correct_cases": f"{sum(1 for e in m_evals if e['match_expected'])}/{total_cases}",
            "mean_latency_ms": round(sum(latencies) / len(latencies), 1),
            "p50_latency_ms": round(lat_sorted[len(lat_sorted) // 2], 1),
            "p95_latency_ms": round(lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))], 1),
            "total_prompt_tokens": p_tokens,
            "total_completion_tokens": c_tokens,
            "total_tokens": p_tokens + c_tokens,
            "avg_tokens_per_sentence": round((p_tokens + c_tokens) / total_cases, 1),
        }

    # Pairwise Concordance
    for i in range(len(model_names)):
        for j in range(i + 1, len(model_names)):
            m1 = model_names[i]
            m2 = model_names[j]
            agree = sum(
                1 for r in all_case_records if r["evaluations"][m1]["verdict"] == r["evaluations"][m2]["verdict"]
            )
            key = f"{m1} vs {m2}"
            summary["pairwise_agreement"][key] = {
                "agreement_rate": round(agree / total_cases, 3),
                "matching_cases": f"{agree}/{total_cases}",
            }

    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Output Console Summary Table
    print("\n" + "=" * 95)
    print("FINAL SUMMARY REPORT: 3-LLM vs. NLI CROSS-ENCODER")
    print("=" * 95)
    print(f"{'Model Name':<28} | {'Accuracy':<10} | {'p50 Latency':<12} | {'Mean Latency':<12} | {'Tokens/Sentence':<15}")
    print("-" * 95)
    for m, stat in summary["models"].items():
        print(
            f"{m:<28} | {stat['accuracy']*100:>7.1f}%   | {stat['p50_latency_ms']:>8.1f} ms  | {stat['mean_latency_ms']:>8.1f} ms  | {stat['avg_tokens_per_sentence']:>11.1f} tok"
        )
    print("=" * 95)
    print(f"Full logs saved to: {jsonl_path}")
    print(f"Summary saved to:   {summary_path}\n")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="3-LLM vs NLI Sentence Verifier Benchmark")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of test cases")
    args = parser.parse_args()

    cases = TEST_CASES[: args.limit] if args.limit else TEST_CASES
    run_benchmark(cases, RUNS_DIR)


if __name__ == "__main__":
    main()
