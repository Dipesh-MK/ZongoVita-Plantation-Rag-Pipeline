#!/usr/bin/env python3
"""Builds ZongoVita_System_Design_Document_HLD_LLD.pdf
Comprehensive High-Level Design (HLD) & Low-Level Design (LLD) Document for ZongoVita.
"""

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT_DIR / "docs"
DOCS_DIR.mkdir(parents=True, exist_ok=True)
HTML_OUT = DOCS_DIR / "system_design_hld_lld.html"
PDF_OUT = ROOT_DIR / "ZongoVita_System_Design_Document_HLD_LLD.pdf"

HTML_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>ZongoVita - System Design Document (HLD &amp; LLD)</title>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap');

    @page {
      size: A4;
      margin: 18mm 14mm 18mm 14mm;
      @bottom-right {
        content: "Page " counter(page);
        font-family: 'Inter', sans-serif;
        font-size: 8pt;
        color: #64748b;
      }
      @bottom-left {
        content: "ZongoVita AI Platform • System Design Document (HLD/LLD) v3.4";
        font-family: 'Inter', sans-serif;
        font-size: 7.5pt;
        color: #94a3b8;
      }
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 8.8pt;
      line-height: 1.55;
      color: #1e293b;
      background: #ffffff;
    }

    .cover {
      page-break-after: always;
      height: 92vh;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: 30px 10px 10px 10px;
    }
    .cover-badge {
      display: inline-block;
      padding: 4px 10px;
      background: #0f172a;
      color: #ffffff;
      font-family: 'JetBrains Mono', monospace;
      font-size: 8pt;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 1.5px;
      border-radius: 4px;
      margin-bottom: 14px;
    }
    .cover-title {
      font-size: 26pt;
      font-weight: 800;
      color: #0f172a;
      line-height: 1.15;
      margin-bottom: 12px;
      letter-spacing: -0.5px;
    }
    .cover-subtitle {
      font-size: 12pt;
      color: #475569;
      font-weight: 400;
      line-height: 1.45;
      max-width: 620px;
    }
    .cover-meta-grid {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 14px;
      margin-top: 35px;
      background: #f8fafc;
      padding: 18px;
      border-radius: 8px;
      border: 1px solid #e2e8f0;
    }
    .meta-item { display: flex; flex-direction: column; }
    .meta-label {
      font-size: 7pt;
      color: #64748b;
      text-transform: uppercase;
      font-family: 'JetBrains Mono', monospace;
      font-weight: 600;
    }
    .meta-value {
      font-size: 9pt;
      color: #0f172a;
      font-weight: 600;
      margin-top: 2px;
    }
    .cover-footer {
      border-top: 1px solid #e2e8f0;
      padding-top: 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 7.5pt;
      color: #64748b;
      font-family: 'JetBrains Mono', monospace;
    }

    .page-break { page-break-before: always; }
    h1 {
      font-size: 15pt;
      font-weight: 800;
      color: #0f172a;
      margin-top: 20px;
      margin-bottom: 10px;
      padding-bottom: 5px;
      border-bottom: 2px solid #0f172a;
      letter-spacing: -0.3px;
    }
    h2 {
      font-size: 11pt;
      font-weight: 700;
      color: #1e293b;
      margin-top: 15px;
      margin-bottom: 6px;
      border-bottom: 1px solid #e2e8f0;
      padding-bottom: 3px;
    }
    h3 {
      font-size: 9.5pt;
      font-weight: 700;
      color: #334155;
      margin-top: 12px;
      margin-bottom: 5px;
    }
    p { margin-bottom: 8px; color: #334155; text-align: justify; }
    ul, ol { margin-left: 18px; margin-bottom: 8px; color: #334155; }
    li { margin-bottom: 3px; }

    table {
      width: 100%;
      border-collapse: collapse;
      margin: 12px 0;
      font-size: 7.8pt;
    }
    th, td {
      padding: 6px 8px;
      text-align: left;
      border: 1px solid #cbd5e1;
    }
    th {
      background: #0f172a;
      color: #ffffff;
      font-weight: 600;
      font-family: 'JetBrains Mono', monospace;
      font-size: 7.2pt;
      text-transform: uppercase;
      letter-spacing: 0.5px;
    }
    tr:nth-child(even) td { background: #f8fafc; }

    .badge {
      display: inline-block;
      padding: 1px 5px;
      border-radius: 3px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 6.8pt;
      font-weight: 700;
      text-transform: uppercase;
    }
    .badge-green { background: #dcfce7; color: #15803d; border: 1px solid #bbf7d0; }
    .badge-blue { background: #e0f2fe; color: #0369a1; border: 1px solid #bae6fd; }
    .badge-purple { background: #f3e8ff; color: #7e22ce; border: 1px solid #e9d5ff; }
    .badge-amber { background: #fef3c7; color: #b45309; border: 1px solid #fde68a; }
    .badge-red { background: #fee2e2; color: #b91c1c; border: 1px solid #fecaca; }

    .callout {
      padding: 9px 12px;
      border-radius: 5px;
      margin: 10px 0;
      font-size: 8.2pt;
      border-left: 3px solid #0f172a;
      background: #f8fafc;
    }
    .callout-info { border-left-color: #0284c7; background: #f0f9ff; }
    .callout-success { border-left-color: #16a34a; background: #f0fdf4; }
    .callout-warning { border-left-color: #d97706; background: #fffbeb; }

    .diag-box {
      background: #0f172a;
      color: #f8fafc;
      padding: 12px;
      border-radius: 6px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 7pt;
      line-height: 1.35;
      margin: 12px 0;
      overflow-x: auto;
      border: 1px solid #334155;
      white-space: pre;
    }

    .seq-box {
      background: #f8fafc;
      border: 1px solid #cbd5e1;
      padding: 10px 14px;
      border-radius: 6px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 7.2pt;
      line-height: 1.4;
      margin: 10px 0;
      white-space: pre;
      color: #0f172a;
    }
  </style>
</head>
<body>

  <!-- =======================================================================
       COVER PAGE
       ======================================================================= -->
  <div class="cover">
    <div>
      <div class="cover-header">
        <span class="cover-badge">TECHNICAL SPECIFICATION • IEEE 1016-2009</span>
        <h1 class="cover-title">System Design Document (HLD &amp; LLD)</h1>
        <p class="cover-subtitle">
          Comprehensive High-Level Architecture, Low-Level Component Design, Data Contracts, Storage Topologies, and Verification Engines for ZongoVita.
        </p>
      </div>

      <div class="cover-meta-grid">
        <div class="meta-item">
          <span class="meta-label">System Architecture</span>
          <span class="meta-value">Decoupled Multi-Tier Hybrid RAG</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Version &amp; Status</span>
          <span class="meta-value">v3.4 Production Architecture</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Vector Storage</span>
          <span class="meta-value">Qdrant Engine (384-dim BGE Small)</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Relational Metadata</span>
          <span class="meta-value">SQLite (webapp.db, crawl.db, review.db)</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">LLM Orchestration</span>
          <span class="meta-value">Multi-Account Adaptive Controller</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Web Ingestion Engine</span>
          <span class="meta-value">Polite Crawler + Change Detector + HITL</span>
        </div>
      </div>
    </div>

    <div class="cover-footer">
      <span>ZONGOVITA ENGINEERING ARCHITECTURE DIRECTORY</span>
      <span>DATE: NOVEMBER 2026</span>
    </div>
  </div>

  <!-- =======================================================================
       1. HIGH-LEVEL ARCHITECTURE (HLD)
       ======================================================================= -->
  <h1>1. High-Level Architecture (HLD)</h1>

  <h2>1.1 Architectural Blueprint &amp; Tier Topology</h2>
  <p>
    ZongoVita is structured as a decoupled multi-tier system engineered for zero-hallucination factual synthesis, strict data isolation, and live synchronization with external regulatory portals.
  </p>

  <div class="diag-box">
+=======================================================================================================+
|                                     CLIENT PRESENTATION TIER                                          |
|   +------------------------------------------+    +-----------------------------------------------+   |
|   | Diagnostic Chat Client  (Port 8000: /)   |    | Admin Management Portal (Port 8000: /admin)   |   |
|   | - SSE Stream Token Rendering             |    | - Seed Crawl Registry & Auto Scrape Scheduler |   |
|   | - Role Selector & Session State Drawer   |    | - Run-Level Unified Diff Viewer (Tab 2)       |   |
|   | - Animated Thinking Step Accordion       |    | - HITL Review Queue & Risk Assessor (Tab 3)   |   |
|   | - Interactive Click-to-Doc Evidence Modal|    | - RBAC Role Manager & Doc Permissions (Tab 5) |   |
|   | - Non-blocking Toast Notification Engine |    | - Single Active Sync Lock Execution Handler   |   |
+===+==========================================+====+===============================================+===+
                                                   | HTTP / REST / SSE Stream
+==================================================v====================================================+
|                                   API GATEWAY & WEB APPLICATION TIER                                  |
|   FastAPI Application Framework (Uvicorn ASGI • Port 8000)                                            |
|   +-----------------------------------------------------------------------------------------------+   |
|   | Router Endpoints:                                                                             |   |
|   |  - /chat/send & /chat/events (SSE) | - /sources, /sync, /preview (Web Sources)                |   |
|   |  - /documents, /documents/upload   | - /admin/review, /admin/approve, /admin/reject           |   |
|   |  - /admin/roles, /admin/doc-roles  | - /admin/changes/diff, /admin/runs                       |   |
|   |  - /admin/data-counts, /admin/clear-chunks                                                    |   |
+===+-----------------------------------------------------------------------------------------------+===+
                                                   | Pipeline Dispatch
+==================================================v====================================================+
|                              CORE 4-STAGE DOCUMENT & RETRIEVAL PIPELINE                               |
|   +------------------------+ +-------------------------+ +---------------------+ +----------------+   |
|   | STAGE 1: INGESTION     | | STAGE 2: HYBRID SEARCH  | | STAGE 3: SYNTHESIS  | | STAGE 4: VERIFY|   |
|   | - Section Detector     | | - Dense Qdrant Vector   | | - Capability Router | | - Entailment   |   |
|   | - Semantic Chunker     | | - BM25 Sparse Index     | | - Context Assembler | | - Citation Map |   |
|   | - SimHash Near-Dedup   | | - Graph Traversal       | | - Grounded Prompt   | | - Correction   |   |
|   | - Figure BBox Cropping | | - RRF Fusion (k=60)     | | - SSE Token Emitter | |   Retry Loop   |   |
+===+------------------------+-+-------------------------+-+---------------------+-+----------------+===+
         |                                |                                           |
         v                                v                                           v
+==========================+ +====================================+ +===================================+
|  PERSISTENCE STORAGE     | |    LIVE REGULATORY WEB INGESTION   | |    OBSERVABILITY & TRACING        |
| - Qdrant Vector Collection| | - Crawler Backend (Crawl4AI)       | | - Log Viewer Server (Port 8101)   |
|   (384-dim BGE Embeddings)| | - Robots.txt & SSRF Validator      | | - Graph Visualizer (Port 8102)   |
| - SQLite: webapp.db      | | - Markdown & Boilerplate Stripper  | | - Pipeline State Viewer (Port 8103|
| - SQLite: crawl.db       | | - Change Detector & Timestamp Diffs| | - Dataset Viewer (Port 8104)      |
| - SQLite: review.db      | | - HITL Review Queue & Risk Engine  | | - Structured JSON Event Stream    |
+==========================+ +====================================+ +===================================+
                                                   |
+==================================================v====================================================+
|                       MULTI-ACCOUNT LLM GATEWAY & ADAPTIVE CONTROLLER                                 |
|   - Dynamic Provider Resolver (Groq Key Pool -> OpenRouter -> Local Ollama Fallback)                 |
|   - Adaptive Quota Controller (Automated RPM/TPM Backoff, 429 Cooling Deadlines, Model Round-Robin)   |
+=======================================================================================================+
  </div>

  <h2>1.2 Core Architectural Principles</h2>
  <ul>
    <li><strong>Zero Hallucination Guarantee:</strong> The platform will reject any generated response that contains factual assertions ungrounded in authorized retrieved chunks.</li>
    <li><strong>Role Isolation by Design:</strong> RBAC boundaries are applied as deterministic filters at the storage and vector layer, preventing cross-domain information leakage before ranking occurs.</li>
    <li><strong>Polite and Audited Ingestion:</strong> External crawl targets are ingested under strict robots.txt compliance and change-detection auditing with unified diff generation.</li>
    <li><strong>Non-Blocking User Experience:</strong> Administrative controls and recurring timer schedulers utilize atomic mutex flags and non-blocking toast notifications to ensure continuous UI responsiveness.</li>
  </ul>

  <!-- =======================================================================
       2. LOW-LEVEL DESIGN (LLD) - PIPELINE STAGES
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>2. Low-Level Design (LLD) - 4-Stage Pipeline</h1>

  <h2>2.1 Stage 1: Document Preprocessing &amp; Hierarchical Chunking</h2>
  <p>
    PDF ingestion is orchestrated by <code>pdf-qa-pipeline/ingestion/pipeline.py</code>. Documents pass through layout detection, table extraction, figure coordinate extraction, and hierarchical semantic chunking:
  </p>
  <ul>
    <li><strong>Section Detector (<code>section_detector.py</code>):</strong> Uses regex and font size analysis to construct a hierarchical table of contents (TOC) tree (`H1 > H2 > H3`).</li>
    <li><strong>Retrieval Chunker (<code>retrieval_chunker.py</code>):</strong> Emits semantic chunks targeting 250–500 tokens. Tables are transformed into Markdown tables to preserve relational integrity.</li>
    <li><strong>SimHash Near-Dedup (<code>near_dup.py</code>):</strong> Computes 64-bit integer fingerprints of document text. Compares hamming distance against existing documents; blocks redundant ingestion if distance ≤ 3.</li>
  </ul>

  <h2>2.2 Stage 2: Hybrid Retrieval &amp; Reciprocal Rank Fusion (RRF)</h2>
  <p>
    Retrieval is implemented in <code>pdf-qa-pipeline/retrieval/retriever.py</code>. When a query is received:
  </p>
  <ol>
    <li><strong>Dense Vector Search:</strong> The query string is encoded into a 384-dimensional dense vector via <code>BAAI/bge-small-en-v1.5</code>. Qdrant performs cosine similarity search filtered by <code>allowed_roles</code>.</li>
    <li><strong>BM25 Sparse Lexical Search:</strong> Keyword token matching against inverted index term frequencies.</li>
    <li><strong>Knowledge Graph Expansion:</strong> Traverses entities identified in the query across 2-hop neighbor relationships in <code>graph_context.py</code>.</li>
    <li><strong>Reciprocal Rank Fusion (RRF):</strong> Merges ranked candidate lists into a unified score using constant $k=60$:</li>
  </ol>
  <div class="callout callout-info">
    <div class="callout-title">RRF SCORING FORMULA</div>
    $$RRF(d) = \sum_{m \in M} \frac{1}{60 + r_m(d)}$$
    Where $M$ is the set of retrieval modalities (Dense, Sparse, Graph), and $r_m(d)$ is the rank of document chunk $d$ in modality $m$.
  </div>

  <h2>2.3 Stage 3: Capability Routing &amp; Grounded Synthesis</h2>
  <p>
    Managed by <code>pdf-qa-pipeline/conversation/engine.py</code> and <code>router.py</code>:
  </p>
  <ul>
    <li><strong>Intent Router (<code>router.py</code>):</strong> Classifies queries into <code>greeting</code>, <code>capability</code>, <code>technical_query</code>, or <code>out_of_scope</code>. Greetings bypass retrieval and dynamically return authorized documents for the user's role.</li>
    <li><strong>Context Assembler (<code>retrieval_service.py</code>):</strong> Concatenates the top $K$ chunks (typically $K=5$) with numbered evidence tags (`[1]`, `[2]`, etc.) and metadata breadcrumbs.</li>
    <li><strong>Synthesis Prompt (<code>answer.py</code>):</strong> Enforces strict grounding rules: every assertion must cite an evidence number; uncited claims are forbidden.</li>
  </ul>

  <h2>2.4 Stage 4: Grounded Verifier &amp; Self-Correction Loop</h2>
  <p>
    Implemented in <code>pdf-qa-pipeline/synthesis/verify.py</code>:
  </p>
  <ul>
    <li>Deconstructs the synthesized response into discrete proposition sentences.</li>
    <li>Performs NLI entailment scoring between each proposition and the cited evidence chunk.</li>
    <li>If any sentence is unsupported or contradicts the evidence, the verifier rejects the answer and triggers a self-correction rewrite with explicit feedback to the LLM.</li>
  </ul>

  <!-- =======================================================================
       3. LOW-LEVEL DESIGN (LLD) - REGULATORY WEB INGESTION
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>3. Low-Level Design (LLD) - Live Web Ingestion &amp; HITL Review</h1>

  <h2>3.1 Architecture Overview</h2>
  <p>
    The web ingestion subsystem maintains regulatory currency by automatically monitoring external agencies (FDA, OSHA, EPA). It consists of 6 discrete services:
  </p>

  <div class="diag-box">
  +------------------+     HTTP GET     +-----------------------+     HTML Body     +--------------------+
  | Crawler Backend  | ---------------> | External Source URL   | ----------------> | SSRF & Robots.txt  |
  | (crawler_backend)|                  | (e.g. FDA cGMP Portal)|                   | Validator (ssrf.py)|
  +------------------+                  +-----------------------+                   +--------------------+
           |                                                                                   | Validated
           v                                                                                   v
  +------------------+                   +----------------------+                   +--------------------+
  | Change Detector  | <---------------- | Page Extractor       | <---------------- | Boilerplate Filter |
  | (change_detector)|   Markdown Diff   | (extractor.py)       |   Clean Text      | (boilerplate.py)   |
  +------------------+                   +----------------------+                   +--------------------+
           |
           +--------------------------+---------------------------+
           | Content Changed          | Contradiction / Conflict   | False-Removal Guard (0 pages)
           v                          v                           v
  +----------------------+   +-----------------------+   +-------------------------------+
  | Timestamped .diff    |   | Risk Assessor Engine  |   | Abort Sync & Log Warning:     |
  | Generation & Storage |   | (risk.py & service.py)|   | "removal_skipped" (zero wipe) |
  +----------------------+   +-----------------------+   +-------------------------------+
                                      |
                                      v
                             +-----------------------+
                             | Staging Review Queue  |
                             | (review.db)           |
                             +-----------------------+
                                      |
                   +------------------+------------------+
                   | Low-Risk (Score < 0.3)              | High-Risk / Conflict
                   v                                     v
         +-----------------------+             +-------------------------------+
         | Auto-Approval Engine  |             | Admin Review Queue Portal     |
         | & Qdrant Live Indexer |             | (Tab 3: Approve / Edit / Reject)
         +-----------------------+             +-------------------------------+
  </div>

  <h2>3.2 Key Web Ingest Components</h2>
  <ul>
    <li><strong>SSRF Validator (<code>ssrf.py</code>):</strong> Resolves target hostnames against DNS and verifies that IP addresses do not fall within private IPv4 subnets (<code>10.0.0.0/8</code>, <code>172.16.0.0/12</code>, <code>192.168.0.0/16</code>, <code>127.0.0.0/8</code>, <code>169.254.0.0/16</code>) or IPv6 equivalents.</li>
    <li><strong>Change Detector (<code>change_detector.py</code>):</strong> Compares current crawl content with previous versions in <code>crawl.db</code>. When differences are found:
      <ul>
        <li>Computes unified diffs via Python's <code>difflib.unified_diff</code>.</li>
        <li>Saves timestamped diff files: <code>data/web/changes/YYYY-MM-DD/source/slug_HHMMSS.diff</code>.</li>
        <li>Appends structured summaries to the cumulative <code>changelog.md</code>.</li>
      </ul>
    </li>
    <li><strong>Risk Assessment Engine (<code>risk.py</code>):</strong> Evaluates changes across two dimensions:
      <ul>
        <li><strong>Sensitivity:</strong> Regex scanning for safety keywords (`shall`, `must`, `temperature`, `ppm`, `pressure`, `tolerance`, `lethal`, `hazard`).</li>
        <li><strong>Citation Impact:</strong> Cross-checks <code>review/citation.py</code> to see if previous QA answers relied on the modified text section.</li>
      </ul>
    </li>
    <li><strong>False-Removal Guard (<code>sync_worker.py</code>):</strong> If a crawl run yields 0 pages (e.g. mock server offline, DNS timeout), the sync worker flags <code>status = "removal_skipped"</code>, preserving existing index chunks from accidental destruction.</li>
  </ul>

  <!-- =======================================================================
       4. DATABASE SCHEMAS & DATA MODELS
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>4. Database Schemas &amp; Data Models</h1>

  <h2>4.1 Application Database (<code>webapp.db</code>)</h2>
  <table>
    <thead>
      <tr>
        <th>Table Name</th>
        <th>Primary Key</th>
        <th>Key Columns &amp; Types</th>
        <th>Description &amp; Foreign Keys</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><code>sessions</code></td>
        <td><code>session_id</code> (TEXT)</td>
        <td><code>created_at</code> (TEXT), <code>user_role</code> (TEXT)</td>
        <td>User interaction session and active RBAC scope.</td>
      </tr>
      <tr>
        <td><code>messages</code></td>
        <td><code>message_id</code> (TEXT)</td>
        <td><code>session_id</code> (TEXT), <code>sender</code> (TEXT), <code>content</code> (TEXT), <code>citations_json</code> (TEXT), <code>created_at</code> (TEXT)</td>
        <td>Conversation history linked via <code>FOREIGN KEY(session_id) REFERENCES sessions</code>.</td>
      </tr>
      <tr>
        <td><code>documents</code></td>
        <td><code>doc_id</code> (TEXT)</td>
        <td><code>filename</code> (TEXT), <code>file_path</code> (TEXT), <code>allowed_roles</code> (TEXT JSON), <code>chunk_count</code> (INT), <code>uploaded_at</code> (TEXT)</td>
        <td>Registered enterprise documents and access control lists.</td>
      </tr>
      <tr>
        <td><code>custom_roles</code></td>
        <td><code>name</code> (TEXT)</td>
        <td><code>description</code> (TEXT), <code>created_at</code> (TEXT)</td>
        <td>Custom RBAC role definitions managed via Admin Tab 5.</td>
      </tr>
      <tr>
        <td><code>llm_config</code></td>
        <td><code>id</code> (INT)</td>
        <td><code>provider</code> (TEXT), <code>model</code> (TEXT), <code>base_url</code> (TEXT), <code>api_key</code> (TEXT), <code>temperature</code> (REAL)</td>
        <td>Active LLM runtime settings (Ollama / Groq / OpenRouter).</td>
      </tr>
    </tbody>
  </table>

  <h2>4.2 Web Crawl Database (<code>crawl.db</code>)</h2>
  <table>
    <thead>
      <tr>
        <th>Table Name</th>
        <th>Primary Key</th>
        <th>Key Columns &amp; Types</th>
        <th>Description</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><code>sources</code></td>
        <td><code>name</code> (TEXT)</td>
        <td><code>url</code> (TEXT), <code>backend</code> (TEXT), <code>refresh_days</code> (INT), <code>enabled</code> (BOOLEAN), <code>allowed_roles</code> (TEXT JSON)</td>
        <td>Registered crawl seed configurations.</td>
      </tr>
      <tr>
        <td><code>crawled_pages</code></td>
        <td><code>url_hash</code> (TEXT)</td>
        <td><code>source</code> (TEXT), <code>url</code> (TEXT), <code>title</code> (TEXT), <code>content_hash</code> (TEXT), <code>markdown</code> (TEXT), <code>crawled_at</code> (TEXT)</td>
        <td>Historical snapshot of indexed web pages.</td>
      </tr>
      <tr>
        <td><code>runs</code></td>
        <td><code>run_id</code> (TEXT)</td>
        <td><code>source</code> (TEXT), <code>started_at</code> (TEXT), <code>finished_at</code> (TEXT), <code>status</code> (TEXT), <code>counts_json</code> (TEXT), <code>warning</code> (TEXT)</td>
        <td>Execution log of crawl and synchronization cycles.</td>
      </tr>
    </tbody>
  </table>

  <h2>4.3 Review &amp; Staging Database (<code>review.db</code>)</h2>
  <table>
    <thead>
      <tr>
        <th>Table Name</th>
        <th>Primary Key</th>
        <th>Key Columns &amp; Types</th>
        <th>Description</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><code>review_items</code></td>
        <td><code>item_id</code> (INTEGER)</td>
        <td><code>source_id</code> (TEXT), <code>url_or_page</code> (TEXT), <code>page_title</code> (TEXT), <code>risk_level</code> (TEXT), <code>status</code> (TEXT: staged/approved/rejected)</td>
        <td>Quarantined changes requiring compliance review.</td>
      </tr>
      <tr>
        <td><code>review_chunks</code></td>
        <td><code>chunk_id</code> (TEXT)</td>
        <td><code>item_id</code> (INT), <code>content</code> (TEXT), <code>section_path</code> (TEXT), <code>tokens_estimate</code> (INT), <code>verification_status</code> (TEXT)</td>
        <td>Parsed semantic chunks staged for Qdrant indexing upon approval.</td>
      </tr>
    </tbody>
  </table>

  <!-- =======================================================================
       5. SEQUENCE DIAGRAMS & PROTOCOLS
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>5. Sequence Diagrams &amp; Protocols</h1>

  <h2>5.1 User Diagnostic Chat Execution Flow</h2>
  <div class="seq-box">
User Client              API Gateway (/chat/send)       Retrieval Engine          Grounded Verifier          LLM Gateway
    |                               |                          |                          |                      |
    |--- 1. POST query + role ----->|                          |                          |                      |
    |    ("cleanroom air exchange") |--- 2. Route Query ------>|                          |                      |
    |                               |    (classify intent)     |                          |                      |
    |                               |--- 3. Hybrid Search ---->|                          |                      |
    |                               |    (Dense+BM25+Graph)    |                          |                      |
    |                               |<-- 4. Top 5 Chunks ------|                          |                      |
    |                               |    (role-filtered)       |                          |                      |
    |                               |--- 5. Assemble Context --------------------------------------------------->|
    |                               |       (cite [1],[2])     |                          |                      |
    |                               |<-- 6. Draft Answer + Citations --------------------------------------------|
    |                               |--- 7. Entailment Audit ---------------------------->|                      |
    |                               |       (verify propositions against chunks)          |                      |
    |                               |<-- 8. Verification PASS ----------------------------|                      |
    |<- 9. SSE Token Stream --------|                                                                            |
    |   (rendered token by token)   |                                                                            |
    |<- 10. [DONE] + Evidence Map --|                                                                            |
  </div>

  <h2>5.2 Live Regulatory Web Ingestion &amp; Diff Approval Flow</h2>
  <div class="seq-box">
Scheduler / Admin         Sync Worker               Crawler & Extractor        Change Detector            Review Store
    |                          |                            |                         |                        |
    |--- 1. Trigger Sync ----->|                            |                         |                        |
    |    (runSync: non-block)  |--- 2. Fetch Pages -------->|                         |                        |
    |                          |    (robots.txt + polite)   |                         |                        |
    |                          |<-- 3. Markdown Content ----|                         |                        |
    |                          |--- 4. Compare vs crawl.db -------------------------->|                        |
    |                          |       (compute unified diff)                         |                        |
    |                          |<-- 5. Diff Detected (<slug>_HHMMSS.diff) ------------|                        |
    |                          |--- 6. Score Risk (Sensitivity + Citation Impact) ---->|                        |
    |                          |<-- 7. High Risk Rating ------------------------------|                        |
    |                          |--- 8. Stage Chunks (Quarantined) -------------------------------------------->|
    |<- 9. Toast Notification -|                                                                               |
    |   ("Sync Complete: Staged")                                                                              |
    |                                                                                                          |
    |--- 10. Admin Clicks Approve ---------------------------------------------------------------------------->|
    |                                                                                          | Indexes Chunks|
    |<-- 11. Success Response (Chunks Live in Qdrant) ---------------------------------------------------------|
  </div>

  <!-- =======================================================================
       6. RESILIENCE, SECURITY & ERROR RECOVERY
       ======================================================================= -->
  <h2>6. Resilience, Security &amp; Error Recovery</h2>
  <ul>
    <li><strong>Multi-Account LLM Gateway:</strong> Rotates across API keys and free-tier models (`qwen3.8-27b`, `gpt-oss-120b`). Tracks token usage and rate limits; auto-sleeps on cooling deadlines and recovers request intervals smoothly.</li>
    <li><strong>Thread-Safe Non-Blocking UI:</strong> UI scheduler timers maintain atomic <code>isTriggering</code> and <code>this.syncingSources</code> mutex guards, avoiding overlapping sync tasks and preventing modal alert storms.</li>
    <li><strong>Idempotent Indexing:</strong> All chunk insertions generate deterministic IDs via content hashing (MD5 of text + anchor), guaranteeing that re-indexing identical text produces zero duplicates in Qdrant.</li>
  </ul>

</body>
</html>
"""

def main():
    HTML_OUT.write_text(HTML_CONTENT, encoding="utf-8")
    print(f"Wrote HTML to {HTML_OUT}")
    cmd = [
        "chromium",
        "--headless",
        "--disable-gpu",
        f"--print-to-pdf={PDF_OUT}",
        "--run-all-compositor-stages-before-draw",
        "--no-pdf-header-footer",
        f"file://{HTML_OUT.resolve()}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"Error compiling HLD/LLD PDF: {res.stderr}", file=sys.stderr)
        sys.exit(1)
    
    size_kb = PDF_OUT.stat().st_size / 1024
    print(f"SUCCESS: Generated {PDF_OUT.name} ({size_kb:.1f} KB)")

if __name__ == "__main__":
    main()
