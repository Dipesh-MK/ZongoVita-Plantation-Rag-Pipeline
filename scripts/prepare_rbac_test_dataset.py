"""Generates authentic English multi-domain enterprise PDFs with tables and diagrams
for verifying Role-Based Access Control (RBAC) ingestion and retrieval scoping.

Domains:
1. Agronomy & Plantation Operations (agronomy_crop_sop.pdf) -> ["Plantation Worker", "Field Agronomist"]
2. Corporate Finance & Accounting (finance_q3_report.pdf) -> ["Accountant", "Admin"]
3. Industrial Machinery & Irrigation Pumps (machinery_pump_manual.pdf) -> ["Maintenance Engineer"]
4. General Workplace Safety & Health (workplace_safety_osha.pdf) -> ["all"] (Common to all roles)
"""

import io
from pathlib import Path
import fitz  # PyMuPDF
from PIL import Image, ImageDraw


DATASET_DIR = Path("data/sample_rbac_dataset")
DATASET_DIR.mkdir(parents=True, exist_ok=True)


def create_diagram_image(title: str, steps: list[str], color=(33, 115, 70)) -> bytes:
    """Generates a workflow diagram image with PIL."""
    img = Image.new("RGB", (600, 200), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)

    # Outer border
    draw.rectangle([2, 2, 597, 197], outline=(203, 213, 225), width=2)
    # Header bar
    draw.rectangle([2, 2, 597, 36], fill=color)
    draw.text((15, 10), title, fill=(255, 255, 255))

    # Boxes for steps
    n = len(steps)
    box_w = 520 // n
    for i, step in enumerate(steps):
        x1 = 20 + i * (box_w + 15)
        y1 = 65
        x2 = x1 + box_w
        y2 = 160
        draw.rounded_rectangle([x1, y1, x2, y2], radius=8, fill=(255, 255, 255), outline=color, width=2)
        draw.text((x1 + 10, y1 + 12), f"Step {i+1}", fill=color)
        draw.text((x1 + 10, y1 + 35), step, fill=(30, 41, 59))

        # Arrow to next step
        if i < n - 1:
            ax = x2 + 3
            ay = 112
            draw.line([(ax, ay), (ax + 9, ay)], fill=(100, 116, 139), width=2)
            draw.polygon([(ax + 9, ay - 4), (ax + 14, ay), (ax + 9, ay + 4)], fill=(100, 116, 139))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def draw_table(page, x: float, y: float, col_widths: list[float], rows: list[list[str]], header_color=(0.1, 0.3, 0.5)):
    """Draws a professional bordered table on a PyMuPDF page."""
    current_y = y
    row_height = 22.0

    for row_idx, row in enumerate(rows):
        current_x = x
        is_header = (row_idx == 0)

        # Draw row background
        total_w = sum(col_widths)
        if is_header:
            page.draw_rect(fitz.Rect(x, current_y, x + total_w, current_y + row_height), fill=header_color, color=None)
        elif row_idx % 2 == 1:
            page.draw_rect(fitz.Rect(x, current_y, x + total_w, current_y + row_height), fill=(0.95, 0.96, 0.98), color=None)

        for col_idx, cell_text in enumerate(row):
            w = col_widths[col_idx]
            rect = fitz.Rect(current_x, current_y, current_x + w, current_y + row_height)
            # Border
            page.draw_rect(rect, color=(0.8, 0.83, 0.88), width=0.7)

            # Text
            text_color = (1, 1, 1) if is_header else (0.1, 0.1, 0.15)
            font_size = 9 if is_header else 8.5
            font_name = "helv"
            page.insert_text((current_x + 6, current_y + 15), str(cell_text), fontsize=font_size, fontname=font_name, color=text_color)
            current_x += w

        current_y += row_height

    return current_y + 15


