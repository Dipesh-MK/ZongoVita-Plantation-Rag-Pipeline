#!/usr/bin/env python3
"""Master Orchestrator to generate all 3 Enterprise PDFs for ZongoVita:
1. ZongoVita_System_Requirements_Specification_SRS.pdf
2. ZongoVita_System_Design_Document_HLD_LLD.pdf
3. ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf
"""

import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT_DIR / "scripts"

PDFS = [
    ("SRS Document", "build_srs_pdf.py", ROOT_DIR / "ZongoVita_System_Requirements_Specification_SRS.pdf"),
    ("System Design (HLD/LLD)", "build_design_doc_pdf.py", ROOT_DIR / "ZongoVita_System_Design_Document_HLD_LLD.pdf"),
    ("Test Report & Coverage", "build_test_report_pdf.py", ROOT_DIR / "ZongoVita_Comprehensive_Test_Report_and_Coverage.pdf"),
]

def main():
    print("=" * 78)
    print("ZongoVita Enterprise Documentation Generator")
    print("Compiling 3 IEEE-Standard PDFs via Headless Chromium...")
    print("=" * 78)

    success = True
    for label, script_name, pdf_path in PDFS:
        script_file = SCRIPTS_DIR / script_name
        print(f"\n>>> Running {script_name} ({label})...")
        res = subprocess.run([sys.executable, str(script_file)], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"[FAIL] {script_name} failed:\n{res.stderr}", file=sys.stderr)
            success = False
        else:
            print(res.stdout.strip())
            if pdf_path.exists():
                size_kb = pdf_path.stat().st_size / 1024
                print(f"[VERIFIED] {pdf_path.name} | {size_kb:.1f} KB")
            else:
                print(f"[ERROR] Expected PDF not found: {pdf_path}", file=sys.stderr)
                success = False

    print("\n" + "=" * 78)
    if success:
        print("ALL 3 ENTERPRISE PDFS SUCCESSFULLY COMPILED!")
        for _, _, pdf_path in PDFS:
            try:
                import fitz
                doc = fitz.open(pdf_path)
                pages = len(doc)
                doc.close()
            except Exception:
                pages = "N/A"
            size_kb = pdf_path.stat().st_size / 1024
            print(f"  * {pdf_path.name}: {size_kb:.1f} KB | {pages} pages")
        print("=" * 78)
    else:
        print("Generation encountered errors. Please check the logs above.", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
