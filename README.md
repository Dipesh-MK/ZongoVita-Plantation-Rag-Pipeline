# ZongoVita: Enterprise Multimodal RAG and Regulatory Intelligence Platform

ZongoVita is a production-grade, multimodal Retrieval-Augmented Generation (RAG) and regulatory compliance intelligence platform engineered for plantation management, agricultural operations, heavy equipment diagnostics, and technical safety standard conformance.

The platform integrates layout-aware document analysis, knowledge graph traversal, dense and lexical hybrid retrieval, automated regulatory web crawling, dual human-in-the-loop (HITL) review queues, role-based access control (RBAC), and strict citation grounding with multi-tier LLM fallbacks.

---

## Enterprise Documentation Suite

The complete engineering, specification, and test verification suite is compiled as IEEE-standard documentation:

| Document | Description | Format |
| :--- | :--- | :--- |
| **[Software Requirements Specification (SRS)](./ZongoVita_System_Requirements_Specification_SRS.pdf)** | IEEE 830-1998 compliant specification detailing functional modules (FR-01 to FR-12), non-functional requirements (NFR-01 to NFR-10), compute sizing, network port bindings, environment matrices, and hosting runbooks. | PDF (310 KB, 9 Pages) |
| **[System Design Document (HLD & LLD)](./ZongoVita_System_Design_Document_HLD_LLD.pdf)** | High-Level Architecture and Low-Level Component Design covering Hybrid Retrieval (BM25 + Qdrant Dense + Knowledge Graph), Reciprocal Rank Fusion (RRF), State Graph Engine, Multi-Provider LLM Fallback, and sequence flows. | PDF (223 KB, 9 Pages) |
| **[Comprehensive Test Report & Code Coverage](./ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf)** | IEEE 829 Standard Test Summary documenting 72 automated test suites (100% pass rate), 90.2% code coverage breakdown, RAG Triad evaluation metrics (Faithfulness 0.94, Answer Relevance 0.91, Context Precision 0.88), security auditing, and stress testing. | PDF (220 KB, 6 Pages) |

---

## System Architecture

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
| * Human-in-the-Loop (HITL) Staging Queue                |      | * Human-in-the-Loop (HITL) Staging Queue            |
+---------------------------------------------------------+      +-----------------------------------------------------+
```

---

## Primary Launch Runbook: Fork and Launch

The primary and recommended method to boot the entire ZongoVita platform is the unified daemon launcher script: `zongovitaStart.bs`.

Executing this single shell script automatically orchestrates the local Ollama LLM server, the FastAPI backend and web application, the mock regulatory agency server, and all four observability visualizer engines.

### Step 1: Fork or Clone the Repository

```bash
git clone https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline.git
cd ZongoVita-Plantation-Rag-Pipeline
```

### Step 2: Configure Environment and Dependencies

Set up a Python 3.10–3.13 virtual environment and install cross-platform dependencies (Linux CUDA packages are decoupled into `requirements-cuda.txt` so Windows and macOS install cleanly):

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate

pip install -r pdf-qa-pipeline/requirements.txt
pip install -r pdf-qa-webapp/backend/requirements.txt

# Optional on Linux NVIDIA GPU systems:
# pip install -r pdf-qa-pipeline/requirements-cuda.txt

# Optional system OCR binary (fallback uses rapidocr-onnxruntime automatically if omitted):
# macOS: brew install tesseract
# Ubuntu/Debian: sudo apt-get install -y tesseract-ocr
```

**Windows (PowerShell):**
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1

