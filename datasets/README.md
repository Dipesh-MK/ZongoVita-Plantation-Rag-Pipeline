# Multi-Domain English PDF Datasets for RBAC Testing

This repository contains authentic, 100% English multi-domain PDF documents featuring dense text, complex multi-column tables, diagrams, and figures. It is designed to benchmark the document ingestion pipeline and verify Role-Based Access Control (RBAC) boundaries across distinct enterprise functions.

---

## Directory & Domain Structure

```
datasets/
├── agronomy/
│   ├── fao_fertilizer_guidelines.pdf
│   └── fao_plant_nutrition_guide.pdf
├── finance_and_accounting/
│   ├── federal_reserve_financial_stability_report.pdf
│   └── sec_form_10k_reporting_framework.pdf
├── heavy_machinery_and_engineering/
│   ├── doe_compressed_air_systems_manual.pdf
│   └── doe_industrial_pump_systems.pdf
├── hr_and_labor_policy/
│   └── valve_handbook_for_new_employees.pdf
├── process_manufacturing/
│   ├── osd_manufacturing_process_123.pdf
│   └── osd_manufacturing_supporting_equipments.pdf
└── workplace_safety/
    ├── osha_3088_general_industry_safety_digest.pdf
    └── osha_3514_hazard_communication_standard.pdf
```

---

## Domain Overview & Target Role Assignments

| Domain Subfolder | Documents | Primary Content | Suggested Target Roles |
| :--- | :--- | :--- | :--- |
| **`agronomy/`** | 2 PDFs (554 pages) | Fertilizer dosage tables, soil nutrient management, plant pathology photos, crop yield metrics | `["Plantation Worker", "Field Agronomist"]` |
| **`finance_and_accounting/`** | 2 PDFs (89 pages) | SEC Form 10-K filing frameworks, balance sheets, capital requirements, financial stability metrics | `["Accountant", "Finance Manager", "Admin"]` |
| **`heavy_machinery_and_engineering/`** | 2 PDFs (124 pages) | Industrial centrifugal pumps, fluid dynamics, compressed air specifications, torque standards | `["Maintenance Engineer", "Field Mechanic"]` |
| **`hr_and_labor_policy/`** | 1 PDF (37 pages) | Compensation structure, peer review workflows, role definitions, onboarding and leave policies | `["HR Officer", "Admin"]` |
| **`process_manufacturing/`** | 2 PDFs (54 pages) | Granulation, tablet compression, coating, HVAC, cleanroom AHU, boiler steam and chiller systems | `["Process Engineer", "Quality Auditor"]` |
| **`workplace_safety/`** | 2 PDFs (37 pages) | OSHA general industry regulations, permissible chemical exposure limits, hazard pictograms, PPE | `["all"]` *(Common to all roles)* |

---

## Inventory Details

* **Total Domains:** 6
* **Total Documents:** 11 PDFs
* **Total Pages:** 895 pages
* **Total Storage:** ~68 MB
* **Language:** 100% English
* **Visual Content:** 340+ embedded images, schematics, and multi-column tables

---

## Ingestion & RBAC Verification Workflow

1. **Access the Admin Portal:** Navigate to `http://localhost:8000/admin`.
2. **Define Custom Roles:** Under the **Role Manager**, create required roles (e.g. `Plantation Worker`, `Accountant`, `Maintenance Engineer`).
3. **Upload & Tag:** Drag and drop PDFs from any domain folder into the Ingestion zone, selecting the respective role tags (or select "Common to All Roles" for safety manuals).
4. **Verify Access Isolation in Chat:**
   * Log in or select `Plantation Worker` in the Chat UI (`http://localhost:8000/`).
   * Query crop nutrition $\to$ **Grounded answer with citations**.
   * Query OSHA hazard protocol $\to$ **Grounded answer with citations** (accessible via common policy).
   * Query balance sheets or executive compensation $\to$ **Strict out-of-scope rejection** with zero context leakage.
