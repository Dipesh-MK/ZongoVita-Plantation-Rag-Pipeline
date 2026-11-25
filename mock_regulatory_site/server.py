#!/usr/bin/env python3
"""Simulated Regulatory Agency Portal (Mock Testing Website).

Hosted locally on port 8088 for testing web knowledge sync,
change detection, diff generation, and regulatory precedence.

Features:
- Detailed regulatory specifications (Sterile Processing, Calibration, Cold Chain).
- Live Interactive Rule Editor: Change rules via web UI or API to trigger real-time diffs in ZongoVita Admin.
- Pre-configured toggle buttons to quickly simulate regulatory revisions.
- Compliant robots.txt and sitemap.xml.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Dict
from urllib.parse import parse_qs, urlparse

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("mock_reg_portal")

PORT = 8088

# Storage for dynamic regulatory clauses
DEFAULT_RULES: Dict[str, Dict[str, str]] = {
    "sterile-processing": {
        "title": "Guidance for Sterile Processing & Bioburden Control (Code: GBRA-2026-SP)",
        "updated": "2026-11-20",
        "version": "Rev 4.1",
        "content": """## Section 1: Scope and Applicability
This standard applies to all commercial sterile fill-finish operations and biological formulation facilities.

## Section 2: Cleanroom Air Exchange Standards
1. ISO Class 5 filling suites must maintain a mandatory minimum threshold of **60 air changes per hour**.
2. Unidirectional airflow velocity at the working face must be maintained at **0.45 meters per second +/- 20%**.
3. Continuous particle monitoring is required during all active filling operations.

## Section 3: Pressure Gauge Recalibration Requirements
1. Pressure gauges installed on sterile barrier isolators and SIP loops must be recalibrated **semi-annually every 6 months**.
2. Master reference calibration instruments must possess NIST-traceable certification renewed annually.
3. Any gauge found out of tolerance by more than **0.5% full scale** requires immediate deviation investigation.

## Section 4: Autoclave Biohazard Decontamination Hold Times
1. Biohazard liquid waste and microbial batch cultures must undergo a minimum exposure of **60 minutes at 121.5°C**.
2. Biological indicator spore strips (Geobacillus stearothermophilus 10^6) must be included in every load.
""",
    },
    "equipment-calibration": {
        "title": "Mandatory Standards for Critical Manufacturing Equipment Calibration (Code: GBRA-2026-CAL)",
        "updated": "2026-11-20",
        "version": "Rev 3.0",
        "content": """## Section 1: Precision Balances and Micro-Dispensing
1. Analytical balances used for active ingredient dispensing must be verified daily with certified Class E2 weights.
2. Calibration verification must demonstrate linearity within **0.05 mg** across the full operating range.

## Section 2: Dynamic Pelletizing & Extrusion Machinery
1. High-pressure hydraulic power packs must exclusively utilize **ISO VG 68 heavy grade** anti-wear fluid.
2. Pelletizer main hydraulic relief valves must be hydro-tested and certified every **12 months**.
3. Extruder barrel zone 3 steady-state operating temperature must be controlled at **165°C**.

## Section 3: Torque Specifications and Structural Fasteners
1. Reactor top agitator flange M16 grade 8.8 bolts must be torqued in cross-pattern to **110 Nm**.
2. Gasket replacement requires 100% replacement of split-ring lock washers.
""",
    },
    "cold-chain-biologics": {
        "title": "Enzymatic and Biological Drug Storage Guidelines (Code: GBRA-2026-CC)",
        "updated": "2026-11-20",
        "version": "Rev 2.2",
        "content": """## Section 1: Temperature Ceilings for Enzyme Stocks
1. Bulk enzymatic cultures and intermediate biologics must be maintained at a strict maximum ceiling of **4°C**.
2. Continuous digital dataloggers must record ambient temperature at intervals no greater than **5 minutes**.