def generate_agronomy_pdf():
    """Generates agronomy_crop_sop.pdf."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4

    # Title header
    page.draw_rect(fitz.Rect(30, 30, 565, 80), fill=(0.12, 0.45, 0.25))
    page.insert_text((45, 60), "STANDARD OPERATING PROCEDURE: CROP FERTILIZATION & AGRONOMY", fontsize=13, fontname="helv", color=(1, 1, 1))
    page.insert_text((45, 73), "Document ID: AGR-SOP-2026-V1 • Target Roles: Plantation Worker, Field Agronomist", fontsize=8.5, fontname="helv", color=(0.85, 0.95, 0.88))

    # Section 1
    y = 105
    page.insert_text((35, y), "1. Plantation Crop Spacing & Density Specifications", fontsize=11, fontname="helv", color=(0.12, 0.45, 0.25))
    y += 18
    text1 = (
        "Optimal coffee tree spacing requires 2.5 meters between rows and 1.5 meters between individual saplings, "
        "yielding a target density of 2,666 trees per hectare. Soil pH must be maintained between 6.0 and 6.5. "
        "Liming with agricultural dolomite (calcium magnesium carbonate) should be performed 45 days prior to monsoon planting."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 50), text1, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Table 1: NPK Schedule
    y += 55
    page.insert_text((35, y), "Table 1.1: Annual NPK Macronutrient Application Schedule", fontsize=10, fontname="helv", color=(0.1, 0.2, 0.3))
    y += 10
    col_w = [110, 85, 85, 85, 90, 75]
    table_rows = [
        ["Growth Stage", "Nitrogen (N)", "Phosphate (P2O5)", "Potassium (K2O)", "Dosage (kg/ha)", "Timing"],
        ["Early Vegetative", "40%", "30%", "20%", "150 kg/ha", "April - May"],
        ["Pre-Flowering", "20%", "45%", "25%", "180 kg/ha", "July - August"],
        ["Fruit Development", "25%", "15%", "45%", "220 kg/ha", "October"],
        ["Post-Harvest Recovery", "15%", "10%", "10%", "100 kg/ha", "January"],
    ]
    y = draw_table(page, 35, y, col_w, table_rows, header_color=(0.12, 0.45, 0.25))

    # Section 2
    y += 5
    page.insert_text((35, y), "2. Organic Pest & Coffee Borer Beetle Management", fontsize=11, fontname="helv", color=(0.12, 0.45, 0.25))
    y += 18
    text2 = (
        "Infestation of Hypothenemus hampei (Coffee Berry Borer) must be mitigated using integrated pest management (IPM). "
        "Install 20 Brocap pheromone traps per hectare at branch height. In certified organic zones, apply Beauveria bassiana "
        "spore suspension at 2.5 x 10^10 conidia/liter during overcast conditions at dusk."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text2, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Embedded Diagram
    y += 55
    diagram_bytes = create_diagram_image(
        "Agronomy IPM Pest Control Lifecycle",
        ["Soil Sampling", "Trap Setup", "Biocontrol", "Yield Audit"],
        color=(33, 115, 70),
    )
    img_rect = fitz.Rect(35, y, 560, y + 150)
    page.insert_image(img_rect, stream=diagram_bytes)
    y += 155
    page.insert_text((45, y), "Figure 1: Standardized 4-Phase Integrated Pest Management (IPM) Workflow.", fontsize=8, fontname="helv", color=(0.4, 0.45, 0.5))

    out_path = DATASET_DIR / "agronomy_crop_sop.pdf"
    doc.save(str(out_path))
    doc.close()
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")


def generate_finance_pdf():
    """Generates finance_q3_report.pdf."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    # Title header
    page.draw_rect(fitz.Rect(30, 30, 565, 80), fill=(0.15, 0.25, 0.45))
    page.insert_text((45, 60), "CONFIDENTIAL: Q3 FINANCIAL STATEMENT & PAYROLL EXPENDITURES", fontsize=13, fontname="helv", color=(1, 1, 1))
    page.insert_text((45, 73), "Document ID: FIN-Q3-2026-REP • Target Roles: Accountant, Admin", fontsize=8.5, fontname="helv", color=(0.85, 0.9, 0.98))

    y = 105
    page.insert_text((35, y), "1. Executive Financial Summary & Balance Sheet", fontsize=11, fontname="helv", color=(0.15, 0.25, 0.45))
    y += 18
    text1 = (
        "Total revenue for Q3 2026 reached $4,850,000 USD against operating expenses of $3,210,000 USD, "
        "yielding an operating EBITDA margin of 33.8%. Net accounts receivable totaled $780,000 USD with average DSO "
        "of 38 days. Cash reserves stood at $1,420,000 USD deposited across tier-1 treasury accounts."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text1, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Table 1: Financial Performance
    y += 50
    page.insert_text((35, y), "Table 2.1: Q3 Balance Sheet & Division Payroll Breakdown", fontsize=10, fontname="helv", color=(0.1, 0.2, 0.3))
    y += 10
    col_w = [140, 100, 95, 95, 100]
    table_rows = [
        ["Department / Division", "Headcount", "Payroll (USD)", "Operating Capex", "Budget Variance"],
        ["Plantation Operations", "185", "$485,000", "$120,000", "-2.4% (Under)"],
        ["Processing & Milling", "42", "$195,000", "$85,000", "+1.1% (Over)"],
        ["Engineering Maintenance", "28", "$165,000", "$94,000", "0.0% (On Target)"],
        ["Agronomy & Soil Lab", "14", "$98,000", "$32,000", "-4.2% (Under)"],
        ["Corporate & Accounting", "12", "$142,000", "$18,000", "-1.0% (Under)"],
    ]
    y = draw_table(page, 35, y, col_w, table_rows, header_color=(0.15, 0.25, 0.45))

    # Section 2: Depreciation
    y += 5
    page.insert_text((35, y), "2. Fixed Asset Depreciation Schedule", fontsize=11, fontname="helv", color=(0.15, 0.25, 0.45))
    y += 18
    text2 = (
        "Depreciation on heavy agricultural tractors and industrial milling equipment is recognized straight-line "
        "over 7 years with a 10% salvage value. Irrigation pump installations are depreciated over 10 years straight-line. "
        "Tax depreciation reflects Section 179 accelerated write-offs of $250,000 USD."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text2, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Embedded Diagram
    y += 50
    diagram_bytes = create_diagram_image(
        "Quarterly Financial Audit & Tax Filing Cycle",
        ["Trial Balance", "Payroll Audit", "EBITDA Review", "SEC/Tax Filing"],
        color=(26, 54, 93),
    )
    img_rect = fitz.Rect(35, y, 560, y + 150)
    page.insert_image(img_rect, stream=diagram_bytes)
    y += 155
    page.insert_text((45, y), "Figure 2: Corporate Financial Close & Tax Verification Milestone Schedule.", fontsize=8, fontname="helv", color=(0.4, 0.45, 0.5))

    out_path = DATASET_DIR / "finance_q3_report.pdf"
    doc.save(str(out_path))
    doc.close()
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")


def generate_machinery_pdf():
    """Generates machinery_pump_manual.pdf."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    # Title header
    page.draw_rect(fitz.Rect(30, 30, 565, 80), fill=(0.7, 0.35, 0.1))
    page.insert_text((45, 60), "TECHNICAL MANUAL: HIGH-PRESSURE CENTRIFUGAL IRRIGATION PUMPS", fontsize=13, fontname="helv", color=(1, 1, 1))
    page.insert_text((45, 73), "Document ID: ENG-PUMP-450X • Target Roles: Maintenance Engineer", fontsize=8.5, fontname="helv", color=(0.98, 0.92, 0.85))

    y = 105
    page.insert_text((35, y), "1. Hydraulic Specifications & Motor Operating Tolerances", fontsize=11, fontname="helv", color=(0.7, 0.35, 0.1))
    y += 18
    text1 = (
        "The Model 450X is a dual-stage horizontal centrifugal pump designed for raw river water intake and agricultural drip lines. "
        "Maximum allowable suction head (NPSHr) is 3.2 meters. Operating the pump below minimum continuous stable flow (MCSF) "
        "of 45 m3/h causes severe internal recirculation cavitation and premature impeller erosion."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text1, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Table 1: Pump Engineering Specs
    y += 50
    page.insert_text((35, y), "Table 3.1: Model 450X Operational Parameters & Lubrication", fontsize=10, fontname="helv", color=(0.1, 0.2, 0.3))
    y += 10
    col_w = [110, 95, 95, 115, 115]
    table_rows = [
        ["Parameter", "Rated Value", "Max Tolerance", "Service Interval", "Lubricant Spec"],
        ["Flow Rate (Q)", "180 m3/h", "210 m3/h", "5,000 Hours", "ISO VG 46 Turbine Oil"],
        ["Discharge Head (H)", "85 meters", "92 meters", "Monthly Check", "N/A"],
        ["Impeller Speed", "2,950 RPM", "3,100 RPM", "Quarterly Strobe", "Lithium Complex EP2"],
        ["Bearing Temperature", "65 deg C", "82 deg C Limit", "Continuous PT100", "Synthetic Polyalphaolefin"],
        ["Mechanical Seal Flush", "Plan 11 (8 L/min)", "Plan 32 External", "Annual Rebuild", "Silicon Carbide Faces"],
    ]
    y = draw_table(page, 35, y, col_w, table_rows, header_color=(0.7, 0.35, 0.1))

    # Section 2: Troubleshooting
    y += 5
    page.insert_text((35, y), "2. Vibration Diagnostics & Impeller Balancing", fontsize=11, fontname="helv", color=(0.7, 0.35, 0.1))
    y += 18
    text2 = (
        "Excessive overall vibration exceeding 4.5 mm/s RMS (ISO 10816-3 Class II) indicates dynamic unbalance or shaft misalignment. "
        "Check 1X RPM spectral peak. If 2X RPM peak exceeds 50% of 1X, perform laser alignment of the flexible grid coupling. "
        "Tighten anchor bolts to 140 Nm torque using a calibrated clicker wrench."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text2, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Embedded Diagram
    y += 50
    diagram_bytes = create_diagram_image(
        "Preventive Maintenance 500-Hour Inspection Protocol",
        ["Check Alignment", "Grease Bearings", "Test Seal Flow", "Vibration FFT"],
        color=(180, 83, 9),
    )
    img_rect = fitz.Rect(35, y, 560, y + 150)
    page.insert_image(img_rect, stream=diagram_bytes)
    y += 155
    page.insert_text((45, y), "Figure 3: Centrifugal Pump Routine Preventative Maintenance Sequence.", fontsize=8, fontname="helv", color=(0.4, 0.45, 0.5))

    out_path = DATASET_DIR / "machinery_pump_manual.pdf"
    doc.save(str(out_path))
    doc.close()
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")


def generate_safety_pdf():
    """Generates workplace_safety_osha.pdf (Common to all roles)."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    # Title header
    page.draw_rect(fitz.Rect(30, 30, 565, 80), fill=(0.6, 0.15, 0.15))
    page.insert_text((45, 60), "GENERAL WORKPLACE SAFETY, PPE & EMERGENCY EVACUATION", fontsize=13, fontname="helv", color=(1, 1, 1))
    page.insert_text((45, 73), "Document ID: HSE-GEN-2026-ALL • Target Roles: All Personnel (Public / Common)", fontsize=8.5, fontname="helv", color=(0.98, 0.88, 0.88))

    y = 105
    page.insert_text((35, y), "1. Mandatory Personal Protective Equipment (PPE) Matrix", fontsize=11, fontname="helv", color=(0.6, 0.15, 0.15))
    y += 18
    text1 = (
        "All employees, contractors, and visitors must adhere to facility safety standards. Steel-toe boots conforming "
        "to ASTM F2413 and high-visibility reflective vests (ANSI Class 2) are mandatory across all operational zones. "
        "Failure to wear required PPE will result in immediate suspension of site access."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 40), text1, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Table 1: PPE Requirements
    y += 45
    page.insert_text((35, y), "Table 4.1: Zone-Specific PPE & Hazard Protection Requirements", fontsize=10, fontname="helv", color=(0.1, 0.2, 0.3))
    y += 10
    col_w = [110, 110, 105, 105, 100]
    table_rows = [
        ["Plantation Zone", "Head Protection", "Eye / Face", "Hearing Protection", "Footwear"],
        ["Agricultural Fields", "Wide-brim UV Hat", "UV400 Sunglasses", "Optional", "Steel-toe Rubber Boots"],
        ["Processing Mill", "Hard Hat (ANSI Z89.1)", "Safety Glasses Z87.1", "Ear Plugs (>28 NRR)", "Steel-toe Metatarsal"],
        ["Chemical Store", "Hard Hat + Face Shield", "Chemical Splash Goggles", "N/A", "Nitrile Rubber Boots"],
        ["Office & Finance", "Not Required", "Not Required", "Not Required", "Closed-toe Shoes"],
    ]
    y = draw_table(page, 35, y, col_w, table_rows, header_color=(0.6, 0.15, 0.15))

    # Section 2: Evacuation
    y += 5
    page.insert_text((35, y), "2. Emergency Evacuation & Chemical Spill Response", fontsize=11, fontname="helv", color=(0.6, 0.15, 0.15))
    y += 18
    text2 = (
        "Upon hearing the continuous three-tone emergency siren, all staff must immediately shut down rotating equipment, "
        "evacuate along designated green glow-in-the-dark pathways, and assemble at Assembly Point Alpha (North Soccer Ground). "
        "Do not use elevators. Department wardens must conduct roll-call within 4 minutes."
    )
    page.insert_textbox(fitz.Rect(35, y, 560, y + 45), text2, fontsize=9.5, fontname="helv", color=(0.15, 0.15, 0.2))

    # Embedded Diagram
    y += 50
    diagram_bytes = create_diagram_image(
        "Standard Emergency Evacuation Procedure",
        ["Sound Alarm", "Stop Equipment", "Evacuate Route", "Roll-Call Point A"],
        color=(185, 28, 28),
    )
    img_rect = fitz.Rect(35, y, 560, y + 150)
    page.insert_image(img_rect, stream=diagram_bytes)
    y += 155
    page.insert_text((45, y), "Figure 4: Facility Emergency Siren and Assembly Protocol.", fontsize=8, fontname="helv", color=(0.4, 0.45, 0.5))

    out_path = DATASET_DIR / "workplace_safety_osha.pdf"
    doc.save(str(out_path))
    doc.close()
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")


if __name__ == "__main__":
    generate_agronomy_pdf()
    generate_finance_pdf()
    generate_machinery_pdf()
    generate_safety_pdf()
    print("All 4 multi-domain English PDFs generated successfully.")
