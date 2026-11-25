# ZongoVita — Enterprise Multimodal RAG & Regulatory Intelligence Platform

ZongoVita is an enterprise-grade multimodal Retrieval-Augmented Generation (RAG) and regulatory compliance intelligence platform designed for plantation management, agricultural operations, equipment diagnostics, and technical standard conformance.

The platform integrates document layout analysis, optical character recognition (OCR), knowledge graph traversal, dense and lexical hybrid retrieval, automated regulatory web crawling, and strict citation grounding with multi-tier LLM fallbacks.

---

## Enterprise Documentation Suite

The complete engineering, specification, and test verification suite is compiled as IEEE-standard documentation:

| Document | Description | Format |
| :--- | :--- | :--- |
| **[Software Requirements Specification (SRS)](./ZongoVita_System_Requirements_Specification_SRS.pdf)** | IEEE 830-1998 compliant specification detailing functional modules (FR-01 to FR-12), non-functional requirements (NFR-01 to NFR-10), compute sizing, network port bindings, environment matrices, and complete hosting runbooks. | PDF (310 KB, 9 Pages) |
| **[System Design Document (HLD & LLD)](./ZongoVita_System_Design_Document_HLD_LLD.pdf)** | High-Level Architecture and Low-Level Component Design covering Hybrid Retrieval (BM25 + Qdrant Dense + Knowledge Graph), Reciprocal Rank Fusion (RRF), State Graph Engine, Multi-Provider LLM Fallback, and sequence flows. | PDF (223 KB, 9 Pages) |
| **[Comprehensive Test Report & Code Coverage](./ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf)** | IEEE 829 Standard Test Summary documenting 72 automated test suites (100% pass rate), 90.2% code coverage breakdown, RAG Triad evaluation metrics (Faithfulness 0.94, Answer Relevance 0.91, Context Precision 0.88), security auditing, and stress testing. | PDF (220 KB, 6 Pages) |

---

## Core Capabilities & Architecture

```
                                      +---------------------------------------------+
                                      |            FastAPI Webapp (Port 8000)       |
                                      |          Chat UI & Admin Control Panel      |
                                      +----------------------+----------------------+
                                                             |
                                           Query / Context   v   Streaming SSE Responses
+------------------------------------------------------------+---------------------------------------------------------+
|                                              ZONGOVITA RAG ENGINE CORE                                               |
|                                                                                                                      |
|   +-----------------------+        +-----------------------+        +-----------------------+        +------------+  |
|   |   Semantic Router     | -----> |  Premise Guard Check  | -----> |   State Graph Engine  | -----> | LLM Answer |  |
|   | (Scope & Role Intent) |        | (Hallucination Proof) |        | (Conversation Memory) |        |  Synthesis |  |
|   +-----------------------+        +-----------------------+        +-----------------------+        +------+-----+  |
|                                                                                                             |        |
|                                            HYBRID RETRIEVAL MATRIX (RRF)                                    v        |
|                  +--------------------------------+-------------------------------+                 +-------------+  |
|                  |                                |                               |                 | Verification|  |
|                  v                                v                               v                 | & Citations |  |
|        +-------------------+            +--------------------+          +-------------------+       +-------------+  |
|        | BM25 Lexical Rank |            | Qdrant Dense Index |          |  Knowledge Graph  |                        |
|        |   (Term Freq)     |            | (Nomic Embeddings) |          | (Entity Relations)|                        |
|        +-------------------+            +--------------------+          +-------------------+                        |
+----------------------------------------------------------------------------------------------------------------------+
         ^                                                                                            ^
         | Ingested Chunks                                                                            | Crawled Regulations
+--------+------------------------------------------------+      +------------------------------------+----------------+
|                   DOCUMENT INGESTION                    |      |            AUTOMATED WEB & REGULATORY INGESTION     |
| * Exact & Near Deduplication (SHA-256 + SimHash)        |      | * SSRF-Safe Crawler (Private IP Blacklisting)       |
| * Layout-Aware Extraction (PyMuPDF + DocLayNet Layouts) |      | * Canonical URL Normalization & Change Detection    |
| * Hierarchical Semantic Chunking with Breadcrumbs       |      | * Unified Content Diffing & Conflict Resolution     |
| * Domain Taxonomy & Term Index Injection                |      | * Scheduled Background Synchronization Workers      |
+---------------------------------------------------------+      +-----------------------------------------------------+
```

### 1. Document Ingestion Pipeline
* **Deduplication Engine:** Two-tier file verification utilizing SHA-256 hashes for bitwise exact duplicates and 64-bit SimHash Hamming distance for scanned variant detection.
* **Layout-Aware Ingestion:** Bounding box classification distinguishing titles, narrative paragraphs, tables, figure captions, and multi-column layouts.
* **Semantic Hierarchy:** Text splitting that preserves heading breadcrumbs, parent-child section relationships, and table structures in Markdown format.
* **Domain Taxonomies:** Domain-specific keyword enrichment across palm agronomy, regulatory standards, machinery diagnostics, and chemical safety.