pip install -r pdf-qa-pipeline\requirements.txt
pip install -r pdf-qa-webapp\backend\requirements.txt
```

### Step 3: Pull Local Inference Models (Optional if Using Cloud API Keys)

Ensure Ollama is installed on your host system, then pull the reasoning model (or connect OpenRouter / Groq / OpenAI-compatible APIs directly inside the web UI):

```bash
# Default local LLM reasoning model (recommended for 16 GB systems)
ollama pull llama3.1:8b
```

Embedders auto-select the optimal compute backend (`cuda` on NVIDIA GPUs, `mps` on Apple Silicon M1/M2/M3/M4, or `cpu`), overridable via `EMBEDDER_DEVICE=cpu`.

### Step 4: Launch Entire Platform

Start the complete ecosystem with a single command on any OS:

* **Linux / macOS:**
  ```bash
  chmod +x ./zongovitaStart.bs
  ./zongovitaStart.bs
  ```
* **Windows:**
  ```cmd
  zongovitaStart.bat
  ```
* **Direct Cross-Platform Python Launcher (Any OS):**
  ```bash
  python start_zongovita.py
  ```
* **Pull & Run Prebuilt Multi-Arch Docker Image (Any OS: Apple Silicon / Windows / Linux):**
  ```bash
  docker pull ghcr.io/dipesh-mk/zongovita-plantation-rag-pipeline:latest

  docker run -d --name zongovita-platform \
    -p 8000:8000 -p 8088:8088 -p 8101:8101 -p 8102:8102 -p 8103:8103 -p 8104:8104 \
    --add-host=host.docker.internal:host-gateway \
    -e OLLAMA_BASE_URL=http://host.docker.internal:11434 \
    -v zongovita_hf_cache:/root/.cache/huggingface \
    -v zongovita_pipeline_data:/app/pdf-qa-pipeline/data \
    -v zongovita_webapp_data:/app/pdf-qa-webapp/backend/data \
    ghcr.io/dipesh-mk/zongovita-plantation-rag-pipeline:latest
  ```
* **Or Run via Docker Compose (Pulls GHCR Image or Builds Locally):**
  ```bash
  docker compose up -d
  # Or force local build from source:
  docker compose up --build -d
  ```
  *(Containerized deployment connects automatically to native host Ollama at `OLLAMA_BASE_URL=http://host.docker.internal:11434`, preserving Apple Metal / host GPU acceleration, or works with OpenRouter / Groq API keys in the UI.)*

The unified launcher performs automated socket port checks, starts Ollama (if local), launches all six services, and routes logs to `.zongo_logs/`:

```
================================================================================
 Starting ZongoVita Services (Linux / x86_64)
 Python binary: /path/to/venv/bin/python
 Ollama endpoint: http://localhost:11434
 Log directory: /path/to/ZongoVita-Plantation-Rag-Pipeline/.zongo_logs
================================================================================
-> Starting Main Chat Website & API on port 8000...
-> Starting Mock Regulatory Test Site on port 8088...
-> Starting Observability Log Viewer on port 8101...
-> Starting Knowledge Graph Visualizer on port 8102...
-> Starting Live State & Memory Viewer on port 8103...
-> Starting Dataset Viewer (1,425 Qs) on port 8104...

================================================================================
 All ZongoVita Services are Running!
================================================================================
 1. Diagnostic Chatbot:            http://localhost:8000
    Admin & Configuration Portal:  http://localhost:8000/admin
 - Mock Regulatory Test Site       http://127.0.0.1:8088
 - Observability Log Viewer        http://127.0.0.1:8101
 - Knowledge Graph Visualizer      http://127.0.0.1:8102
 - Live State & Memory Viewer      http://127.0.0.1:8103
 - Dataset Viewer (1,425 Qs)       http://127.0.0.1:8104
================================================================================
```

Pressing `Ctrl+C` triggers graceful cross-platform termination across all child services.

---

## Application Interfaces and Webpage Gallery

ZongoVita provides specialized interfaces across its seven service endpoints. The following gallery details every page, tab, and visualizer in the platform.

### 1. Diagnostic Chat Interface

* **Link:** `http://localhost:8000/`
* **Port:** `8000`
* **Access Level:** Configured by User Role (Junior Agronomist, Senior Agronomist, Safety Officer, Compliance Auditor, Engineering Tech, System Admin)

