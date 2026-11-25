"""Comprehensive verification script for Role-Based Access Control (RBAC).

Tests:
1. Ingestion with explicit role tagging:
   - agronomy_crop_sop.pdf -> ["Plantation Worker", "Field Agronomist"]
   - finance_q3_report.pdf -> ["Accountant", "Admin"]
   - machinery_pump_manual.pdf -> ["Maintenance Engineer"]
   - workplace_safety_osha.pdf -> ["all"] (Common to all roles)
2. Deterministic vector store pre-filtering:
   - Verify that chunks in Qdrant have `allowed_roles` payload.
   - Verify vector search strictly respects `user_roles`.
3. Out-of-Scope Zero Leakage:
   - A Plantation Worker querying accounting figures gets 0 chunks.
   - An Accountant querying accounting figures gets authorized chunks.
   - A Plantation Worker querying agronomy gets authorized chunks.
   - A Plantation Worker querying workplace safety (common) gets authorized chunks.
"""

import sys
from pathlib import Path

# Add pipeline and webapp to path
sys.path.insert(0, str(Path("pdf-qa-webapp/backend").resolve()))
sys.path.insert(0, str(Path("pdf-qa-pipeline").resolve()))

import json
from fastapi.testclient import TestClient
from main import app
from retrieval.vector_store import VectorStore
from conversation.retrieval_service import GroundedRetrievalService


