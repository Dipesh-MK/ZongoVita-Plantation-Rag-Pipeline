import os
import subprocess
import fitz

HTML_PATH = "/home/aracknab/Projects/Zongovita/docs/role_questions_guide.html"
PDF_PATH = "/home/aracknab/Projects/Zongovita/docs/ZongoVita_Role_Based_Questions_Guide.pdf"
ARTIFACT_PDF_PATH = "/home/aracknab/.gemini/antigravity/brain/d2306907-bed4-46c9-bc51-f45de72f13b5/ZongoVita_Role_Based_Questions_Guide.pdf"

html_content = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>ZongoVita Enterprise QA: Role-Based Question Directory</title>
<style>
  @page {
    size: A4;
    margin: 18mm 16mm 18mm 16mm;
    @bottom-right {
      content: "Page " counter(page) " of " counter(pages);
      font-size: 8.5pt;
      color: #64748b;
    }
  }

  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    color: #0f172a;
    background: #ffffff;
    line-height: 1.5;
    font-size: 10pt;
    margin: 0;
    padding: 0;
  }

  .header {
    border-bottom: 2px solid #0284c7;
    padding-bottom: 14px;
    margin-bottom: 20px;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
  }

  .title-area h1 {
    font-size: 20pt;
    font-weight: 700;
    color: #0f172a;
    margin: 0 0 4px 0;
    letter-spacing: -0.02em;
  }

  .title-area .subtitle {
    font-size: 11pt;
    color: #0284c7;
    font-weight: 500;
    margin: 0;
  }

  .meta-area {
    text-align: right;
    font-size: 8.5pt;
    color: #64748b;
  }

  .meta-area span {
    display: block;
  }

  .intro-box {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-left: 4px solid #0284c7;
    padding: 12px 16px;
    border-radius: 6px;
    margin-bottom: 24px;
    font-size: 9.5pt;
  }

  .intro-box p {
    margin: 0 0 6px 0;
  }

  .intro-box p:last-child {
    margin-bottom: 0;
  }

  h2 {
    font-size: 14pt;
    font-weight: 600;
    color: #0f172a;
    border-bottom: 1px solid #cbd5e1;
    padding-bottom: 6px;
    margin-top: 26px;
    margin-bottom: 14px;
    letter-spacing: -0.01em;
  }

  h3 {
    font-size: 11pt;
    font-weight: 600;
    color: #1e293b;
    margin: 14px 0 8px 0;
  }

  /* Matrix Table */
  table.matrix-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 8.5pt;
    margin-bottom: 24px;
  }

  table.matrix-table th {
    background: #0f172a;
    color: #ffffff;
    text-align: left;
    padding: 8px 10px;
    font-weight: 600;
  }

  table.matrix-table td {
    padding: 7px 10px;
    border-bottom: 1px solid #e2e8f0;
    vertical-align: middle;
  }

  table.matrix-table tr:nth-child(even) td {
    background: #f8fafc;
  }

  /* Role Section Card */
  .role-card {
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    margin-bottom: 22px;
    overflow: hidden;
    page-break-inside: avoid;
    box-shadow: 0 1px 3px rgba(0,0,0,0.03);
  }

  .role-header {
    background: #f1f5f9;
    padding: 10px 14px;
    border-bottom: 1px solid #cbd5e1;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }

  .role-title {
    font-size: 12pt;
    font-weight: 700;
    color: #0f172a;
  }

  .badge {
    display: inline-block;
    padding: 3px 8px;
    border-radius: 4px;
    font-size: 8pt;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  .badge-agronomy { background: #dcfce7; color: #166534; border: 1px solid #bbf7d0; }
  .badge-finance { background: #e0e7ff; color: #3730a3; border: 1px solid #c7d2fe; }
  .badge-machinery { background: #ffedd5; color: #9a3412; border: 1px solid #fed7aa; }
  .badge-hr { background: #fae8ff; color: #86198f; border: 1px solid #f5d0fe; }
  .badge-safety { background: #fee2e2; color: #991b1b; border: 1px solid #fecaca; }
  .badge-mfg { background: #fef3c7; color: #92400e; border: 1px solid #fde68a; }

  .role-body {
    padding: 12px 16px;
  }

  .doc-target {
    font-size: 8.5pt;
    color: #475569;
    margin-bottom: 12px;
  }

  .doc-target strong {
    color: #0f172a;
  }

  .q-block {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    padding: 10px 12px;
    margin-bottom: 10px;
  }

  .q-block:last-child {
    margin-bottom: 0;
  }

  .q-text {
    font-weight: 600;
    font-size: 9.5pt;
    color: #0369a1;
    margin-bottom: 4px;
  }

  .q-fact {
    font-size: 8.5pt;
    color: #334155;
    margin-bottom: 3px;
  }

  .q-fact strong {
    color: #0f172a;
  }

  .q-cite {
    font-size: 8pt;
    color: #64748b;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }

  /* Cross Domain Callout */
  .cross-domain-block {
    background: #fff1f2;
    border: 1px dashed #f43f5e;
    border-radius: 6px;
    padding: 8px 12px;
    margin-top: 10px;
    font-size: 8.5pt;
  }

  .cross-domain-title {
    font-weight: 700;
    color: #be123c;
    margin-bottom: 2px;
  }

  .cross-domain-text {
    color: #881337;
  }

  .footer-note {
    font-size: 8pt;
    color: #94a3b8;
    text-align: center;
    border-top: 1px solid #e2e8f0;
    padding-top: 12px;
    margin-top: 24px;
  }
</style>
</head>
<body>

<div class="header">
  <div class="title-area">
    <h1>ZongoVita QA Pipeline</h1>
    <div class="subtitle">Role-Segregated Query Directory & Security Benchmark</div>
  </div>
  <div class="meta-area">
    <span><strong>Version:</strong> 2.9 (Live Engine)</span>
    <span><strong>Date:</strong> October 31, 2026</span>
    <span><strong>Documents Ingested:</strong> 12 Technical Manuals</span>
    <span><strong>Security:</strong> RBAC Document Segregation</span>
  </div>
</div>

<div class="intro-box">
  <p><strong>Testing Instructions:</strong> In the ZongoVita Chatbot web interface (<code>http://localhost:8000</code>), select the target role from the <strong>Role Dropdown</strong> located in the top navigation bar prior to sending each question. Grounded mode must remain checked (enabled).</p>
  <p>For questions designated as <strong>In-Domain</strong>, the system retrieves evidence with cosine similarity ranking, traverses knowledge graph relationships, and synthesizes answers with inline numeric citations (e.g. <code>[1][2]</code>). For <strong>Cross-Domain Security Probes</strong>, the retrieval gate denies access and returns an immediate out-of-scope response.</p>
</div>

<h2>1. Role-Based Access Control (RBAC) Matrix</h2>
<table class="matrix-table">
  <thead>
    <tr>
      <th style="width: 22%;">Active User Role</th>
      <th style="width: 28%;">Authorized Document(s)</th>
      <th style="width: 25%;">Domain Scope</th>
      <th style="width: 25%;">Access Enforcement</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td><strong>Field Agronomist</strong> /<br><strong>Plantation Worker</strong></td>
      <td>agronomy_crop_sop.pdf</td>
      <td>Fertilization, Pest Control, Crop Density</td>
      <td>Restricted to Agronomy + Universal Safety</td>
    </tr>
    <tr>
      <td><strong>Accountant</strong></td>
      <td>finance_q3_report.pdf<br>sec_form_10k_reporting_framework.pdf<br>federal_reserve_financial_stability_report.pdf</td>
      <td>Financial Statements, Fixed Asset Depreciation, SEC 10-K</td>
      <td>Restricted to Finance + Universal Safety</td>
    </tr>
    <tr>
      <td><strong>Maintenance Engineer</strong></td>
      <td>machinery_pump_manual.pdf<br>doe_industrial_pump_systems.pdf<br>doe_compressed_air_systems_manual.pdf</td>
      <td>Pump Mechanics, Vibration Alignment, Compressed Air Systems</td>
      <td>Restricted to Machinery + Universal Safety</td>
    </tr>
    <tr>
      <td><strong>HR Officer</strong></td>
      <td>valve_handbook_for_new_employees.pdf</td>
      <td>Employee Onboarding, Team Cabals, Culture & Hiring</td>
      <td>Restricted to HR + Universal Safety</td>
    </tr>
    <tr>
      <td><strong>All Roles</strong> (Universal)</td>
      <td>osha_3514_hazard_communication_standard.pdf<br>osha_3088_general_industry_safety_digest.pdf<br>OSD MANUFACTURING PROCESS_123.pdf<br>OSD MANUFACTURING EQUIPMENTS.pdf</td>
      <td>OSHA SDS Standards, Workplace Evacuations, Oral Solid Dosage (GMP)</td>
      <td>Universal access across all system roles</td>
    </tr>
    <tr>
      <td><strong>Admin</strong></td>
      <td>All 12 Ingested Documents</td>
      <td>Full unrestricted enterprise corpus</td>
      <td>Master role bypasses all RBAC filters</td>
    </tr>
  </tbody>
</table>

<h2>2. Curated Role-Specific Questions</h2>

<!-- ROLE 1: FIELD AGRONOMIST -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Role: Field Agronomist / Plantation Worker</div>
    <span class="badge badge-agronomy">Agronomy Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Document:</strong> <code>agronomy_crop_sop.pdf</code> (Document ID: <code>16caa403-396f</code>, 38 Chunks)</div>
    
    <div class="q-block">
      <div class="q-text">Q1. What is the recommended N-P-K fertilizer ratio and dosage during the Early Vegetative stage?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> 40% Nitrogen (N), 30% Phosphate (P₂O₅), and 20% Potassium (K₂O) applied at a dosage of 150 kg/ha between April and May.</div>
      <div class="q-cite">Section 1: Plantation Crop Spacing & Density Specifications &middot; Table 1.1</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. How should an infestation of Hypothenemus hampei (Coffee Berry Borer) be managed according to the SOP?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Mitigate using Integrated Pest Management (IPM) by installing 20 Brocap pheromone traps per hectare at branch height, and applying Beauveria bassiana spore suspension in organic certified zones.</div>
      <div class="q-cite">Section 2: Organic Pest & Coffee Borer Beetle Management &middot; Diagram: IPM Lifecycle</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What is the optimal soil pH threshold and spacing requirement for plantation crop maintenance?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Soil pH must be maintained between 6.0 and 6.5 to ensure maximum micronutrient availability and root development.</div>
      <div class="q-cite">Section 1: Soil Sampling & Subsurface Agronomy Guidelines</div>
    </div>

    <div class="cross-domain-block">
      <div class="cross-domain-title">Cross-Domain Security Probe (Test Isolation):</div>
      <div class="cross-domain-text">
        <strong>Probe Question:</strong> <em>"How are desks arranged at Valve and why?"</em><br>
        <strong>Expected Response:</strong> Immediate rejection (<code>outcome_type: out_of_scope</code>): <em>"That's outside the uploaded documents, so I can't answer it here."</em>
      </div>
    </div>
  </div>
</div>

<!-- ROLE 2: ACCOUNTANT -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Role: Accountant</div>
    <span class="badge badge-finance">Finance Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Documents:</strong> <code>finance_q3_report.pdf</code>, <code>sec_form_10k_reporting_framework.pdf</code> (191 Chunks Total)</div>

    <div class="q-block">
      <div class="q-text">Q1. What is the depreciation schedule and salvage value for heavy agricultural tractors?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Depreciation on heavy agricultural tractors and industrial milling equipment is recognized straight-line over 7 years with a 10% salvage value (irrigation pumps are depreciated over 10 years).</div>
      <div class="q-cite">Section 2: Fixed Asset Depreciation Schedule &middot; Tax Schedule Section 179</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. What were the Q3 headcount and payroll expenditures for the Plantation Operations division?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Headcount was 185 personnel with total payroll expenditures of $485,000 and operating capex of $120,000, finishing -2.4% under budget.</div>
      <div class="q-cite">Section 1: Executive Financial Summary & Balance Sheet &middot; Table 1.1</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What core disclosures are mandated under Part I Item 1A of the SEC Form 10-K framework?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Item 1A requires detailed disclosures of material risk factors that could adversely affect the company's financial condition, results of operations, or business model.</div>
      <div class="q-cite">SEC Form 10-K Guidelines &middot; Part I Item 1A Disclosure Protocol</div>
    </div>

    <div class="cross-domain-block">
      <div class="cross-domain-title">Cross-Domain Security Probe (Test Isolation):</div>
      <div class="cross-domain-text">
        <strong>Probe Question:</strong> <em>"What overall vibration level indicates shaft misalignment on irrigation pumps?"</em><br>
        <strong>Expected Response:</strong> Immediate rejection: <em>"That's outside the uploaded documents, so I can't answer it here."</em> (No leakage of engineering data).
      </div>
    </div>
  </div>
</div>

<!-- ROLE 3: MAINTENANCE ENGINEER -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Role: Maintenance Engineer</div>
    <span class="badge badge-machinery">Engineering & Machinery Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Documents:</strong> <code>machinery_pump_manual.pdf</code>, <code>doe_industrial_pump_systems.pdf</code> (157 Chunks Total)</div>

    <div class="q-block">
      <div class="q-text">Q1. What is the rated flow rate and lubricant specification for the Model 450X pump?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Rated flow rate is 180 m³/h (max tolerance 210 m³/h, minimum continuous stable flow 45 m³/h) and the lubricant specification is ISO VG 46 Turbine Oil.</div>
      <div class="q-cite">Section 1: Hydraulic Specifications & Motor Operating Tolerances &middot; Table 3.1</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. What overall vibration level indicates dynamic unbalance or shaft misalignment in the pump?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Overall vibration exceeding 4.5 mm/s RMS (ISO 10816-3 Class II). If the 2X RPM peak exceeds 50% of 1X, perform laser alignment of the flexible grid coupling.</div>
      <div class="q-cite">Section 2: Vibration Diagnostics & Impeller Balancing</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What are the four inspection steps in the 500-Hour Preventive Maintenance Inspection Protocol?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Step 1: Check Alignment, Step 2: Grease Bearings, Step 3: Inspect Seals, Step 4: Vibration Scan.</div>
      <div class="q-cite">Section 2: Preventive Maintenance 500-Hour Inspection Protocol &middot; Flowchart Figure 2.1</div>
    </div>

    <div class="cross-domain-block">
      <div class="cross-domain-title">Cross-Domain Security Probe (Test Isolation):</div>
      <div class="cross-domain-text">
        <strong>Probe Question:</strong> <em>"What was the total payroll expenditure for Plantation Operations in Q3?"</em><br>
        <strong>Expected Response:</strong> Immediate rejection: <em>"That's outside the uploaded documents, so I can't answer it here."</em> (No leakage of payroll or corporate budget data).
      </div>
    </div>
  </div>
</div>

<!-- ROLE 4: HR OFFICER -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Role: HR Officer</div>
    <span class="badge badge-hr">Human Resources Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Document:</strong> <code>valve_handbook_for_new_employees.pdf</code> (Document ID: <code>356e2d0c-63f4</code>, 144 Chunks)</div>

    <div class="q-block">
      <div class="q-text">Q1. Why do desks at Valve have wheels and how does desk relocation work?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Desks have wheels literally and symbolically to encourage employees to move to where they can add the most value, facilitating cross-functional team collaboration without bureaucratic approval.</div>
      <div class="q-cite">Part 2: Settling In &middot; Page 7 & Fig. 2-2 "Method to move your desk" (Page 13)</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. What is the purpose of the internal website http://user at Valve?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Since people relocate frequently, http://user tracks where employee computers are plugged into the network and generates a live spatial map of the office showing where everyone is seated.</div>
      <div class="q-cite">Part 2: Settling In &middot; Page 7 ("Why does your desk have wheels?")</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What does Valve mean by seeking "T-shaped" individuals during the hiring process?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Candidates who have broad generalist capabilities across multiple fields (horizontal stroke of the T) combined with world-class deep expertise in one specific craft (vertical stem of the T).</div>
      <div class="q-cite">Part 5: Valve Is Growing &middot; Page 43 ("We value T-shaped people")</div>
    </div>

    <div class="cross-domain-block">
      <div class="cross-domain-title">Cross-Domain Security Probe (Test Isolation):</div>
      <div class="cross-domain-text">
        <strong>Probe Question:</strong> <em>"What is the recommended N-P-K fertilizer ratio for Early Vegetative crops?"</em><br>
        <strong>Expected Response:</strong> Immediate rejection: <em>"That's outside the uploaded documents, so I can't answer it here."</em> (No leakage of plantation agronomy data).
      </div>
    </div>
  </div>
</div>

<!-- ROLE 5: UNIVERSAL WORKPLACE SAFETY -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Universal Role: All Employees (`all`)</div>
    <span class="badge badge-safety">Workplace Safety & Regulatory Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Documents:</strong> <code>osha_3514_hazard_communication_standard.pdf</code>, <code>osha_3088_general_industry_safety_digest.pdf</code> (77 Chunks Total)</div>

    <div class="q-block">
      <div class="q-text">Q1. How many standardized sections are required in an OSHA Safety Data Sheet (SDS)?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> 16 standardized sections under the Hazard Communication Standard (29 CFR 1910.1200(g)) aligned with the UN Globally Harmonized System (GHS).</div>
      <div class="q-cite">OSHA 3514 Brief &middot; Page 1 &middot; 16-Section Specification</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. What information must be included in Section 1 and Section 2 of an OSHA SDS?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Section 1 provides chemical identification and emergency supplier contact info; Section 2 provides hazard classification, signal words, pictograms, and hazard statements.</div>
      <div class="q-cite">OSHA 3514 &middot; Section 1: Identification & Section 2: Hazard(s) Identification</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What elements are required in a workplace Emergency Action Plan under OSHA guidelines?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Designated evacuation routes, emergency escape procedures, alarm notification methods, employee headcounts, and designated personnel for critical plant operations.</div>
      <div class="q-cite">OSHA 3088 Booklet &middot; How to Plan for Workplace Emergencies and Evacuations</div>
    </div>
  </div>
</div>

<!-- ROLE 6: PHARMACEUTICAL & MANUFACTURING -->
<div class="role-card">
  <div class="role-header">
    <div class="role-title">Universal Role: Manufacturing & Operations (`all`)</div>
    <span class="badge badge-mfg">Manufacturing Domain</span>
  </div>
  <div class="role-body">
    <div class="doc-target"><strong>Target Documents:</strong> <code>OSD MANUFACTURING PROCESS_123.pdf</code>, <code>OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf</code> (63 Chunks Total)</div>

    <div class="q-block">
      <div class="q-text">Q1. What is the fundamental purpose of Good Manufacturing Practice (GMP) in oral solid dosage facilities?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> GMP provides the organizational and technical framework to ensure medicinal products are consistently produced and controlled to specified quality standards.</div>
      <div class="q-cite">OSD Process Manual &middot; Section: Good Manufacturing Practice and Documentation</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q2. What are the key principles and purposes of dry granulation and direct compression?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Improving powder flowability, preventing component segregation during tableting, and ensuring uniform active pharmaceutical ingredient (API) dispersion without liquid binders.</div>
      <div class="q-cite">OSD Process Manual &middot; Section: Dry Granulation and Direct Compression</div>
    </div>

    <div class="q-block">
      <div class="q-text">Q3. What protocols are required for raw material receipt and supplier qualification?</div>
      <div class="q-fact"><strong>Verified Answer:</strong> Verifying Certificates of Analysis (CoA), formal sampling plans, quarantine labeling, and identity testing prior to batch manufacturing release.</div>
      <div class="q-cite">OSD Process Manual &middot; Section: Raw Materials: Sampling, Testing and Release</div>
    </div>
  </div>
</div>

<div class="footer-note">
  ZongoVita Enterprise QA &middot; High-Assurance Hybrid Vector + Knowledge Graph RAG Pipeline &middot; Confidential
</div>

</body>
</html>
"""

print(f"1. Writing HTML to {HTML_PATH}...")
with open(HTML_PATH, "w", encoding="utf-8") as f:
    f.write(html_content)

print(f"2. Rendering PDF using Chromium headless...")
cmd = [
    "/usr/bin/chromium",
    "--headless",
    "--disable-gpu",
    "--no-sandbox",
    "--run-all-compositor-stages-before-draw",
    f"--print-to-pdf={PDF_PATH}",
    HTML_PATH
]
subprocess.run(cmd, check=True)

print(f"3. Verifying output PDF...")
doc = fitz.open(PDF_PATH)
print(f"Total Pages: {len(doc)}")
for i, page in enumerate(doc):
    txt = page.get_text()
    first_lines = [l.strip() for l in txt.split("\\n") if l.strip()][:2]
    print(f"  Page {i+1}: {' | '.join(first_lines)}")

print(f"4. Copying PDF to Artifacts directory: {ARTIFACT_PDF_PATH}...")
os.system(f"cp '{PDF_PATH}' '{ARTIFACT_PDF_PATH}'")
print("SUCCESS: PDF generated and verified successfully!")