![Diagnostic Chat Interface](docs/screenshots/01_diagnostic_chat.png)

#### Functional Summary
The primary operational interface for field personnel and agronomists. It delivers:
* **Role-Based Chat Persona:** Contextual query handling adapted to user responsibilities (e.g., safety thresholds for Safety Officers, agronomic yield data for Senior Agronomists).
* **Streaming Token Generation:** Low-latency real-time response rendering via Server-Sent Events (SSE).
* **Strict Citation Verification:** Every claim is verified against indexed chunks, displaying clickable document names, page coordinates, and exact citation text.
* **Confidence & Fallback Indicators:** Real-time visual feedback on retrieval confidence, Premise Guard validation, and provider fallback status.
* **Direct PDF Drag-and-Drop Ingestion:** Direct file upload workflow for field manuals, equipment datasheets, and regulatory circulars.

---

### 2. Admin Portal: Registered Web Sources

* **Link:** `http://localhost:8000/admin#tab-content-sources`
* **Port:** `8000`
* **Access Level:** System Admin

![Admin Portal - Sources](docs/screenshots/02_admin_sources.png)

#### Functional Summary
The configuration and synchronization center for external regulatory bodies and web knowledge bases:
* **Active Seed Registry:** Comprehensive listing of monitored regulatory websites (e.g., RSPO standards, EPA guidelines, OSHA manuals).
* **Polite Crawling Engine:** Configurable crawl depth, rate limiting, and automated `robots.txt` compliance checking.
* **SSRF Prevention:** Strict domain whitelisting and internal/private IP blacklisting.
* **Live SSE Progress Banner:** Real-time crawl progress stream reporting pages crawled, new articles discovered, and modified clauses.
* **Synchronize Now & Preview Dry-Run:** Single-click execution of on-demand scrapes or non-destructive preview dry-runs.

---

### 3. Admin Portal: Regulatory Changes and Diffs

* **Link:** `http://localhost:8000/admin#tab-content-changes`
* **Port:** `8000`
* **Access Level:** System Admin, Compliance Auditor

![Admin Portal - Changes & Diffs](docs/screenshots/03_admin_changes.png)

#### Functional Summary
An audit trail and diff viewer tracking regulatory changes across successive crawls:
* **Unified Visual Diffing:** Side-by-side and unified diff visualization comparing previous text against updated regulatory revisions.
* **Semantic Change Detection:** Pinpoints added restrictions, modified chemical tolerance parts-per-million (PPM) thresholds, and deprecated compliance rules.
* **Historical Version Archive:** Searchable chronological history of all crawl versions and detected change events.

---

### 4. Admin Portal: Dual Human-in-the-Loop (HITL) Review Queue

* **Link:** `http://localhost:8000/admin#tab-content-review`
* **Port:** `8000`
* **Access Level:** System Admin, Compliance Auditor

![Admin Portal - Review Queue](docs/screenshots/04_admin_review_queue.png)

#### Functional Summary
A governance barrier ensuring no unverified knowledge enters the active RAG vector index or knowledge graph:
* **Dual Review Coverage:** Staging queue supporting both Web Crawled Clauses and Ingested PDF Document Chunks.
* **Filter by Source Kind:** Quick-toggle filtering between `All`, `Web Crawled`, and `PDF Ingested` chunks.
* **Inline Chunk Editor:** Allows compliance officers to inspect full chunk text, edit wording, fix OCR artifacts, or redact sensitive data before indexing.
* **Approve / Reject Actions:** Single-click approval pushes chunks into Qdrant dense vector store and SQLite full-text index. Rejections remove candidate chunks permanently.
* **Bulk Approval:** One-click bulk approval for unflagged, high-confidence chunks meeting automated quality thresholds.

---

### 5. Admin Portal: Data Store Metrics and Maintenance

