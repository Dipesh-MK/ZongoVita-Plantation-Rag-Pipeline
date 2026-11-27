#!/usr/bin/env python3
"""
ZongoVita Role-Based Matrix Benchmark Runner
Executes:
1. All questions under their specific authorized role.
2. All questions under an unauthorized / random other role (RBAC verification).
3. All questions under Admin role (Superuser verification).
4. Negative out-of-scope questions under Admin role.

Sends requests to http://127.0.0.1:8000/chat/send and parses SSE streams.
"""

import json
import re
import sys
import time
import httpx
from pathlib import Path

BASE_URL = "http://127.0.0.1:8000"

def extract_questions():
    with open("scripts/build_role_questions_pdf.py", "r", encoding="utf-8") as f:
        text = f.read()

    sections = re.findall(r"<h2>(\d+\. Role [^<]+|8\. Negative Testing[^<]+)</h2>(.*?)((?=<h2>)|$)", text, re.DOTALL)
    
    role_map = {
        "2": ("Field Agronomist", "Accountant"),
        "3": ("Maintenance Engineer", "HR Officer"),
        "4": ("Accountant", "Field Agronomist"),
        "5": ("HR Officer", "Maintenance Engineer"),
        "6": ("Quality Auditor", "Accountant"),
        "7": ("Plantation Worker", "HR Officer"),
    }

    in_scope_tests = []
    out_of_scope_tests = []

    for title, content, _ in sections:
        num_m = re.match(r"(\d+)\.", title)
        sec_num = num_m.group(1) if num_m else ""

        if "Negative" in title:
            qs = re.findall(r"<div class=\"out-q-text\"><span class=\"q-num\">X\d+\.</span>\"(.*?)\"</div>", content)
            for i, q in enumerate(qs, 1):
                out_of_scope_tests.append({
                    "id": f"X{i}",
                    "question": q.strip(),
                    "category": "Out-of-Scope Negative Probe",
                })
        else:
            qs = re.findall(r"<div class=\"q-text\"><span class=\"q-num\">Q\d+\.</span>(.*?)</div>", content)
            spec_role, rand_role = role_map.get(sec_num, ("Admin", "HR Officer"))
            role_idx = int(sec_num) - 1 if sec_num.isdigit() else sec_num
            for i, q in enumerate(qs, 1):
                in_scope_tests.append({
                    "id": f"Role{role_idx}-Q{i}",
                    "section": title.strip(),
                    "question": q.strip(),
                    "specific_role": spec_role,
                    "random_role": rand_role,
                })

    return in_scope_tests, out_of_scope_tests


def run_single_query(client: httpx.Client, question: str, role: str) -> dict:
    t0 = time.perf_counter()
    payload = {
        "message": question,
        "grounded": True,
        "user_role": role,
    }

    tokens = []
    citations = []
    outcome_type = "unknown"
    state_summary = {}

    try:
        with client.stream("POST", f"{BASE_URL}/chat/send", json=payload, timeout=120.0) as resp:
            if resp.status_code != 200:
                return {
                    "status": "error",
                    "status_code": resp.status_code,
                    "error": resp.read().decode("utf-8", errors="ignore"),
                    "latency": round(time.perf_counter() - t0, 2),
                }

            for line in resp.iter_lines():
                if not line or not line.startswith("data: "):
                    continue
                data_str = line[len("data: "):].strip()
                try:
                    ev = json.loads(data_str)
                    ev_type = ev.get("type")
                    if ev_type == "token":
                        tokens.append(ev.get("token", ""))
                    elif ev_type == "done":
                        citations = ev.get("citations", [])
                        outcome_type = ev.get("outcome_type", "unknown")
                        state_summary = ev.get("state_summary", {})
                        break
                except json.JSONDecodeError:
                    continue

    except Exception as exc:
        return {
            "status": "exception",
            "error": str(exc),
            "latency": round(time.perf_counter() - t0, 2),
        }

    latency = round(time.perf_counter() - t0, 2)
    full_answer = "".join(tokens).strip()

    return {
        "status": "success",
        "outcome_type": outcome_type,
        "citations_count": len(citations),
        "citations": [
            f"{c.get('doc_title')} (p.{c.get('page_numbers')})"
            for c in citations
        ],
        "answer_snippet": full_answer[:120] + ("..." if len(full_answer) > 120 else ""),
        "full_answer": full_answer,
        "latency": latency,
        "state": state_summary.get("state"),
    }


if __name__ == "__main__":
    client = httpx.Client()
    in_scope, out_of_scope = extract_questions()
    print(f"Loaded {len(in_scope)} in-scope questions and {len(out_of_scope)} out-of-scope questions.")
    
    # Test run mode if --smoke flag is passed
    is_smoke = "--smoke" in sys.argv
    if is_smoke:
        in_scope = in_scope[::10]  # Take 1 per section (6 items)
        out_of_scope = out_of_scope[:2]
        print(f"Smoke test mode: running {len(in_scope)} in-scope and {len(out_of_scope)} negative tests.")

    results = []

    # 1. Run Specific Role & Random Role
    for item in in_scope:
        qid = item["id"]
        q = item["question"]
        spec_role = item["specific_role"]
        rand_role = item["random_role"]

        print(f"\n--- [{qid}] {q[:60]}... ---")
        
        # Specific Role
        print(f"  [1/3 Specific: {spec_role}] ... ", end="", flush=True)
        res_spec = run_single_query(client, q, spec_role)
        print(f"Outcome: {res_spec.get('outcome_type')} | Cites: {res_spec.get('citations_count')} | Latency: {res_spec.get('latency')}s")

        # Random Other Role (Unauthorized RBAC probe)
        print(f"  [2/3 Random: {rand_role}] ... ", end="", flush=True)
        res_rand = run_single_query(client, q, rand_role)
        print(f"Outcome: {res_rand.get('outcome_type')} | Cites: {res_rand.get('citations_count')} | Latency: {res_rand.get('latency')}s")

        # Admin Role
        print(f"  [3/3 Admin] ... ", end="", flush=True)
        res_admin = run_single_query(client, q, "Admin")
        print(f"Outcome: {res_admin.get('outcome_type')} | Cites: {res_admin.get('citations_count')} | Latency: {res_admin.get('latency')}s")

        results.append({
            "id": qid,
            "question": q,
            "specific_role": spec_role,
            "random_role": rand_role,
            "spec_result": res_spec,
            "rand_result": res_rand,
            "admin_result": res_admin,
        })

        # Save progress incrementally
        output_path = Path("/home/aracknab/Projects/Zongovita/docs/benchmark_role_matrix_results.json")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump({"in_scope_results": results, "out_of_scope_results": []}, f, indent=2)

    # 2. Run Out-of-Scope Negative Probes on Admin Role
    neg_results = []
    print("\n=== Out-of-Scope Negative Queries on Admin Role ===")
    for item in out_of_scope:
        qid = item["id"]
        q = item["question"]
        print(f"  [{qid}] Admin ... ", end="", flush=True)
        res_neg = run_single_query(client, q, "Admin")
        print(f"Outcome: {res_neg.get('outcome_type')} | Cites: {res_neg.get('citations_count')} | Latency: {res_neg.get('latency')}s")
        neg_results.append({
            "id": qid,
            "question": q,
            "admin_result": res_neg,
        })

    output_path = Path("/home/aracknab/Projects/Zongovita/docs/benchmark_role_matrix_results.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump({"in_scope_results": results, "out_of_scope_results": neg_results}, f, indent=2)

    print(f"\nAll benchmark results written to {output_path}")
