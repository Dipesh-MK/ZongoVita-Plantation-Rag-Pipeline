#!/usr/bin/env python3
"""Builds ZongoVita_System_Requirements_Specification_SRS.pdf
Comprehensive Software Requirements Specification (SRS) for ZongoVita Enterprise RAG.
"""

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT_DIR / "docs"
DOCS_DIR.mkdir(parents=True, exist_ok=True)
HTML_OUT = DOCS_DIR / "srs_specification.html"
PDF_OUT = ROOT_DIR / "ZongoVita_System_Requirements_Specification_SRS.pdf"

HTML_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <title>ZongoVita - System Requirements Specification (SRS)</title>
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
        content: "ZongoVita AI Platform • Software Requirements Specification (SRS) v3.4";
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
    .callout-title {
      font-weight: 700;
      margin-bottom: 2px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 7.8pt;
    }
    .req-card {
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
      padding: 10px 12px;
      margin-bottom: 12px;
      border-left: 4px solid #0f172a;
    }
    .req-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 4px;
    }
    .req-id {
      font-family: 'JetBrains Mono', monospace;
      font-weight: 800;
      font-size: 8.5pt;
      color: #0f172a;
    }
    .req-title {
      font-weight: 700;
      color: #1e293b;
      font-size: 9pt;
      margin-left: 8px;
    }
    .req-body {
      font-size: 8.2pt;
      color: #334155;
    }
    .req-crit {
      margin-top: 6px;
      padding-top: 6px;
      border-top: 1px dashed #cbd5e1;
      font-size: 7.8pt;
      color: #475569;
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
        <span class="cover-badge">ENTERPRISE SPECIFICATION • IEEE 830-1998</span>
        <h1 class="cover-title">System Requirements Specification (SRS)</h1>
        <p class="cover-subtitle">
          Functional, Non-Functional, Security, and Regulatory Requirements for the ZongoVita Enterprise Multi-Domain Grounded RAG Platform.
        </p>
      </div>

      <div class="cover-meta-grid">
        <div class="meta-item">
          <span class="meta-label">System Name</span>
          <span class="meta-value">ZongoVita AI Platform</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Document Version</span>
          <span class="meta-value">v3.4 (Production Release)</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Classification</span>
          <span class="meta-value">Confidential Enterprise Standard</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Target Standards</span>
          <span class="meta-value">FDA 21 CFR Part 210/211, OSHA 1910, FAO</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Architecture Lead</span>
          <span class="meta-value">DeepMind Advanced Agentic Systems Team</span>
        </div>
        <div class="meta-item">
          <span class="meta-label">Verification Baseline</span>
          <span class="meta-value">105 Edge-Case Suite &amp; RBAC Isolation</span>
        </div>
      </div>
    </div>

    <div class="cover-footer">
      <span>ZONGOVITA SYSTEM SPECIFICATION • COMPLETE BASELINE</span>
      <span>DATE: NOVEMBER 2026</span>
    </div>
  </div>

  <!-- =======================================================================
       1. INTRODUCTION & EXECUTIVE SUMMARY
       ======================================================================= -->
  <h1>1. Introduction &amp; Executive Summary</h1>
  
  <h2>1.1 Purpose of the System</h2>
  <p>
    ZongoVita is a zero-hallucination, role-isolated Retrieval-Augmented Generation (RAG) platform tailored for high-compliance enterprise domains spanning biological plant science, agronomy operations, pharmaceutical process engineering, occupational safety, and regulatory compliance.
  </p>
  <p>
    Modern industrial agricultural and biopharmaceutical production facilities face high compliance penalties when operators, agronomists, or engineers act on stale or hallucinated procedural knowledge. Standard large language models (LLMs) hallucinate citations, invent chemical threshold values, and cross-contaminate access boundaries between different operational roles. ZongoVita eliminates these systemic failures through a deterministic multi-stage verification architecture, an automated live-crawling web regulatory synchronization pipeline, and strict Role-Based Access Control (RBAC).
  </p>

  <h2>1.2 Scope of the Specification</h2>
  <p>
    This document governs the full software lifecycle of the ZongoVita system across its two decoupled presentation clients (Diagnostic Chat and Admin Management Portal), its 4-stage ingestion and retrieval pipeline, its live regulatory change detector and Human-in-the-Loop (HITL) review queue, its hybrid Qdrant vector database and SQLite document graph metadata store, and its multi-account adaptive LLM controller.
  </p>

  <h2>1.3 System Overview &amp; Operating Context</h2>
  <div class="callout callout-info">
    <div class="callout-title">CORE MISSION MANDATE</div>
    Every statement synthesized by ZongoVita must be anchored to a cryptographically validated, role-authorized document or approved live regulatory chunk. Unverified claims, out-of-scope prompts, and unauthorized domain inquiries must be detected before response emission and intercepted with strict, transparent rejections.
  </div>

  <!-- =======================================================================
       2. USER PERSONAS & RBAC ACCESS CONTROL MATRIX
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>2. User Personas &amp; RBAC Access Matrix</h1>
  <p>
    ZongoVita enforces strict data isolation based on authenticated enterprise roles. Unauthorized documents and web crawl chunks must be completely invisible to search indexes, dense retrievers, and context assemblers.
  </p>

  <table>
    <thead>
      <tr>
        <th>Role Identifier</th>
        <th>Target Persona</th>
        <th>Authorized Knowledge Scope</th>
        <th>Restricted Boundaries</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><span class="badge badge-blue">Operator</span></td>
        <td>Cleanroom &amp; Floor Technician</td>
        <td>OSD manufacturing SOPs, equipment operations, OSHA general safety standards.</td>
        <td>Strictly blocked from Financial reports, Executive compensation, and HR salary structures.</td>
      </tr>
      <tr>
        <td><span class="badge badge-green">Field Agronomist</span></td>
        <td>Plantation Scientist &amp; Soil Agronomist</td>
        <td>FAO crop nutrition, fertilizer dosage tables, pathology manuals, OSHA safety.</td>
        <td>Blocked from Industrial cleanroom AHU specs, Balance sheets, SEC Form 10-K.</td>
      </tr>
      <tr>
        <td><span class="badge badge-purple">Process Engineer</span></td>
        <td>Manufacturing &amp; Facilities Engineer</td>
        <td>Sterile fill-finish, HVAC AHU specifications, boiler loops, cleanroom air exchanges.</td>
        <td>Blocked from HR internal compensation, Agronomy field guides.</td>
      </tr>
      <tr>
        <td><span class="badge badge-amber">Maintenance</span></td>
        <td>Mechanical &amp; Pump Technician</td>
        <td>Centrifugal pump manuals, compressed air torque specs, valve handbooks, OSHA.</td>
        <td>Blocked from Financial ledgers, Formulation recipes, Batch production records.</td>
      </tr>
      <tr>
        <td><span class="badge badge-blue">Accountant</span></td>
        <td>Finance &amp; Corporate Reporting</td>
        <td>SEC Form 10-K, Federal Reserve stability reports, quarterly revenue sheets.</td>
        <td>Blocked from Sterile pharmaceutical engineering SOPs, Crop fertilization.</td>
      </tr>
      <tr>
        <td><span class="badge badge-purple">Auditor</span></td>
        <td>Quality Assurance &amp; Compliance Inspector</td>
        <td>Review queue diffs, regulatory changes, audit logs, OSHA, cGMP standards.</td>
        <td>Read-only access across approved historical logs and staged review candidates.</td>
      </tr>
      <tr>
        <td><span class="badge badge-red">Admin</span></td>
        <td>Enterprise System Administrator</td>
        <td>Full global access across document roles, crawl endpoints, review approval, purge.</td>
        <td>None (Subject to immutable audit logging and purge confirmation tokens).</td>
      </tr>
    </tbody>
  </table>

  <!-- =======================================================================
       3. FUNCTIONAL REQUIREMENTS (FR)
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>3. Functional Requirements (FR)</h1>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-01</span>
      <span class="req-title">Multi-Modal PDF Document Ingestion &amp; Layout Extraction</span>
      <span class="badge badge-blue">Core Ingestion</span>
    </div>
    <div class="req-body">
      The system shall ingest complex enterprise PDF documents featuring dense typography, multi-column tables, diagrams, and figures. It shall extract structural hierarchy, headings, table cells, and visual figures while tracking precise page coordinates (x, y, w, h) and page indexes.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Ingestion must preserve table row/column associations in Markdown representation and crop figure bounding boxes into `/data/images` for evidence modal viewing.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-02</span>
      <span class="req-title">Hierarchical Section-Aware Semantic Chunking</span>
      <span class="badge badge-blue">Core Ingestion</span>
    </div>
    <div class="req-body">
      The system shall segment extracted document texts into cohesive semantic chunks respecting section headers, subheadings, and table boundaries rather than arbitrary token splits. Chunks must not exceed 512 tokens and must maintain heading breadcrumb paths (e.g. `Section 2 > Air Exchange Standards`).
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Minimum chunk overlap of 64 tokens; zero orphaned table fragments; every chunk annotated with `doc_id`, `page_number`, `allowed_roles`, and `heading_anchor`.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-03</span>
      <span class="req-title">Near-Duplicate Detection &amp; SimHash Fingerprinting</span>
      <span class="badge badge-blue">Data Governance</span>
    </div>
    <div class="req-body">
      The ingestion pipeline shall compute 64-bit SimHash signatures across document pages and chunk text to detect identical or near-duplicate documents uploaded under different filenames, preventing index bloat and citation confusion.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Documents with Hamming distance ≤ 3 shall be flagged as duplicate revisions; identical chunks deduplicated automatically with aliased cross-references.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-04</span>
      <span class="req-title">Knowledge Graph Extraction &amp; Entity Traversal</span>
      <span class="badge badge-purple">Graph Engine</span>
    </div>
    <div class="req-body">
      The pipeline shall extract typed operational entities (e.g., `Cleanroom Suite`, `Air Exchange Rate`, `Autoclave`, `Permissible Exposure Limit`) and relationships (`REQUIRES`, `REGULATED_BY`, `OPERATES_AT`) into an interconnected graph store with interactive visualizer support on port 8102.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Multi-hop queries must traverse relationship edges to retrieve complementary procedural constraints even when textual lexical overlap is absent.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-05</span>
      <span class="req-title">Hybrid Retrieval (Dense + Sparse + Graph) with RRF</span>
      <span class="badge badge-purple">Retrieval</span>
    </div>
    <div class="req-body">
      The retrieval engine shall execute a 3-way hybrid search: Dense vector search via Qdrant (`BAAI/bge-small-en-v1.5`), BM25 sparse keyword matching, and Knowledge Graph neighborhood traversal. Scores shall be merged via Reciprocal Rank Fusion (RRF with k=60).
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Chunks not authorized for the user's active role must be filtered at the Qdrant filter and SQL query layer before ranking takes place.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-06</span>
      <span class="req-title">Capability Routing &amp; Context-Aware Dynamic Greetings</span>
      <span class="badge badge-green">Conversation</span>
    </div>
    <div class="req-body">
      The conversation engine shall analyze incoming queries with a dedicated Router. Ambiguous greetings (e.g. "hi", "what can you do?") shall be recognized without triggering document retrieval or random excerpt citations, returning a dynamic list of documents authorized for the active role.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Zero spurious citations emitted on general capability queries; greeting dynamically reflects authorized document titles for the active user role.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-07</span>
      <span class="req-title">Grounded LLM Synthesis &amp; Strict Citation Anchoring</span>
      <span class="badge badge-green">Synthesis</span>
    </div>
    <div class="req-body">
      The system shall synthesize answers strictly derived from retrieved evidence chunks. Every factual statement must end with an inline bracketed citation tag (e.g. `[1]`, `[2]`), mapping to an interactive evidence badge in the UI displaying page number, excerpt, and document viewer link.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Uncited factual assertions are treated as compliance violations and rejected by the post-synthesis verifier.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-08</span>
      <span class="req-title">Post-Synthesis Fact Verification &amp; Self-Correction</span>
      <span class="badge badge-green">Verification</span>
    </div>
    <div class="req-body">
      Synthesized answers shall pass through an independent verification engine that performs sentence-level natural language entailment (NLI) checking against the source chunks. If an unsupported claim is detected, the verifier initiates an automated self-correction prompt rewrite.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> 100% verification floor; claims unsupported after 2 correction retries are cleanly stripped or replaced with explicit out-of-scope declarations.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-09</span>
      <span class="req-title">Live Regulatory Web Crawling &amp; Robots.txt Compliance</span>
      <span class="badge badge-amber">Web Ingestion</span>
    </div>
    <div class="req-body">
      The system shall support configuration-driven crawling of live regulatory portals (e.g. FDA cGMP guidelines, GBRA mock testing server). The crawler must parse `robots.txt`, respect crawl-delay directives, and sanitize HTML into clean semantic Markdown.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Zero hardcoded endpoints; support for recursive sitemaps and seed discovery; automated extraction of page title, canonical URL, and timestamp.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-10</span>
      <span class="req-title">Automated Change Detection &amp; Run-Level Diff Versioning</span>
      <span class="badge badge-amber">Web Ingestion</span>
    </div>
    <div class="req-body">
      When a web knowledge source is re-crawled, the system shall compute unified diffs against the previously stored content version. It shall record run-level timestamped `.diff` artifacts (`<slug>_<HHMMSS>.diff`) in the Changes repository and update changelog markdown.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Immediate visual diff display in Admin Tab 2; multiple crawls on the same day must create distinct versioned history entries rather than overwriting.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-11</span>
      <span class="req-title">Human-in-the-Loop (HITL) Review Queue &amp; Risk Scoring</span>
      <span class="badge badge-amber">Governance</span>
    </div>
    <div class="req-body">
      Regulatory changes and contradiction conflicts shall be staged in a dedicated Review Queue (`review.db`). The system shall compute a Risk Score (Low, Medium, High, Critical) based on keyword sensitivity and citation impact. Low-risk additions may auto-approve; high-risk items require manual admin approval.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> Staged chunks remain quarantined and invisible to chat retrieval until approved; approving an item indexes chunks into Qdrant in real-time.
    </div>
  </div>

  <div class="req-card">
    <div class="req-header">
      <span class="req-id">FR-12</span>
      <span class="req-title">Admin Management Portal &amp; Toast Notification System</span>
      <span class="badge badge-blue">Administration</span>
    </div>
    <div class="req-body">
      The Admin Portal (`/admin`) shall provide full management of web knowledge sources, live sync triggering, diff reviews, custom role assignments, document-to-role ACL binding, and safe database purging. All feedback shall use non-blocking toast notifications.
    </div>
    <div class="req-crit">
      <strong>Acceptance Criteria:</strong> No modal `alert()` popups that freeze JavaScript timers; thread-safe sync execution locks; single-click approve, edit chunk, or reject with reason.
    </div>
  </div>

  <!-- =======================================================================
       4. NON-FUNCTIONAL REQUIREMENTS (NFR)
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>4. Non-Functional Requirements (NFR)</h1>

  <table>
    <thead>
      <tr>
        <th>NFR ID</th>
        <th>Category</th>
        <th>Requirement Specification</th>
        <th>Verification Method</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><strong>NFR-01</strong></td>
        <td>Performance &amp; Latency</td>
        <td>Time to First Token (TTFT) via SSE streaming shall not exceed 1.2 seconds on cloud endpoints and 2.5 seconds on local Ollama models. Full answer synthesis ≤ 6.0s.</td>
        <td>Live SSE timestamp benchmarking across 100 sample prompts.</td>
      </tr>
      <tr>
        <td><strong>NFR-02</strong></td>
        <td>Faithfulness &amp; Grounding</td>
        <td>100% of facts present in synthesized output must be verifiable against retrieved evidence. Hallucination rate must be 0.0% across benchmark runs.</td>
        <td>Automated GroundedVerifier pass rate and contradiction audits.</td>
      </tr>
      <tr>
        <td><strong>NFR-03</strong></td>
        <td>Security &amp; SSRF</td>
        <td>Web crawler must strictly prohibit requests to loopback (`127.0.0.1`), link-local (`169.254.0.0/16`), and private RFC 1918 subnets unless explicitly whitelisted in test mode.</td>
        <td>Unit tests asserting socket interception and DNS resolution checks.</td>
      </tr>
      <tr>
        <td><strong>NFR-04</strong></td>
        <td>Resilience &amp; Fallback</td>
        <td>If primary cloud LLM API quotas are exhausted (HTTP 429), the adaptive controller must seamlessly fail over to secondary accounts or local Ollama instances.</td>
        <td>Simulated 429 rate-limiting responses verifying zero client crashes.</td>
      </tr>
      <tr>
        <td><strong>NFR-05</strong></td>
        <td>Data Governance</td>
        <td>False-Removal Guard must abort deletion workflows if a crawler returns 0 pages (network timeout), preventing accidental purges of valid regulatory knowledge.</td>
        <td>Test simulating crawler HTTP 500/timeout with removal_skipped status.</td>
      </tr>
      <tr>
        <td><strong>NFR-06</strong></td>
        <td>Observability &amp; Tracing</td>
        <td>Every pipeline execution step must emit structured JSON event logs with millisecond timestamps, token metrics, and active stages visible on port 8101 and 8103.</td>
        <td>Live log stream inspection and State Viewer visual audits.</td>
      </tr>
      <tr>
        <td><strong>NFR-07</strong></td>
        <td>Concurrency &amp; Locks</td>
        <td>The web scraper scheduler and sync triggers must maintain atomic thread locks, preventing overlapping crawls or concurrent writes to SQLite/Qdrant.</td>
        <td>Simulated concurrent button clicks and interval timer firings.</td>
      </tr>
      <tr>
        <td><strong>NFR-08</strong></td>
        <td>User Experience</td>
        <td>The UI must support full responsiveness across mobile (375px) and desktop (1920px), persistent dark/light theme, and WCAG AA accessibility compliance.</td>
        <td>Lighthouse accessibility score ≥ 95; responsive layout audits.</td>
      </tr>
    </tbody>
  </table>

  <!-- =======================================================================
       5. REGULATORY STANDARDS ALIGNMENT
       ======================================================================= -->
  <h2>5. Regulatory Standards Alignment</h2>
  <p>
    ZongoVita is explicitly engineered to satisfy statutory documentation traceability standards:
  </p>
  <ul>
    <li><strong>FDA 21 CFR Part 210 &amp; 211:</strong> Current Good Manufacturing Practice (cGMP) for finished pharmaceuticals. Requires continuous traceability for equipment SOPs, cleanroom air exchange validation (ISO Class 5), and autoclave bioburden hold records.</li>
    <li><strong>OSHA 29 CFR 1910.1200:</strong> Hazard Communication Standard. Mandates instant retrieval of chemical Permissible Exposure Limits (PEL), safety data sheets (SDS), and PPE requirements.</li>
    <li><strong>FAO Plant Nutrition &amp; Fertilizer Quality:</strong> Global agronomy crop protocols governing nitrogen, phosphorus, and potassium dosage thresholds and soil salinity tolerances.</li>
  </ul>

  <!-- =======================================================================
       6. INFRASTRUCTURE, HOSTING & DEPLOYMENT SPECIFICATIONS
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>6. Infrastructure, Hosting &amp; Deployment Specifications</h1>

  <h2>6.1 Compute &amp; Hardware Resource Sizing</h2>
  <p>
    ZongoVita can be hosted on a single dedicated virtual machine, an on-premise bare-metal workstation, or containerized within a cloud VPC.
  </p>

  <table>
    <thead>
      <tr>
        <th>Resource Component</th>
        <th>Minimum Prototype Baseline</th>
        <th>Production Grade Recommendation</th>
        <th>High-Concurrency Enterprise Cluster</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><strong>CPU Architecture</strong></td>
        <td>4 Cores (x86_64 or ARM64)</td>
        <td>8 Cores (Intel Xeon / AMD EPYC)</td>
        <td>16–32 Cores with AVX-512 vector support</td>
      </tr>
      <tr>
        <td><strong>System Memory (RAM)</strong></td>
        <td>8 GB DDR4</td>
        <td>16–32 GB DDR4/DDR5</td>
        <td>64 GB ECC RAM</td>
      </tr>
      <tr>
        <td><strong>GPU Acceleration</strong></td>
        <td>None (CPU inference for embeddings)</td>
        <td>NVIDIA RTX 3060 / T4 (8–16 GB VRAM)</td>
        <td>NVIDIA A10G / L4 / A100 (24–80 GB VRAM)</td>
      </tr>
      <tr>
        <td><strong>Storage (NVMe SSD)</strong></td>
        <td>20 GB available disk space</td>
        <td>100 GB NVMe (Fast vector I/O)</td>
        <td>500 GB+ High-IOPS RAID NVMe Storage</td>
      </tr>
      <tr>
        <td><strong>Network Throughput</strong></td>
        <td>100 Mbps broadband</td>
        <td>1 Gbps dedicated uplink</td>
        <td>10 Gbps redundant uplink</td>
      </tr>
    </tbody>
  </table>

  <h2>6.2 Operating System &amp; System Dependencies</h2>
  <ul>
    <li><strong>Supported Operating Systems:</strong> Linux (Ubuntu 22.04 LTS / 24.04 LTS, Debian 12, Arch Linux, RHEL / Rocky Linux 9).</li>
    <li><strong>Python Environment:</strong> Python 3.10, 3.11, or 3.12 (Virtualenv managed via <code>pdf-qa-pipeline/zongovita</code>).</li>
    <li><strong>Headless Web Engine:</strong> <code>chromium</code> or <code>google-chrome-stable</code> (required for PDF document report rendering and Crawl4AI browser automation).</li>
    <li><strong>Local LLM Serving Daemon:</strong> <code>ollama</code> binary (optional for fully offline on-premise air-gapped deployments).</li>
    <li><strong>Essential Utilities:</strong> <code>git</code>, <code>curl</code>, <code>lsof</code>, <code>build-essential</code>, <code>libsqlite3-dev</code>.</li>
  </ul>

  <h2>6.3 Multi-Service Network Port Inventory</h2>
  <p>
    The unified launcher (<code>zongovitaStart.bs</code>) binds and manages 7 concurrent operational services:
  </p>

  <table>
    <thead>
      <tr>
        <th>Port</th>
        <th>Service Name</th>
        <th>Binding Host</th>
        <th>Access Protocol</th>
        <th>Operational Purpose</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><strong>8000</strong></td>
        <td>FastAPI Application Gateway</td>
        <td><code>0.0.0.0</code></td>
        <td>HTTP / REST / SSE Stream</td>
        <td>Main Diagnostic Chat UI (<code>/</code>), Admin Portal (<code>/admin</code>), API routes.</td>
      </tr>
      <tr>
        <td><strong>8088</strong></td>
        <td>Mock Regulatory Agency Site</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP (ThreadingHTTPServer)</td>
        <td>Simulated FDA/GBRA regulatory portal for testing live change detection.</td>
      </tr>
      <tr>
        <td><strong>8101</strong></td>
        <td>Observability Log Viewer</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP Web UI</td>
        <td>Real-time streaming pipeline log viewer and structured JSON tracer.</td>
      </tr>
      <tr>
        <td><strong>8102</strong></td>
        <td>Knowledge Graph Visualizer</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP Web UI (D3 / Canvas)</td>
        <td>Interactive entity-relationship graph explorer for multi-hop documents.</td>
      </tr>
      <tr>
        <td><strong>8103</strong></td>
        <td>Live Pipeline State Viewer</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP Web UI (SSE State)</td>
        <td>Live memory, active retrieval stage timeline, and verifier state monitor.</td>
      </tr>
      <tr>
        <td><strong>8104</strong></td>
        <td>Dataset &amp; Benchmark Viewer</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP Web UI</td>
        <td>Inspection portal for 1,425 multi-domain evaluation benchmark questions.</td>
      </tr>
      <tr>
        <td><strong>11434</strong></td>
        <td>Ollama Local Model Server</td>
        <td><code>127.0.0.1</code></td>
        <td>HTTP REST</td>
        <td>Offline local LLM serving (e.g. <code>qwen2.5:7b</code>, <code>llama3.1:8b</code>).</td>
      </tr>
      <tr>
        <td><strong>6333</strong></td>
        <td>Qdrant Vector Engine</td>
        <td><code>127.0.0.1</code></td>
        <td>gRPC / HTTP REST</td>
        <td>Dense vector search index (Embedded in-process or standalone daemon).</td>
      </tr>
    </tbody>
  </table>

  <h2>6.4 Environment Variables &amp; Secrets Matrix</h2>
  <div class="callout callout-info">
    <div class="callout-title">SECURE CONFIGURATION (NEVER COMMIT SECRETS)</div>
    Production secrets must be supplied via environment variables, container environment injections, or the webapp Admin Settings panel. Hardcoded fallback keys are strictly blocked by Push Protection.
  </div>

  <table>
    <thead>
      <tr>
        <th>Environment Variable</th>
        <th>Default Value</th>
        <th>Permitted Options</th>
        <th>Description</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><code>LLM_PROVIDER</code></td>
        <td><code>ollama</code></td>
        <td><code>ollama</code>, <code>groq</code>, <code>openrouter</code></td>
        <td>Primary generative language model orchestration backend.</td>
      </tr>
      <tr>
        <td><code>LLM_MODEL</code></td>
        <td><code>qwen2.5:7b</code></td>
        <td>Any installed Ollama or remote model</td>
        <td>Model identifier (e.g. <code>qwen/qwen3.8-27b</code> on Groq).</td>
      </tr>
      <tr>
        <td><code>LLM_BASE_URL</code></td>
        <td><code>http://localhost:11434</code></td>
        <td>Custom API endpoint URL</td>
        <td>Base URL for LLM provider API dispatch.</td>
      </tr>
      <tr>
        <td><code>GROQ_API_KEYS</code></td>
        <td><code>""</code> (Empty)</td>
        <td>Comma-separated API keys</td>
        <td>Multi-account key pool for adaptive free-tier rate distribution.</td>
      </tr>
      <tr>
        <td><code>LLM_API_KEY</code></td>
        <td><code>""</code> (Empty)</td>
        <td>Single API Key string</td>
        <td>General fallback token for OpenRouter or Groq.</td>
      </tr>
      <tr>
        <td><code>EMBEDDING_MODEL</code></td>
        <td><code>BAAI/bge-small-en-v1.5</code></td>
        <td>HuggingFace embedding slug</td>
        <td>Dense 384-dimensional vector embedding model.</td>
      </tr>
    </tbody>
  </table>

  <!-- =======================================================================
       7. STEP-BY-STEP HOSTING & OPERATIONS RUNBOOK
       ======================================================================= -->
  <div class="page-break"></div>
  <h1>7. Step-by-Step Hosting &amp; Operations Runbook</h1>

  <h2>7.1 Phase 1: Repository &amp; Virtual Environment Setup</h2>
  <p>Clone the repository and instantiate the Python virtual environment:</p>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
git clone https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline.git /opt/zongovita
cd /opt/zongovita

# Create dedicated virtual environment
python3 -m venv pdf-qa-pipeline/zongovita
source pdf-qa-pipeline/zongovita/bin/activate

# Install core pipeline and webapp dependencies
pip install --upgrade pip setuptools wheel
pip install -r pdf-qa-pipeline/requirements.txt
pip install -r pdf-qa-webapp/backend/requirements.txt
  </div>

  <h2>7.2 Phase 2: Offline Model Weights &amp; Key Configuration</h2>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
# Option A: Offline / Air-Gapped Local Model Setup (Ollama)
curl -fsSL https://ollama.com/install.sh | sh
ollama serve &
ollama pull qwen2.5:7b

# Option B: Cloud High-Speed Dual-Key Pool (Export in ~/.bashrc or systemd)
export LLM_PROVIDER="groq"
export LLM_MODEL="qwen/qwen3.8-27b"
export GROQ_API_KEYS="gsk_key1...,gsk_key2..."
  </div>

  <h2>7.3 Phase 3: Launching All Services via Unified Daemon</h2>
  <p>Make the launcher executable and launch all 6 integrated subsystems:</p>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
chmod +x ./zongovitaStart.bs
./zongovitaStart.bs

# Output will confirm:
#  1. Diagnostic Chatbot:            http://localhost:8000
#     Admin & Configuration Portal:  http://localhost:8000/admin
#  2. Mock Regulatory Test Site:     http://localhost:8088
#  3. Observability Log Viewer:      http://127.0.0.1:8101
#  4. Knowledge Graph Visualizer:    http://127.0.0.1:8102
#  5. Live State & Memory Viewer:    http://127.0.0.1:8103
#  6. Dataset Viewer:                http://127.0.0.1:8104
  </div>

  <h2>7.4 Phase 4: Production Nginx Reverse Proxy with SSE Buffering Disabled</h2>
  <p>
    When hosting behind an enterprise reverse proxy (Nginx), <code>proxy_buffering off;</code> must be configured to permit real-time Server-Sent Events (SSE) token streaming without buffering:
  </p>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
server {
    listen 80;
    server_name zongovita.enterprise.internal;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # CRITICAL: Disable proxy buffering for real-time SSE stream rendering
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 600s;
    }
}
  </div>

  <h2>7.5 Phase 5: Systemd Production Service Supervisor</h2>
  <p>Create <code>/etc/systemd/system/zongovita.service</code> for automated reboot persistence:</p>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