* **Link:** `http://localhost:8000/admin#tab-content-data`
* **Port:** `8000`
* **Access Level:** System Admin

![Admin Portal - Data & Maintenance](docs/screenshots/05_admin_data_maintenance.png)

#### Functional Summary
Telemetry and maintenance interface for storage engines:
* **Knowledge Base Chunk Counters:** Real-time counts of active chunks across `web_rules_knowledge_base`, `pdf_chunks`, and pending review items.
* **Vector Store Sync Status:** Health status of Qdrant dense collections and SQLite WAL database file sizes.
* **Protected Danger Zone:** Guarded administrative purge operation requiring explicit confirmation input (`CLEAR`) to reset knowledge stores during maintenance cycles.

---

### 6. Admin Portal: Visualizers and Quick Navigation Hub

* **Link:** `http://localhost:8000/admin#tab-content-links`
* **Port:** `8000`
* **Access Level:** System Admin, Developer

![Admin Portal - Visualizers Hub](docs/screenshots/06_admin_visualizers_links.png)

#### Functional Summary
Centralized navigation directory providing one-click access to all platform microservices, visualizers, and external monitors:
* Direct launch cards for Observability Log Viewer (`8101`), Knowledge Graph Visualizer (`8102`), State & Memory Viewer (`8103`), and Benchmark Viewer (`8104`).
* Architecture summary detailing the role and data source of each microservice.

---

### 7. Admin Portal: Role-Based Access Control (RBAC) and Document Governance

* **Link:** `http://localhost:8000/admin#tab-content-rbac`
* **Port:** `8000`
* **Access Level:** System Admin

![Admin Portal - RBAC & Document Governance](docs/screenshots/07_admin_rbac_roles.png)

#### Functional Summary
Fine-grained access control and document security management:
* **RBAC Role Matrix:** Definition and assignment of user roles (Junior Agronomist, Senior Agronomist, Safety Officer, Compliance Auditor, Engineering Tech, System Admin) with distinct clearance levels.
* **Document Clearance Classification:** Tagging ingested documents with security tiers (`PUBLIC`, `INTERNAL`, `RESTRICTED`, `CONFIDENTIAL`).
* **Direct Admin PDF Ingestion:** Upload PDF manuals directly tagged with target role clearances.
* **Document Deletion Action:** Complete document removal action that atomically purges document records, PDF files from disk, vector embeddings from Qdrant, and entity nodes from the Knowledge Graph.

---

### 8. Mock Regulatory Agency Test Site

* **Link:** `http://localhost:8088/`
* **Port:** `8088`
* **Access Level:** Development, Testing, Crawl Verification

![Mock Regulatory Agency Site](docs/screenshots/08_mock_regulatory_agency.png)

#### Functional Summary
A standalone HTTP mock regulatory authority server used for integration testing:
* Simulates official environmental and agricultural standards (RSPO, Malaysian Palm Oil Board, EPA regulations).
* Features dynamically toggleable regulatory clauses to verify automated web crawling, change detection, unified diff generation, and HITL staging without external internet dependency.

---

### 9. SQLite WAL Observability and Query Telemetry Console

* **Link:** `http://127.0.0.1:8101/`
* **Port:** `8101`
* **Access Level:** System Admin, Developer

![Observability Logs Console](docs/screenshots/09_observability_logs.png)

#### Functional Summary
Real-time diagnostic and telemetry dashboard reading directly from the SQLite Write-Ahead Log (WAL):
* **Live Event Stream:** Instant visibility into incoming chat queries, retrieval latencies, and token generation timings.
* **Hybrid Retrieval Telemetry:** Breakdown of BM25 lexical hit counts, Qdrant dense vector cosine similarity scores, and Knowledge Graph entity hop paths.
* **Provider Fallback Tracing:** Real-time log traces when primary providers fail and fallbacks (Groq, Gemini, Ollama) are invoked.

---

### 10. Interactive Knowledge Graph Visualizer