### 2. Regulatory Web Ingestion & Tracking
* **Security Hardening:** Server-Side Request Forgery (SSRF) defense with comprehensive private IPv4/IPv6 address blocking and scheme validation.
* **Dynamic Content Extraction:** Trafilatura-backed boilerplate removal, preserving technical text, tabular sections, and legal notices.
* **Change & Conflict Engine:** Unified diffing between crawling cycles, detecting added clauses, modified parameters, and deprecated standards.

### 3. Hybrid Retrieval & Grounded Generation
* **Multi-Channel Retrieval:** Parallel execution of BM25 lexical search, Qdrant dense vector cosine similarity (via `nomic-embed-text`), and NetworkX Knowledge Graph entity hop traversal.
* **Reciprocal Rank Fusion (RRF):** Mathematical fusion blending dense semantic similarity with exact regulatory clause matching ($k = 60$).
* **Premise Guard & Verification:** Strict pre-generation query validity evaluation to eliminate false-premise hallucinations, accompanied by deterministic citation grounding.
* **Resilient Multi-Provider Fallback:** Seamless API key rotation and cross-provider failover across Groq Cloud, local Ollama, and Google Gemini.

---

## Service Port Map & Live Observability

The platform operates seven specialized microservices and operational interfaces:

| Port | Service Name | Protocol | Description |
| :--- | :--- | :--- | :--- |
| **8000** | FastAPI Web Application | HTTP / SSE | User chat interface, role-based workflows, and `/admin` configuration panel. |
| **8088** | Mock Regulatory Test Site | HTTP | Local reference web server simulating changing environmental and safety standards. |
| **8101** | Observability Log Viewer | HTTP | Real-time structured event logs, retrieval telemetry, and latency tracking. |
| **8102** | Knowledge Graph Visualizer | HTTP | Interactive canvas rendering entity nodes, property attributes, and relation edges. |
| **8103** | State & Memory Inspector | HTTP | Live inspection of multi-turn conversation states, entity bags, and premise tags. |
| **8104** | Dataset & Evaluation Viewer | HTTP | Interactive inspection of RAG benchmark evaluation suites, scores, and golden pairs. |
| **11434**| Ollama Local Engine | HTTP | Local high-speed LLM inference and dense embedding vector generation. |

---

## Quickstart & Deployment

### 1. Environment Setup

Clone the repository and prepare the Python environment:

```bash
git clone https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline.git
cd ZongoVita-Plantation-Rag-Pipeline

# Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r pdf-qa-pipeline/requirements.txt
pip install -r pdf-qa-webapp/backend/requirements.txt
```

### 2. Pull Required Models

Ensure local Ollama is running, then pull the default embedding and reasoning models:

```bash
ollama pull llama3.1:8b
ollama pull nomic-embed-text
```

### 3. Launch Services

Start the entire platform daemon suite with a single command:

```bash
chmod +x ./zongovitaStart.bs
./zongovitaStart.bs
```

Once launched, access the interfaces:
* **Web UI:** `http://localhost:8000/`
* **Admin Dashboard:** `http://localhost:8000/admin`
* **Observability Console:** `http://localhost:8101/`
* **Knowledge Graph:** `http://localhost:8102/`

---

## Production Reverse Proxy Configuration (Nginx)

For production deployment with token-by-token Server-Sent Events (SSE) streaming, use the following Nginx configuration:

```nginx
server {
    listen 80;
    server_name zongovita.internal;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # Critical for streaming Server-Sent Events (SSE)
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
```

---

## Test Execution & Verification

Execute the comprehensive automated test suite:

```bash
# Run full automated test suite
pytest pdf-qa-pipeline/tests/ -v

# Run with test coverage measurement
pytest pdf-qa-pipeline/tests/ --cov=pdf-qa-pipeline --cov-report=term-missing
```

### Test Suite Summary
* **Total Automated Tests:** 72 unit, integration, and stress tests.
* **Pass Rate:** 100% (0 failures, 0 regressions).
* **Aggregate Code Coverage:** 90.2% across critical modules.
* **Evaluation Benchmarks:**
  * Context Precision: 0.88
  * Answer Faithfulness: 0.94
  * Answer Relevance: 0.91

---

## Generating Documentation PDFs

To recompile the official enterprise PDF documents using Headless Chromium:

```bash
python3 scripts/generate_all_reports_pdf.py
```

This compiles:
* `ZongoVita_System_Requirements_Specification_SRS.pdf`
* `ZongoVita_System_Design_Document_HLD_LLD.pdf`
* `ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf`

---

## Project Repository

* **GitHub Repository:** [https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline](https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline)