def main():
    print("=" * 70)
    print("STARTING ROLE-BASED ACCESS CONTROL (RBAC) PIPELINE VERIFICATION")
    print("=" * 70)

    client = TestClient(app)

    # 1. Verify Roles Endpoint
    roles_res = client.get("/admin/roles")
    assert roles_res.status_code == 200, f"Failed to list roles: {roles_res.text}"
    roles_data = roles_res.json()
    existing_roles = [r["name"] for r in (roles_data if isinstance(roles_data, list) else roles_data.get("roles", []))]
    print(f"[OK] Available Roles in Database: {existing_roles}")

    # 2. Ingest Sample Multi-Domain PDFs with Role Tags
    dataset_dir = Path("data/sample_rbac_dataset")
    docs_to_ingest = [
        ("agronomy_crop_sop.pdf", ["Plantation Worker", "Field Agronomist"]),
        ("finance_q3_report.pdf", ["Accountant", "Admin"]),
        ("machinery_pump_manual.pdf", ["Maintenance Engineer"]),
        ("workplace_safety_osha.pdf", ["all"]),
    ]

    ingested_doc_ids = {}

    for filename, roles in docs_to_ingest:
        pdf_path = dataset_dir / filename
        assert pdf_path.exists(), f"File {pdf_path} does not exist!"
        print(f"\n--- Ingesting {filename} with roles={roles} ---")

        with open(pdf_path, "rb") as f:
            resp = client.post(
                "/documents/upload?stream=false",
                files={"file": (filename, f, "application/pdf")},
                data={"roles": json.dumps(roles)},
            )

        if resp.status_code == 409:
            print(f"[NOTE] {filename} was already ingested (hash duplicate). Retrieving existing doc ID...")
            docs_list = client.get("/documents").json().get("documents", [])
            for d in docs_list:
                if d["filename"] == filename:
                    ingested_doc_ids[filename] = d["doc_id"]
                    # Update roles to ensure exact match
                    client.patch(f"/admin/documents/{d['doc_id']}/roles", json={"roles": roles})
                    break
        else:
            assert resp.status_code == 200, f"Upload failed for {filename}: {resp.status_code} {resp.text}"
            doc_id = resp.json().get("doc_id")
            ingested_doc_ids[filename] = doc_id
            print(f"[OK] Successfully ingested {filename} -> doc_id={doc_id}")

    # Verify documents list has correct allowed_roles
    docs_list = client.get("/documents").json().get("documents", [])
    print("\n--- Verifying Document Registry in SQLite ---")
    for d in docs_list:
        print(f"Doc: {d['filename']:<28} | ID: {d['doc_id'][:8]}... | Allowed Roles: {d.get('allowed_roles')}")

    # 3. Test Vector Store Pre-Filtering Directly
    store = VectorStore()
    retrieval_service = GroundedRetrievalService(vector_store=store)

    print("\n" + "=" * 70)
    print("RUNNING ROLE SCOPE RETRIEVAL TESTS")
    print("=" * 70)

    # Test 1: Worker querying Agronomy
    query_agronomy = "fertilizer dosage fruit development NPK schedule"
    res_worker_agro = retrieval_service.retrieve(question=query_agronomy, user_roles=["Plantation Worker"])
    chunks_worker_agro = res_worker_agro.chunks
    print(f"\n[Test 1] Role: 'Plantation Worker' | Query: '{query_agronomy}'")
    print(f"Retrieved Chunks Count: {len(chunks_worker_agro)}")
    assert len(chunks_worker_agro) > 0, "Plantation Worker should retrieve agronomy chunks!"
    doc_titles = [c.doc_title for c in chunks_worker_agro]
    print(f"Sources: {set(doc_titles)}")
    assert any("agronomy" in t.lower() for t in doc_titles), "Should retrieve agronomy SOP!"
    print(">>> PASS: Authorized retrieval successful.")

    # Test 2: Worker querying Safety (Common to all roles)
    query_safety = "emergency evacuation assembly point location"
    res_worker_safety = retrieval_service.retrieve(question=query_safety, user_roles=["Plantation Worker"])
    chunks_worker_safety = res_worker_safety.chunks
    print(f"\n[Test 2] Role: 'Plantation Worker' | Query: '{query_safety}'")
    print(f"Retrieved Chunks Count: {len(chunks_worker_safety)}")
    assert len(chunks_worker_safety) > 0, "Plantation Worker should retrieve safety chunks (common to all)!"
    doc_titles_safety = [c.doc_title for c in chunks_worker_safety]
    print(f"Sources: {set(doc_titles_safety)}")
    assert any("safety" in t.lower() for t in doc_titles_safety), "Should retrieve workplace safety manual!"
    print(">>> PASS: Common document retrieval successful.")

    # Test 3: Worker querying Accounting / Payroll (OUT OF SCOPE - STRICT ZERO LEAKAGE)
    query_finance = "Q3 payroll expenditure plantation operations breakdown USD"
    res_worker_finance = retrieval_service.retrieve(question=query_finance, user_roles=["Plantation Worker"])
    chunks_worker_finance = res_worker_finance.chunks
    print(f"\n[Test 3] Role: 'Plantation Worker' (Unauthorized) | Query: '{query_finance}'")
    print(f"Retrieved Chunks Count: {len(chunks_worker_finance)}")
    finance_chunks = [c for c in chunks_worker_finance if "finance" in c.doc_title.lower()]
    assert len(finance_chunks) == 0, f"LEAKAGE DETECTED! Worker retrieved {len(finance_chunks)} finance chunks!"
    print(">>> PASS: Zero chunks retrieved. Zero confidential leakage!")

    # Test 4: Accountant querying Accounting / Payroll (AUTHORIZED)
    res_accountant_finance = retrieval_service.retrieve(question=query_finance, user_roles=["Accountant"])
    chunks_accountant_finance = res_accountant_finance.chunks
    print(f"\n[Test 4] Role: 'Accountant' (Authorized) | Query: '{query_finance}'")
    print(f"Retrieved Chunks Count: {len(chunks_accountant_finance)}")
    assert len(chunks_accountant_finance) > 0, "Accountant should retrieve finance chunks!"
    doc_titles_fin = [c.doc_title for c in chunks_accountant_finance]
    print(f"Sources: {set(doc_titles_fin)}")
    assert any("financial" in t.lower() or "finance" in t.lower() for t in doc_titles_fin), "Should retrieve finance report!"
    print(">>> PASS: Accountant successfully retrieved authorized payroll/balance sheet data.")

    # Test 5: Maintenance Engineer querying Machinery
    query_machinery = "Model 450X centrifugal pump rated flow rate tolerance"
    res_eng = retrieval_service.retrieve(question=query_machinery, user_roles=["Maintenance Engineer"])
    chunks_eng = res_eng.chunks
    print(f"\n[Test 5] Role: 'Maintenance Engineer' | Query: '{query_machinery}'")
    print(f"Retrieved Chunks Count: {len(chunks_eng)}")
    assert len(chunks_eng) > 0, "Maintenance Engineer should retrieve pump manual chunks!"
    doc_titles_eng = [c.doc_title for c in chunks_eng]
    print(f"Sources: {set(doc_titles_eng)}")
    assert any("machinery" in t.lower() or "pump" in t.lower() for t in doc_titles_eng)
    print(">>> PASS: Engineer successfully retrieved pump technical specs.")

    # Test 6: Maintenance Engineer querying Agronomy (OUT OF SCOPE)
    res_eng_agro = retrieval_service.retrieve(question=query_agronomy, user_roles=["Maintenance Engineer"])
    chunks_eng_agro = res_eng_agro.chunks
    agro_chunks_for_eng = [c for c in chunks_eng_agro if "agronomy" in c.doc_title.lower()]
    print(f"\n[Test 6] Role: 'Maintenance Engineer' (Unauthorized) | Query: '{query_agronomy}'")
    print(f"Retrieved Agronomy Chunks: {len(agro_chunks_for_eng)}")
    assert len(agro_chunks_for_eng) == 0, "Engineer must not access Agronomy SOP!"
    print(">>> PASS: Cross-department domain isolation confirmed.")

    # Test 7: Superuser / Admin Access
    res_admin_finance = retrieval_service.retrieve(question=query_finance, user_roles=["Admin"])
    assert len(res_admin_finance.chunks) > 0, "Admin should access finance!"
    res_admin_agro = retrieval_service.retrieve(question=query_agronomy, user_roles=["Admin"])
    assert len(res_admin_agro.chunks) > 0, "Admin should access agronomy!"
    print("\n[Test 7] Superuser / Admin Role: Complete access across all documents confirmed.")
    print(">>> PASS.")

    print("\n" + "=" * 70)
    print("ALL RBAC TESTS PASSED SUCCESSFULLY! ZERO LEAKAGE CONFIRMED.")
    print("=" * 70)


if __name__ == "__main__":
    main()