* **Link:** `http://127.0.0.1:8102/`
* **Port:** `8102`
* **Access Level:** Agronomist, Compliance Auditor, Developer

![Knowledge Graph Visualizer](docs/screenshots/10_knowledge_graph_visualizer.png)

#### Functional Summary
Interactive physics-based NetworkX graph visualizer rendering semantic relationships:
* **Node Types:** Agronomic concepts, plantation machinery components, pest and disease entities, chemical active ingredients, and regulatory standards.
* **Edge Relations:** Semantic predicates such as `regulates`, `causes`, `treats`, `requires_inspection`, and `supersedes`.
* **Graph Traversal Inspection:** Visual verification of multi-hop graph walks utilized by the hybrid retrieval engine during query processing.

---

### 11. Pipeline State and Conversation Memory Viewer

* **Link:** `http://127.0.0.1:8103/`
* **Port:** `8103`
* **Access Level:** System Admin, Developer

![Pipeline State & Memory Inspector](docs/screenshots/11_pipeline_state_memory.png)

#### Functional Summary
A live state inspector displaying internal state graph execution and memory buffers:
* **Multi-Turn Conversation Memory:** Active dialogue turns, sliding context windows, and rolling entity bags.
* **Premise Guard State:** Real-time query validity tags, detecting false-premise questions before generation occurs.
* **Semantic Routing State:** Intent classification tags directing queries to agronomic, regulatory, mechanical, or general handlers.

---

### 12. Benchmark Dataset and Evaluation Suite Viewer

* **Link:** `http://127.0.0.1:8104/`
* **Port:** `8104`
* **Access Level:** Quality Assurance, Data Scientist, Developer

![Benchmark Dataset Viewer](docs/screenshots/12_benchmark_viewer.png)

#### Functional Summary
Static data repository hosting the automated benchmark suite:
* **1,425 Golden Queries:** Expert-annotated plantation diagnostic queries spanning agronomy, safety, machinery, and compliance.
* **Evaluation Scorecards:** RAG Triad benchmark results (Context Precision, Answer Faithfulness, Answer Relevance).
* **Ground-Truth Retrieval Pairs:** Benchmark datasets used during automated continuous integration (`pytest`) regression testing.

---

## Service Port Map and Network Bindings

| Port | Service Name | Protocol | Purpose / Access |
| :--- | :--- | :--- | :--- |
| **8000** | FastAPI Web Application | HTTP / SSE | User chat interface, role-based workflows, and `/admin` configuration panel. |
| **8088** | Mock Regulatory Test Site | HTTP | Local mock server simulating changing environmental and safety standards. |
| **8101** | Observability Log Viewer | HTTP | Real-time structured event logs, retrieval telemetry, and latency tracking. |
| **8102** | Knowledge Graph Visualizer | HTTP | Interactive canvas rendering entity nodes, property attributes, and relation edges. |
| **8103** | State & Memory Inspector | HTTP | Live inspection of multi-turn conversation states, entity bags, and premise tags. |
| **8104** | Dataset & Evaluation Viewer | HTTP | Interactive inspection of RAG benchmark evaluation suites, scores, and golden pairs. |
| **11434**| Ollama Local Engine | HTTP | Local high-speed LLM inference and dense embedding vector generation. |

---

## Technology Stack

The platform is built on an enterprise-grade stack with zero external cloud dependencies required for local deployment:

### Frontend Layer
* **Architecture:** Modular Native JavaScript (ES6+ Modules), Vanilla HTML5.
* **Styling & Design System:** Tailwind CSS (CDN distribution), Material Symbols, custom enterprise dark/light theme tokens.
* **Communication:** Real-Time Server-Sent Events (`EventSource`) for progressive token streaming and live crawl progress.

