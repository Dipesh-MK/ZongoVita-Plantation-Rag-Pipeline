"""End-to-end benchmark runner for the grounded conversation pipeline.

Drives the *real* ``ConversationEngine.converse()`` (the same entry point the chat
webapp uses) over a stratified sample of the ``v2_large`` benchmark and records
every output, retrieved chunk, citation, flag, timing and LLM call.

Nothing in the pipeline source is modified. Isolation is achieved with:
  * a per-model *copy* of the Qdrant index  (QDRANT_PATH)      -> no lock clash with the webapp
  * a per-model *copy* of conversation state (STATE_DB_PATH)   -> viewers/state.db untouched
  * a per-model observability DB              (OBSERVABILITY_DB_PATH) -> data/logs.db untouched
  * SHA-256 of shared files before/after, so any accidental mutation is detected.

Model pinning: ``llm_client.chat`` is wrapped (in this process only) so that every call
-- router, answer generator and grounding verifier alike -- uses the model under test.
For Groq we go through the plain ``openai-compatible`` path because the dedicated
``groq`` provider path in llm_client silently rotates the requested model across a pool.

Usage:
    python -m evaluation.run_benchmark prepare --run-id bench_X
    python -m evaluation.run_benchmark run     --run-id bench_X --spec gpt-oss-20b
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PIPELINE_ROOT.parent
DATASET_PATH = PIPELINE_ROOT / "data" / "eval" / "datasets" / "v2_large" / "dataset.jsonl"
RUNS_DIR = PIPELINE_ROOT / "data" / "eval" / "runs"
GROQ_URL = "https://api.groq.com/openai/v1"

# Files that a benchmark must never change. Hashed before/after.
PROTECTED_FILES = [
    PIPELINE_ROOT / "data" / "domains" / "domains.json",
    PIPELINE_ROOT / "data" / "domains" / "glossary.json",
    PIPELINE_ROOT / "data" / "domains" / "term_index.db",
]


@dataclass(frozen=True)
class ModelSpec:
    name: str
    provider: str
    model: str
    base_url: Optional[str] = None
    groq_key_idx: Optional[int] = None  # index into llm_client.GROQ_API_KEYS
    tpm_budget: Optional[int] = None  # client-side tokens/min pacing (Groq free tier = 8000)


MODEL_SPECS: dict[str, ModelSpec] = {
    "qwen2.5-7b-local": ModelSpec("qwen2.5-7b-local", "ollama", "qwen2.5:7b-instruct"),
    "qwen2.5-1.5b-local": ModelSpec("qwen2.5-1.5b-local", "ollama", "qwen2.5:1.5b"),
    "llama3.2-3b-local": ModelSpec("llama3.2-3b-local", "ollama", "llama3.2:3b"),
    "gpt-oss-20b": ModelSpec(
        "gpt-oss-20b", "openai-compatible", "openai/gpt-oss-20b", GROQ_URL, 0, 7000
    ),
    "qwen3.8-27b": ModelSpec(
        "qwen3.8-27b", "openai-compatible", "qwen/qwen3.8-27b", GROQ_URL, 0, 7000
    ),
}

# ----------------------------------------------------------------------------- helpers


def sha256_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_dataset() -> list[dict[str, Any]]:
    with DATASET_PATH.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def run_dir(run_id: str) -> Path:
    return RUNS_DIR / run_id


# ----------------------------------------------------------------------------- prepare


def _round_robin(groups: dict[str, list[dict]], quota: int, rng: random.Random) -> list[dict]:
    """Pick ``quota`` rows cycling through groups so every subtype/qtype is represented."""
    for rows in groups.values():
        rng.shuffle(rows)
    order = sorted(groups)
    picked: list[dict] = []
    while len(picked) < quota and any(groups[k] for k in order):
        for key in order:
            if groups[key] and len(picked) < quota:
                picked.append(groups[key].pop())
    return picked


def sample_questions(rows: list[dict], quotas: dict[str, int], seed: int) -> list[dict]:
    """Stratified, family-deduplicated sample (one question per family)."""
    rng = random.Random(seed)
    out: list[dict] = []
    for category, quota in quotas.items():
        pool = [r for r in rows if r["category"] == category]
        if category != "cross_domain":
            pool = [r for r in pool if r.get("split") == "test"]  # held-out split only
        by_family: dict[str, list[dict]] = collections.defaultdict(list)
        for r in pool:
            by_family[r["family_id"]].append(r)
        # one random variant per family (families iterated in sorted order => deterministic)
        singles = [rng.choice(by_family[f]) for f in sorted(by_family)]
        key = "subtype" if category != "in_domain_answerable" else "question_type"
        groups: dict[str, list[dict]] = collections.defaultdict(list)
        for r in singles:
            groups[str(r.get(key))].append(r)
        out.extend(_round_robin(groups, quota, rng))
    return out


def cmd_prepare(args: argparse.Namespace) -> None:
    rd = run_dir(args.run_id)
    if (rd / "sample.jsonl").exists() and not args.force:
        sys.exit(f"{rd} already prepared (use --force to overwrite)")
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "results").mkdir(exist_ok=True)

    if getattr(args, "all", False):
        sample = load_dataset()
        quotas = {"all_dataset": len(sample)}
    else:
        quotas = {
            "in_domain_answerable": args.n_answerable,
            "cross_domain": args.n_cross,
            "in_domain_unanswerable": args.n_unanswerable,
            "irrelevant": args.n_irrelevant,
            "confident_misguided": args.n_misguided,
        }
        sample = sample_questions(load_dataset(), quotas, args.seed)
    with (rd / "sample.jsonl").open("w", encoding="utf-8") as fh:
        for r in sample:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Pristine snapshots (each model run later copies these => identical starting state)
    snap = rd / "snapshots"
    if snap.exists():
        shutil.rmtree(snap)
    snap.mkdir()
    shutil.copytree(PIPELINE_ROOT / "data" / "qdrant", snap / "qdrant")
    src = PIPELINE_ROOT / "data" / "state.db"
    if src.is_file():
        s_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        d_conn = sqlite3.connect(snap / "state.db")
        s_conn.backup(d_conn)  # consistent copy incl. WAL contents
        d_conn.close()
        s_conn.close()

    manifest = {
        "run_id": args.run_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "seed": args.seed,
        "quotas": quotas,
        "n_questions": len(sample),
        "dataset_path": str(DATASET_PATH),
        "dataset_sha256": sha256_file(DATASET_PATH),
        "sampling": "held-out 'test' split (cross_domain has no split), one question per family, "
        "round-robin over subtype / question_type",
        "protected_hashes_before": {str(p): sha256_file(p) for p in PROTECTED_FILES},
        "live_state_db_sha256_before": sha256_file(src),
        "live_logs_db_sha256_before": sha256_file(REPO_ROOT / "data" / "logs.db")
        or sha256_file(PIPELINE_ROOT / "data" / "logs.db"),
    }
    (rd / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    counts = collections.Counter(r["category"] for r in sample)
    print(f"Prepared {rd}: {len(sample)} questions {dict(counts)}")


# ----------------------------------------------------------------------------- instrumentation

_tls = threading.local()


class QuotaExhausted(RuntimeError):
    """Raised when the provider reports a long (daily) rate-limit window."""


class TpmLimiter:
    """Sliding-window client-side tokens-per-minute pacing (Groq free tier: 8k TPM)."""

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self.window: list[list[float]] = []  # [timestamp, tokens]
        self.lock = threading.Lock()

    def acquire(self, est_tokens: int) -> float:
        waited = 0.0
        while True:
            with self.lock:
                now = time.monotonic()
                self.window = [w for w in self.window if now - w[0] < 60.0]
                used = sum(w[1] for w in self.window)
                if used + est_tokens <= self.budget or not self.window:
                    entry = [now, float(est_tokens)]
                    self.window.append(entry)
                    return waited, entry  # type: ignore[return-value]
                sleep_for = max(0.5, 60.0 - (now - self.window[0][0]) + 0.2)
            time.sleep(min(sleep_for, 15.0))
            waited += min(sleep_for, 15.0)

    @staticmethod
    def settle(entry: list[float], actual_tokens: Optional[int]) -> None:
        if actual_tokens:
            entry[1] = float(actual_tokens)


def _resp_text(resp: Any) -> str:
    try:
        if isinstance(resp, dict):
            if isinstance(resp.get("message"), dict):
                return str(resp["message"].get("content") or "")
            if resp.get("choices"):
                return str(resp["choices"][0].get("message", {}).get("content") or "")
            return ""
        msg = getattr(resp, "message", None)
        return str(getattr(msg, "content", "") or "")
    except Exception:
        return ""


def _resp_tokens(resp: Any) -> tuple[Optional[int], Optional[int]]:
    if isinstance(resp, dict):
        u = resp.get("usage") or {}
        return u.get("prompt_tokens"), u.get("completion_tokens")
    return getattr(resp, "prompt_eval_count", None), getattr(resp, "eval_count", None)


def install_pinned_client(spec: ModelSpec, shim: bool) -> None:
    """Wrap llm_client.chat so every pipeline LLM call uses ``spec`` and is recorded."""
    from observability import llm_client  # imported after env vars are set

    original = llm_client.chat
    api_key = None
    if spec.groq_key_idx is not None:
        api_key = os.environ.get("BENCH_GROQ_KEY") or llm_client.GROQ_API_KEYS[spec.groq_key_idx]
    limiter = TpmLimiter(spec.tpm_budget) if spec.tpm_budget else None

    def pinned_chat(messages, **kw):  # noqa: ANN001
        stats = getattr(_tls, "stats", None)
        for k in ("model", "provider", "base_url", "api_key"):
            kw.pop(k, None)
        kw.update(provider=spec.provider, model=spec.model)
        if spec.base_url:
            kw["base_url"] = spec.base_url
        if api_key:
            kw["api_key"] = api_key
        component = kw.get("component", "llm_client")

        est = int(len(json.dumps(messages, ensure_ascii=False)) / 3.2) + 900
        t_call = time.perf_counter()
        waited_total = 0.0
        attempts = 0
        while True:
            attempts += 1
            entry = None
            if limiter:
                waited, entry = limiter.acquire(est)
                waited_total += waited
            try:
                resp = original(messages, **kw)
                break
            except Exception as exc:  # noqa: BLE001
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retry_after = None
                try:
                    retry_after = float(exc.response.headers.get("retry-after"))  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    pass
                if status == 429 and attempts <= 8:
                    if retry_after and retry_after > 150:
                        _record(stats, component, t_call, waited_total, None, None, None, "", repr(exc))
                        raise QuotaExhausted(f"429 retry-after={retry_after}s: {exc}") from exc
                    wait = min(90.0, (retry_after or 10.0) + 1.0)
                    time.sleep(wait)
                    waited_total += wait
                    continue
                _record(stats, component, t_call, waited_total, None, None, None, "", repr(exc))
                raise

        p_tok, c_tok = _resp_tokens(resp)
        if limiter and entry is not None:
            limiter.settle(entry, (p_tok or 0) + (c_tok or 0))
        text = _resp_text(resp)
        had_choices = isinstance(resp, dict) and "choices" in resp and "message" not in resp
        if shim and had_choices:
            # Reshape OpenAI-style response into the Ollama shape the engine/router expect.
            content = resp["choices"][0].get("message", {}).get("content") or ""
            resp = {**resp, "message": {"role": "assistant", "content": content}}
        _record(
            stats, component, t_call, waited_total, p_tok, c_tok,
            resp.get("model") if isinstance(resp, dict) else spec.model, text, None,
            raw_shape="openai" if had_choices else "ollama",
        )
        return resp

    llm_client.chat = pinned_chat  # all call sites use the module attribute


def _record(stats, component, t_call, waited, p_tok, c_tok, model, text, error, raw_shape=None):  # noqa: ANN001
    if stats is None:
        return
    total = time.perf_counter() - t_call
    keep = 2500 if "verify" in component else 800
    stats["calls"].append(
        {
            "component": component,
            "latency_s": round(total - waited, 3),
            "wait_s": round(waited, 3),
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "model_reported": model,
            "reply_len": len(text),
            "empty_reply": not text.strip(),
            "reply": text[:keep],
            "error": error,
            "raw_shape": raw_shape,
        }
    )


# ----------------------------------------------------------------------------- run


def _new_stats() -> dict[str, Any]:
    return {"calls": []}


def _summarise_stats(stats: dict[str, Any]) -> dict[str, Any]:
    calls = stats["calls"]
    by_comp: dict[str, dict[str, float]] = {}
    for c in calls:
        b = by_comp.setdefault(c["component"], {"calls": 0, "latency_s": 0.0, "errors": 0})
        b["calls"] += 1
        b["latency_s"] = round(b["latency_s"] + c["latency_s"], 3)
        b["errors"] += int(bool(c["error"]))
    return {
        "n_calls": len(calls),
        "n_errors": sum(1 for c in calls if c["error"]),
        "n_empty_replies": sum(1 for c in calls if c["empty_reply"] and not c["error"]),
        "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in calls),
        "completion_tokens": sum(c["completion_tokens"] or 0 for c in calls),
        "wait_s": round(sum(c["wait_s"] for c in calls), 3),
        "by_component": by_comp,
        "calls_detail": calls,
    }


def _converse_once(question: str, session_id: str, message_id: str, steps: list[str]):
    _tls.stats = _new_stats()
    try:
        from conversation.engine import converse

        res = converse(
            session_id=session_id,
            message_id=message_id,
            user_message=question,
            step_callback=steps.append,
        )
        return res, _tls.stats, None
    except Exception as exc:  # noqa: BLE001
        return None, _tls.stats, exc


def cmd_run(args: argparse.Namespace) -> None:
    spec = MODEL_SPECS[args.spec]
    rd = run_dir(args.run_id)
    if not (rd / "sample.jsonl").exists():
        sys.exit("run `prepare` first")
    tag = args.spec + (f"__{args.tag}" if args.tag else "")

    # ---- isolation: must be set BEFORE importing any pipeline module
    work = rd / "work" / tag
    if work.exists() and args.fresh:
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    if not (work / "qdrant").exists():
        shutil.copytree(rd / "snapshots" / "qdrant", work / "qdrant")
    if not (work / "state.db").exists() and (rd / "snapshots" / "state.db").exists():
        shutil.copy(rd / "snapshots" / "state.db", work / "state.db")
    os.environ["QDRANT_PATH"] = str(work / "qdrant")
    os.environ["STATE_DB_PATH"] = str(work / "state.db")
    os.environ["OBSERVABILITY_DB_PATH"] = str(work / "logs.db")
    for k in ("LLM_MODEL", "LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY"):
        os.environ.pop(k, None)
    if str(PIPELINE_ROOT) not in sys.path:
        sys.path.insert(0, str(PIPELINE_ROOT))

    install_pinned_client(spec, shim=not args.no_shim)

    sample = [json.loads(l) for l in (rd / "sample.jsonl").open(encoding="utf-8") if l.strip()]
    if args.categories:
        keep = set(args.categories.split(","))
        sample = [r for r in sample if r["category"] in keep]
    if args.per_category:
        seen_n: dict[str, int] = collections.Counter()
        capped = []
        for r in sample:
            if seen_n[r["category"]] < args.per_category:
                seen_n[r["category"]] += 1
                capped.append(r)
        sample = capped
    if args.limit:
        sample = sample[: args.limit]

    out_path = rd / "results" / f"{tag}.jsonl"
    done = set()
    if out_path.exists():
        for line in out_path.open(encoding="utf-8"):
            try:
                rec = json.loads(line)
                if not rec.get("infra_error"):
                    done.add(rec["question_id"])
            except Exception:  # noqa: BLE001
                pass
    todo = [r for r in sample if r["question_id"] not in done]
    print(f"[{tag}] model={spec.model} provider={spec.provider} shim={not args.no_shim} "
          f"todo={len(todo)} done={len(done)}", flush=True)

    aborted = False
    for i, q in enumerate(todo, 1):
        rec: dict[str, Any] = {}
        for attempt in range(1, args.max_attempts + 1):
            session_id = f"bench-{tag}-{q['question_id']}-a{attempt}-{uuid.uuid4().hex[:6]}"
            message_id = str(uuid.uuid4())
            steps: list[str] = []
            started = time.time()
            t0 = time.perf_counter()
            ex = cf.ThreadPoolExecutor(max_workers=1)
            fut = ex.submit(_converse_once, q["question"], session_id, message_id, steps)
            timed_out = False
            try:
                res, stats, err = fut.result(timeout=args.timeout)
            except cf.TimeoutError:
                res, stats, err, timed_out = None, _new_stats(), None, True
            ex.shutdown(wait=False, cancel_futures=True)
            wall = time.perf_counter() - t0
            llm = _summarise_stats(stats)
            infra = bool(err or timed_out or llm["n_errors"] > 0)
            detail = (
                f"TIMEOUT>{args.timeout}s" if timed_out
                else (f"{type(err).__name__}: {err}" if err else
                      ("; ".join(c["error"] for c in llm["calls_detail"] if c["error"])[:600] or None))
            )
            rec = {
                "run_id": args.run_id, "spec": args.spec, "tag": tag, "model": spec.model,
                "question_id": q["question_id"], "category": q["category"],
                "expected_behavior": q["expected_behavior"], "question": q["question"],
                "attempt": attempt, "infra_error": infra, "infra_error_detail": detail,
                "shim": not args.no_shim, "started_at": started,
                "wall_s": round(wall, 2), "wait_s": llm["wait_s"],
                "net_s": round(wall - llm["wait_s"], 2),
                "steps": steps, "llm": llm,
            }
            if res is not None:
                rd_ = res.to_dict()
                rec.update(
                    outcome_type=rd_["outcome_type"], answer=rd_["answer"],
                    citations=rd_["citations"], retrieved=rd_["retrieved"],
                    flags=rd_["flags"], pending=rd_["pending"],
                    domains_answered=rd_["domains_answered"], timings=rd_["timings"],
                    trace_id=rd_["trace_id"],
                    sentence_verdicts=rd_.get("sentence_verdicts", []),
                )
            if isinstance(err, QuotaExhausted):
                aborted = True
            if not infra or aborted:
                break
            time.sleep(min(30, 5 * attempt))
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            fh.flush()

        tot = len(sample)
        cur = len(done) + i
        pct = (cur / tot) * 100.0
        bar_len = 16
        filled = int(bar_len * cur / tot)
        bar = "█" * filled + "░" * (bar_len - filled)
        n_unsupp = sum(1 for sv in rec.get("sentence_verdicts", []) if sv.get("verdict") == "unsupported")
        print(
            f"[{tag}] [{bar}] {cur:>4}/{tot} ({pct:>5.1f}%) | {q['category'][:14]:14s} | "
            f"outcome={rec.get('outcome_type')} unsupp={n_unsupp} net={rec['net_s']}s :: {q['question'][:55]}",
            flush=True,
        )
        if aborted:
            print(f"[{tag}] ABORTED: provider quota exhausted; re-run later to resume.", flush=True)
            break

    print(f"[{tag}] finished -> {out_path}", flush=True)


def cmd_verify(args: argparse.Namespace) -> None:
    """Confirm the benchmark did not mutate any protected shared file."""
    rd = run_dir(args.run_id)
    man = json.loads((rd / "manifest.json").read_text())
    report = {}
    for p, before in man["protected_hashes_before"].items():
        report[p] = {"before": before, "after": sha256_file(Path(p)), "unchanged": before == sha256_file(Path(p))}
    live = PIPELINE_ROOT / "data" / "state.db"
    report[str(live)] = {
        "before": man["live_state_db_sha256_before"], "after": sha256_file(live),
        "unchanged": man["live_state_db_sha256_before"] == sha256_file(live),
        "note": "live state.db may legitimately change if the webapp is used meanwhile",
    }
    (rd / "isolation_check.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--run-id", required=True)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--n-answerable", type=int, default=36)
    p.add_argument("--n-cross", type=int, default=12)
    p.add_argument("--n-unanswerable", type=int, default=12)
    p.add_argument("--n-irrelevant", type=int, default=12)
    p.add_argument("--n-misguided", type=int, default=12)
    p.add_argument("--all", action="store_true", help="Include all 1425 queries without sampling")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_prepare)

    r = sub.add_parser("run")
    r.add_argument("--run-id", required=True)
    r.add_argument("--spec", required=True, choices=sorted(MODEL_SPECS))
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--per-category", type=int, default=0, help="cap questions per category (smoke tests)")
    r.add_argument("--categories", default="")
    r.add_argument("--timeout", type=int, default=900, help="per-question wall-clock cap (s)")
    r.add_argument("--max-attempts", type=int, default=3)
    r.add_argument("--no-shim", action="store_true",
                   help="do NOT reshape OpenAI-style responses (shows stock-pipeline behaviour)")
    r.add_argument("--tag", default="")
    r.add_argument("--fresh", action="store_true", help="recreate this model's isolated work dir")
    r.set_defaults(fn=cmd_run)

    v = sub.add_parser("verify")
    v.add_argument("--run-id", required=True)
    v.set_defaults(fn=cmd_verify)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