[Unit]
Description=ZongoVita Enterprise Multi-Service RAG Platform
After=network.target

[Service]
Type=simple
User=aracknab
WorkingDirectory=/opt/zongovita
ExecStart=/bin/bash /opt/zongovita/zongovitaStart.bs
Restart=on-failure
RestartSec=10
LimitNOFILE=65536
Environment="PYTHONUNBUFFERED=1"
Environment="GROQ_API_KEYS=your_keys_here"

[Install]
WantedBy=multi-user.target
  </div>

  <h2>7.6 Phase 6: Post-Deployment Smoke Test &amp; Verification</h2>
  <div class="callout" style="background: #0f172a; color: #f8fafc; font-family: 'JetBrains Mono', monospace; font-size: 7.2pt;">
# 1. Verify FastAPI Backend is alive
curl -s http://localhost:8000/documents | head -c 80

# 2. Verify Mock Regulatory Site
curl -s http://localhost:8088/ | grep -i "regulatory"

# 3. Verify Log Server & State Viewer
curl -s http://127.0.0.1:8101/ > /dev/null && echo "Log Viewer OK"
curl -s http://127.0.0.1:8103/ > /dev/null && echo "State Viewer OK"
  </div>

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
        print(f"Error compiling SRS PDF: {res.stderr}", file=sys.stderr)
        sys.exit(1)
    
    size_kb = PDF_OUT.stat().st_size / 1024
    print(f"SUCCESS: Generated {PDF_OUT.name} ({size_kb:.1f} KB)")

if __name__ == "__main__":
    main()