## Section 2: Excursion Notification Windows
1. Any refrigerated drug storage excursion exceeding 2 hours duration must be electronically reported within **2 hours**.
2. Products exposed to temperatures exceeding 10°C must be immediately placed in quarantine pending potency testing.
""",
    },
}

RULES_FILE = Path(__file__).resolve().parent / "rules_store.json"
RULES_STORE = dict(DEFAULT_RULES)
if RULES_FILE.exists():
    try:
        with open(RULES_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
            if isinstance(saved, dict):
                RULES_STORE.update(saved)
    except Exception as e:
        logger.warning("Could not load persisted rules: %s", e)

def save_rules_store() -> None:
    try:
        with open(RULES_FILE, "w", encoding="utf-8") as f:
            json.dump(RULES_STORE, f, indent=2)
    except Exception as e:
        logger.error("Could not persist rules: %s", e)


class RegulatorySiteHandler(BaseHTTPRequestHandler):
    def _send_html(self, content: str, status: int = 200) -> None:
        try:
            body = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("Client disconnected before HTML could be sent")

    def _send_text(self, text: str, content_type: str = "text/plain") -> None:
        try:
            body = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("Client disconnected before text could be sent")

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not path:
            path = "/"

        if path == "/robots.txt":
            self._send_text("User-agent: *\nAllow: /\n\nSitemap: http://127.0.0.1:8088/sitemap.xml\n")
            return

        if path == "/sitemap.xml":
            xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>http://127.0.0.1:8088/</loc></url>
  <url><loc>http://127.0.0.1:8088/rules/sterile-processing</loc></url>
  <url><loc>http://127.0.0.1:8088/rules/equipment-calibration</loc></url>
  <url><loc>http://127.0.0.1:8088/rules/cold-chain-biologics</loc></url>
</urlset>"""
            self._send_text(xml, content_type="application/xml")
            return

        if path == "/api/rules":
            self._send_text(json.dumps(RULES_STORE), content_type="application/json")
            return

        if path == "/":
            self._render_home()
            return

        if path.startswith("/rules/"):
            rule_slug = path.split("/")[-1]
            if rule_slug in RULES_STORE:
                self._render_rule_page(rule_slug)
                return

        self._send_html("<h1>404 Regulatory Document Not Found</h1>", status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/modify-rule":
            length = int(self.headers.get("Content-Length", 0))
            data = self.rfile.read(length)
            try:
                payload = json.loads(data.decode("utf-8"))
                rule_slug = (payload.get("slug") or "").strip().lower()
                new_content = payload.get("content", "").strip()
                new_version = payload.get("version", "Rev 5.0").strip()
                new_title = payload.get("title", "").strip()
                if rule_slug and new_content:
                    today_str = datetime.now().strftime("%Y-%m-%d")
                    if rule_slug not in RULES_STORE:
                        RULES_STORE[rule_slug] = {
                            "title": new_title or rule_slug.replace("-", " ").title(),
                            "updated": f"{today_str} (Live Custom)",
                            "version": new_version or "Rev 1.0",
                            "content": new_content,
                        }
                    else:
                        if new_title:
                            RULES_STORE[rule_slug]["title"] = new_title
                        RULES_STORE[rule_slug]["content"] = new_content
                        RULES_STORE[rule_slug]["version"] = new_version
                        RULES_STORE[rule_slug]["updated"] = f"{today_str} (Live Edit)"
                    logger.info("Rule '%s' updated dynamically.", rule_slug)
                    save_rules_store()
                    self._send_text(json.dumps({"status": "ok", "message": f"Rule '{rule_slug}' updated and published to website!", "slug": rule_slug}), "application/json")
                    return
            except Exception as e:
                logger.error("Failed to update rule: %s", e)

        if parsed.path == "/api/reset":
            RULES_STORE.clear()
            RULES_STORE.update(DEFAULT_RULES)
            save_rules_store()
            self._send_text(json.dumps({"status": "ok", "message": "All rules reset to original defaults"}), "application/json")
            return

        self._send_html("<h1>400 Bad Request</h1>", status=400)

    def _render_home(self) -> None:
        links_html = "".join([
            f"""
            <div class="rule-card">
                <h3><a href="/rules/{slug}">{info['title']}</a></h3>
                <div class="badge-row">
                    <span class="badge ver">{info['version']}</span>
                    <span class="badge date">Effective: {info['updated']}</span>
                    <span class="badge status">Official Rule</span>
                </div>
                <p>Governing statutory mandate. Crawl seed URL: <code>http://127.0.0.1:8088/rules/{slug}</code></p>
                <div class="card-actions">
                    <a class="btn" href="/rules/{slug}">Read Full Text</a>
                </div>
            </div>
            """
            for slug, info in RULES_STORE.items()
        ])

        page = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>GBRA Regulatory Standards Portal (Mock Testing Environment)</title>
<style>
    body {{
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        background: #f8fafc;
        color: #0f172a;
        margin: 0;
        padding: 0;
        line-height: 1.6;
    }}
    .header {{
        background: #0f172a;
        color: #ffffff;
        padding: 24px 32px;
        border-bottom: 4px solid #2563eb;
    }}
    .header h1 {{ margin: 0 0 8px 0; font-size: 24px; }}
    .header p {{ margin: 0; color: #94a3b8; font-size: 14px; }}
    .container {{
        max-width: 960px;
        margin: 30px auto;
        padding: 0 20px;
    }}
    .notice-banner {{
        background: #eff6ff;
        border-left: 4px solid #3b82f6;
        padding: 16px 20px;
        border-radius: 6px;
        margin-bottom: 25px;
        font-size: 14px;
        color: #1e40af;
    }}
    .rule-card {{
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 20px;
        margin-bottom: 16px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }}
    .rule-card h3 {{ margin: 0 0 10px 0; font-size: 18px; }}
    .rule-card a {{ color: #2563eb; text-decoration: none; font-weight: 600; }}
    .rule-card a:hover {{ text-decoration: underline; }}
    .badge-row {{ display: flex; gap: 8px; margin-bottom: 10px; }}
    .badge {{
        font-size: 11px;
        font-weight: 700;
        padding: 2px 8px;
        border-radius: 4px;
        text-transform: uppercase;
    }}
    .badge.ver {{ background: #dbeafe; color: #1e40af; }}
    .badge.date {{ background: #f1f5f9; color: #475569; }}
    .badge.status {{ background: #dcfce7; color: #166534; }}
    .btn {{
        display: inline-block;
        background: #2563eb;
        color: #ffffff !important;
        padding: 6px 14px;
        border-radius: 6px;
        font-size: 13px;
        cursor: pointer;
        border: none;
    }}
    .editor-box {{
        background: #ffffff;
        border: 2px solid #3b82f6;
        border-radius: 8px;
        padding: 24px;
        margin-top: 30px;
        box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
    }}
    .editor-box h2 {{ margin-top: 0; font-size: 18px; color: #1e3a8a; }}
    .form-group {{ margin-bottom: 14px; }}
    .form-group label {{ display: block; font-size: 13px; font-weight: 600; color: #334155; margin-bottom: 4px; }}
    .form-control {{
        width: 100%;
        box-sizing: border-box;
        padding: 8px 12px;
        border: 1px solid #cbd5e1;
        border-radius: 6px;
        font-size: 13px;
        font-family: inherit;
    }}
    .form-control:focus {{ outline: none; border-color: #2563eb; ring: 2px solid #bfdbfe; }}
    textarea.form-control {{
        font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
        font-size: 13px;
        line-height: 1.5;
        resize: vertical;
        min-height: 180px;
    }}
    .editor-btn-row {{ display: flex; gap: 10px; align-items: center; margin-top: 16px; flex-wrap: wrap; }}
    .btn-confirm {{
        background: #16a34a;
        color: white;
        border: none;
        padding: 10px 20px;
        border-radius: 6px;
        font-size: 13px;
        font-weight: 700;
        cursor: pointer;
        display: flex;
        align-items: center;
        gap: 6px;
    }}
    .btn-confirm:hover {{ background: #15803d; }}
    .status-msg {{
        display: none;
        padding: 12px 16px;
        border-radius: 6px;
        margin-top: 14px;
        font-size: 13px;
        font-weight: 600;
    }}
    .status-msg.success {{ background: #dcfce7; color: #166534; border: 1px solid #86efac; }}
    .preset-btn {{
        background: #0284c7;
        color: white;
        border: none;
        padding: 8px 14px;
        border-radius: 6px;
        margin-right: 8px;
        margin-bottom: 8px;
        cursor: pointer;
        font-size: 12px;
        font-weight: 600;
    }}
    .preset-btn.reset {{ background: #64748b; }}
</style>
<script>
let STORE_DATA = {{}};

async function loadStoreData() {{
    try {{
        const res = await fetch('/api/rules');
        STORE_DATA = await res.json();
        onRuleSelectChange();
    }} catch (e) {{
        console.error('Failed to load rules JSON:', e);
    }}
}}

function onRuleSelectChange() {{
    const slug = document.getElementById('rule-selector').value;
    if (slug === '__new__') {{
        document.getElementById('editor-title').value = '';
        document.getElementById('editor-slug').value = '';
        document.getElementById('editor-slug').readOnly = false;
        document.getElementById('editor-version').value = 'Rev 1.0';
        document.getElementById('editor-content').value = '## Section 1: Scope\\nType your custom regulation text here...';
    }} else if (STORE_DATA[slug]) {{
        const r = STORE_DATA[slug];
        document.getElementById('editor-title').value = r.title || '';
        document.getElementById('editor-slug').value = slug;
        document.getElementById('editor-slug').readOnly = true;
        document.getElementById('editor-version').value = (r.version || 'Rev 1.0') + '-Edited';
        document.getElementById('editor-content').value = r.content || '';
    }}
}}

async function publishCustomContent() {{
    const slug = (document.getElementById('editor-slug').value || '').trim().toLowerCase().replace(/[^a-z0-9_-]/g, '-');
    const title = (document.getElementById('editor-title').value || '').trim();
    const version = (document.getElementById('editor-version').value || '').trim() || 'Rev 5.0';
    const content = (document.getElementById('editor-content').value || '').trim();

    if (!slug) {{
        alert('Please specify a URL slug for this document (e.g. sterile-processing or custom-gmp)');
        return;
    }}
    if (!content) {{
        alert('Please enter content in the typing area before confirming.');
        return;
    }}

    const btn = document.getElementById('btn-confirm-publish');
    btn.disabled = true;
    btn.textContent = 'Publishing...';

    try {{
        const res = await fetch('/api/modify-rule', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json'}},
            body: JSON.stringify({{slug: slug, title: title, version: version, content: content}})
        }});
        const data = await res.json();
        const stat = document.getElementById('editor-status');
        stat.className = 'status-msg success';
        stat.style.display = 'block';
        stat.innerHTML = '<strong>Published to Website!</strong> Document is live at: <a href="/rules/' + slug + '" target="_blank" style="color: #166534; text-decoration: underline;">/rules/' + slug + '</a>.<br>You can now go to ZongoVita Admin and click <strong>Sync</strong> to test scrapers, chunking, and diff generation on your custom text.';
        
        btn.textContent = 'Confirmed & Published!';
        setTimeout(() => {{
            btn.disabled = false;
            btn.textContent = 'Confirm & Publish to Website';
        }}, 3000);
    }} catch (err) {{
        alert('Failed to publish: ' + err.message);
        btn.disabled = false;
        btn.textContent = 'Confirm & Publish to Website';
    }}
}}

async function applyPreset(slug, newText, ver) {{
    const res = await fetch('/api/modify-rule', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{slug: slug, content: newText, version: ver}})
    }});
    const data = await res.json();
    alert('SUCCESS: ' + data.message + '\\nNow click "Sync" in ZongoVita Admin to see the live diff & review item!');
    window.location.reload();
}}

async function resetAll() {{
    if (!confirm('Reset all rules back to original defaults?')) return;
    await fetch('/api/reset', {{method: 'POST'}});
    alert('All rules reset to original defaults.');
    window.location.reload();
}}

window.addEventListener('DOMContentLoaded', loadStoreData);
</script>
</head>
<body>
    <div class="header">
        <h1>Global Bio-Pharma Regulatory Agency (GBRA)</h1>
        <p>Official Statutory Portal & Rule Repository (Simulated Local Testing Sandbox)</p>
    </div>
    <div class="container">
        <div class="notice-banner">
            <strong>Testing Instructions:</strong> Add this site or any subpage into the <strong>ZongoVita Admin Dashboard</strong> (<a href="http://127.0.0.1:8000/admin" target="_blank">http://127.0.0.1:8000/admin</a>).<br>
            Crawl Seed URL: <code>http://127.0.0.1:8088/</code> or <code>http://127.0.0.1:8088/rules/sterile-processing</code>.
        </div>

        <h2>Published Regulatory Directives</h2>
        {links_html}

        <!-- Custom Editable Typing Area with Confirm Button -->
        <div class="editor-box">
            <h2>Custom Directive & Document Editor (Frontend Typing Area)</h2>
            <p style="font-size: 13px; color: #475569; margin-bottom: 16px;">
                Type your own custom information or regulations below and click <strong>Confirm & Publish to Website</strong>.
                The changes will instantly become live on this simulated website so you can test scraping, change detection, and diff generation in ZongoVita.
            </p>

            <div class="form-group">
                <label>Select Directive to Edit / Create:</label>
                <select id="rule-selector" class="form-control" onchange="onRuleSelectChange()">
                    <option value="sterile-processing">Sterile Processing & Bioburden Control (/rules/sterile-processing)</option>
                    <option value="equipment-calibration">Critical Manufacturing Equipment Calibration (/rules/equipment-calibration)</option>
                    <option value="cold-chain-biologics">Enzymatic and Biological Drug Storage Guidelines (/rules/cold-chain-biologics)</option>
                    <option value="__new__">+ Create New Custom Regulation / Page...</option>
                </select>
            </div>

            <div style="display: flex; gap: 12px;">
                <div class="form-group" style="flex: 2;">
                    <label>Document Title:</label>
                    <input type="text" id="editor-title" class="form-control" placeholder="e.g. Guidance for Tablet Compression & Quality Control" />
                </div>
                <div class="form-group" style="flex: 1;">
                    <label>URL Slug (/rules/slug):</label>
                    <input type="text" id="editor-slug" class="form-control" readonly />
                </div>
                <div class="form-group" style="flex: 1;">
                    <label>Version Tag:</label>
                    <input type="text" id="editor-version" class="form-control" placeholder="Rev 5.0" />
                </div>
            </div>

            <div class="form-group">
                <label>Document Content (Markdown / Text):</label>
                <textarea id="editor-content" class="form-control" placeholder="Type or paste your custom regulation sections and rules here..."></textarea>
            </div>

            <div class="editor-btn-row">
                <button id="btn-confirm-publish" class="btn-confirm" onclick="publishCustomContent()">
                    Confirm & Publish to Website
                </button>
                <button class="preset-btn reset" onclick="resetAll()">
                    Reset All to Defaults
                </button>
            </div>

            <div id="editor-status" class="status-msg"></div>

            <hr style="border: 0; border-top: 1px dashed #cbd5e1; margin: 20px 0 16px 0;">

            <div style="font-size: 12px; color: #64748b; font-weight: 600; margin-bottom: 8px;">Quick One-Click Test Presets:</div>
            <button class="preset-btn" onclick="applyPreset('sterile-processing', '## Section 1: Scope\\nModified rule.\\n\\n## Section 2: Cleanroom Air Changes\\nISO Class 5 filling suites must maintain a mandatory minimum threshold of **120 air changes per hour** (STRICTER UPDATE).\\n\\n## Section 3: Pressure Gauge Recalibration\\nPressure gauges must be recalibrated **quarterly every 3 months** (NEW FREQUENCY).', 'Rev 5.0-Emergency')">
                Preset: Sterile Air Changes 120/hr & Gauges 3 mo
            </button>
            <button class="preset-btn" onclick="applyPreset('cold-chain-biologics', '## Section 1: Temperature Ceilings\\nBulk enzymatic cultures must not exceed a maximum ceiling of **2°C** (UPDATED CEILING).\\n\\n## Section 2: Excursions\\nAny excursion exceeding 30 minutes must be reported within **1 hour**.', 'Rev 3.0-Critical')">
                Preset: Cold Chain 2°C & Excursions 1 hr
            </button>
        </div>
    </div>
</body>
</html>"""
        self._send_html(page)

    def _render_rule_page(self, slug: str) -> None:
        info = RULES_STORE[slug]
        content_lines = info["content"].split("\n")
        rendered_paragraphs = []
        for line in content_lines:
            line_str = line.strip()
            if line_str.startswith("## "):
                rendered_paragraphs.append(f"<h2>{line_str[3:]}</h2>")
            elif line_str.startswith("1. ") or line_str.startswith("2. ") or line_str.startswith("3. "):
                rendered_paragraphs.append(f"<p class='num-item'>{line_str}</p>")
            elif line_str:
                rendered_paragraphs.append(f"<p>{line_str}</p>")

        body_html = "\n".join(rendered_paragraphs)

        page = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>{info['title']}</title>
<style>
    body {{
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        background: #f8fafc;
        color: #0f172a;
        margin: 0;
        padding: 0;
        line-height: 1.6;
    }}
    .header {{
        background: #0f172a;
        color: #ffffff;
        padding: 20px 32px;
        border-bottom: 4px solid #2563eb;
    }}
    .header a {{ color: #60a5fa; text-decoration: none; font-size: 13px; font-weight: 600; }}
    .header h1 {{ margin: 8px 0 0 0; font-size: 20px; }}
    .container {{
        max-width: 860px;
        margin: 30px auto;
        padding: 0 20px;
    }}
    .content-card {{
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 30px 40px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }}
    .meta-bar {{
        display: flex;
        gap: 12px;
        font-size: 12px;
        color: #64748b;
        border-bottom: 1px solid #e2e8f0;
        padding-bottom: 14px;
        margin-bottom: 24px;
    }}
    h2 {{
        font-size: 16px;
        font-weight: 700;
        color: #1e293b;
        border-left: 4px solid #2563eb;
        padding-left: 10px;
        margin-top: 24px;
    }}
    p {{ font-size: 14px; color: #334155; }}
    .num-item {{ margin-left: 10px; font-weight: 500; }}
    strong {{ color: #0f172a; }}
</style>
</head>
<body>
    <div class="header">
        <a href="/">&larr; Back to GBRA Regulatory Portal</a>
        <h1>{info['title']}</h1>
    </div>
    <div class="container">
        <div class="content-card">
            <div class="meta-bar">
                <span><strong>Version:</strong> {info['version']}</span>
                <span><strong>Last Updated:</strong> {info['updated']}</span>
                <span><strong>Authority:</strong> Governing Bio-Pharma Enforcement</span>
            </div>
            <article>
                {body_html}
            </article>
        </div>
    </div>
</body>
</html>"""
        self._send_html(page)


def run_mock_server() -> None:
    server_address = ("127.0.0.1", PORT)
    httpd = ThreadingHTTPServer(server_address, RegulatorySiteHandler)
    httpd.daemon_threads = True
    logger.info("Mock Regulatory Portal (Multi-Threaded) running at http://127.0.0.1:%d/", PORT)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down mock regulatory portal...")
        httpd.server_close()


if __name__ == "__main__":
    run_mock_server()