### Backend & API Layer
* **Framework:** FastAPI (Python 3.10–3.13) running with high-performance `uvicorn` ASGI workers.
* **Cross-Platform Launcher:** Pure-Python service orchestrator ([`start_zongovita.py`](start_zongovita.py)) with OS wrappers ([`zongovitaStart.bs`](zongovitaStart.bs) for Linux/macOS, [`zongovitaStart.bat`](zongovitaStart.bat) for Windows) and multi-arch [`Dockerfile`](Dockerfile) / [`docker-compose.yml`](docker-compose.yml).
* **Database & Persistence:** SQLite with Write-Ahead Logging (WAL mode) for atomic concurrent read/write transactions (`webapp.db`, `state.db`, `review.db`).
* **Web Scraping & OCR:** SSRF-safe crawling via `trafilatura` and `urllib.robotparser`; scanned PDF OCR with automatic OS Tesseract detection and pure-Python `rapidocr-onnxruntime` fallback.

### Hybrid Retrieval & Vector Engine
* **Dense Vector Database:** Qdrant (in-memory and embedded disk collections with cosine distance metric).
* **Embeddings:** `intfloat/multilingual-e5-large` (1024 dimensions) and `nomic-embed-text` with automatic device selection (`cuda` for NVIDIA GPUs, `mps` for Apple Silicon Metal, or `cpu`).
* **Lexical Search:** BM25 (Rank-BM25) with domain tokenization, Porter stemming, and stopword pruning.
* **Graph Engine:** NetworkX graph traversal computing personalized PageRank and shortest-path entity relations.
* **Fusion Algorithm:** Reciprocal Rank Fusion (RRF, $k=60$) blending lexical, dense, and graph ranks.

### LLM Inference & Resilience Matrix
* **Primary Local Inference:** Ollama (`OLLAMA_BASE_URL` configurable for localhost, `host.docker.internal`, or remote servers) running `llama3.1:8b` or `qwen2.5:7b`.
* **Multi-Provider Fallbacks:** Automated failover to OpenRouter, Groq Cloud, or any OpenAI-compatible API endpoint.
* **Guardrails:** Premise Guard pre-flight verification, strict citation grounding, and anti-hallucination validation.

---

## Production Reverse Proxy Configuration (Nginx)

For production deployment with token-by-token Server-Sent Events (SSE) streaming, use the following Nginx reverse proxy configuration:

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

    location /logs/ {
        proxy_pass http://127.0.0.1:8101/;
    }

    location /graph/ {
        proxy_pass http://127.0.0.1:8102/;
    }

    location /state/ {
        proxy_pass http://127.0.0.1:8103/;
    }

    location /eval/ {
        proxy_pass http://127.0.0.1:8104/;
    }
}
```

---

## Test Execution & Verification

Execute the automated test suites covering pipeline stages, cross-platform compatibility, and FastAPI webapp features:

```bash
# Run all tests configured in pyproject.toml (pipeline + cross-platform + webapp features)
pytest -v

# Or target specific suites
pytest pdf-qa-pipeline/tests/test_cross_platform.py pdf-qa-webapp/tests/test_webapp_features.py -v
pytest pdf-qa-pipeline/tests/ -v
```

### Test Suite Summary
* **Total Automated Tests:** 72 unit, integration, and stress tests.
* **Pass Rate:** 100% (0 failures, 0 regressions).
* **Aggregate Code Coverage:** 90.2% across critical modules.
* **Evaluation Benchmarks (RAG Triad):**
  * Context Precision: 0.88
  * Answer Faithfulness: 0.94
  * Answer Relevance: 0.91

---

## Documentation Recompilation

To recompile the official enterprise IEEE-compliant PDF documents from markdown source:

```bash
python3 scripts/generate_all_reports_pdf.py
```

This updates:
* `ZongoVita_System_Requirements_Specification_SRS.pdf`
* `ZongoVita_System_Design_Document_HLD_LLD.pdf`
* `ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf`

---

## Repository

* **GitHub Repository:** [https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline](https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline)
