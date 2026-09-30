# PDF QA Pipeline — Public Datasets, Feature Testing & Project Structure

I'm working on a PDF QA / document ingestion pipeline for technical documents such as manuals, SOPs, equipment documentation, tables, diagrams, etc.

The pipeline is broken down into independent components so that each part can be developed and evaluated separately before connecting everything into an end-to-end system.

---

## Public Test Datasets

### 1. DocLayNet

**DocLayNet — IBM Research**

https://huggingface.co/datasets/docling-project/DocLayNet

* 80,863 pages
* 6 document categories
* Includes a **"Manuals"** category, which is particularly relevant for technical documentation
* Contains ground-truth bounding boxes for 11 layout classes, including:

  * Text
  * Table
  * Picture
  * Caption
  * Section Header
  * etc.
* License: CDLA-Permissive-1.0

This can be used to evaluate the **layout detection** stage quantitatively instead of manually checking the results.

### 2. PubTables-1M

**Microsoft PubTables-1M**

https://huggingface.co/datasets/bsmock/pubtables-1m

This dataset is specifically focused on tables and can be used to evaluate the table extraction component.

Useful for testing:

* Table detection
* Row/column extraction
* Cell structure
* Structured table output

This complements DocLayNet because DocLayNet has fewer table-focused samples.

### 3. RVL-CDIP

**RVL-CDIP**

https://huggingface.co/datasets/aharley/rvl_cdip

This contains lower-quality scanned documents and is useful for testing OCR under difficult conditions.

It can be used to evaluate:

* OCR quality
* OCR confidence thresholds
* Handling poor scans
* Human-in-the-loop review

---

# Feature-Level Testing

## 1. Deduplication

### Purpose

Detect both exact duplicate files and near-duplicates such as rescanned versions of the same document.

### Implementation

**Exact duplicates**

Use SHA-256 on the raw PDF bytes:

```python
hashlib.sha256(file_bytes).hexdigest()
```

**Near-duplicates**

Possible approaches:

* Text embeddings + cosine similarity
* MinHash
* SimHash

### Testing

Test with:

1. The same PDF uploaded twice
2. A re-scanned version of the same document
3. A slightly modified version
4. A completely different document

Expected output should distinguish between exact duplicates, near-duplicates, and unique documents.

---

## 2. Layout Detection

### Purpose

Identify different regions on each page before extraction.

Example regions:

* Text
* Tables
* Figures
* Captions
* Section headers

### Possible implementation

* `unstructured`
* PyMuPDF
* LayoutParser
* PubLayNet/DocLayNet-trained layout models

For example:

```python
partition_pdf(
    filename="document.pdf",
    strategy="hi_res"
)
```

### Testing

Run the detector against the **DocLayNet Manuals** split and compare predicted bounding boxes against the ground-truth annotations.

Metrics can include:

* Precision
* Recall
* IoU
* F1 score

---

## 3. OCR Extraction

### Purpose

Convert text regions into machine-readable text while retaining confidence information.

### Possible implementation

* Tesseract
* `pytesseract`
* Cloud OCR APIs, if allowed by the deployment environment

Tesseract provides word-level confidence scores.

### Testing

Use RVL-CDIP to evaluate OCR performance on degraded scans.

Track:

* OCR confidence distribution
* Character/word accuracy
* Low-confidence regions
* Pages requiring human review

The confidence threshold for human review can then be determined empirically.

---

## 4. Table Extraction

### Purpose

Convert tables into structured data rather than flattening them into plain text.

Example output:

```json
{
  "headers": ["Parameter", "Value", "Unit"],
  "rows": [
    ["Pressure", "10", "bar"],
    ["Temperature", "80", "°C"]
  ]
}
```

### Possible implementation

For digital PDFs:

* Camelot

For scanned or complex tables:

* Microsoft Table Transformer
* AWS Textract
* Other table extraction models

### Testing

Use **PubTables-1M** and compare extracted table structures against the ground truth.

---

## 5. Figure / Image Extraction + Captioning

### Purpose

Extract figures and diagrams and generate searchable descriptions.

### Possible implementation

Use PyMuPDF for image extraction:

```python
page.get_images()
```

Then pass the extracted figure to a VLM for captioning.

The caption should capture useful technical information such as:

* Components
* Labels
* Arrows
* Connections
* Equipment names
* Diagram type
* Important annotations

For example, instead of:

> "A diagram of a machine."

A useful caption would describe the actual components and their relationships.

### Testing

Use the **Picture** regions from DocLayNet.

Manually inspect a sample of around 20–30 generated captions and evaluate whether they contain useful information for search and retrieval.

---

## 6. Chunk Hierarchy Assembly

### Purpose

Maintain the relationship between extracted content and its original location.

Every chunk should retain information such as:

```text
Document
 └── Section
      └── Page
           └── Region
                └── Chunk
```

Each chunk could contain:

```json
{
  "doc_id": "...",
  "page": 12,
  "bbox": [x1, y1, x2, y2],
  "parent_section_id": "...",
  "content": "..."
}
```

### Testing

Every generated chunk should have a valid path back to:

* The original document
* A valid page
* A valid bounding box
* Its parent section

This is primarily a data-integrity test rather than an ML evaluation.

---

## 7. Domain / Taxonomy Classification

### Purpose

Classify section headers into a domain taxonomy.

For example:

```text
Equipment
├── Chiller
├── Pump
├── Motor
├── Transformer
├── Boiler
├── AHU
└── Compressor
```

The taxonomy should support:

* Existing category matching
* Aliases
* New category creation

### Possible implementation

Use an LLM to classify each section header against the existing taxonomy.

Store the taxonomy in something simple such as PostgreSQL:

```text
domain_id
label
aliases
```

### Testing

Use domain-specific headers such as:

* Chiller
* Pump
* Motor
* Transformer
* OSD Machines
* Boiler
* AHU
* Compressor

Check that related headers are grouped appropriately without unnecessary duplication.

---

## 8. Human-in-the-Loop Review Queue

### Purpose

Send low-confidence extraction results to a human reviewer before they become searchable.

A simple chunk status system could be:

```text
unverified
verified
rejected
```

Only `verified` content should be included in normal retrieval.

### Possible implementation

A minimal Streamlit interface could display:

```text
┌─────────────────────┬──────────────────────────┐
│ PDF Crop            │ Extracted OCR            │
│                     │                          │
│   [image]           │ [editable text]          │
│                     │                          │
└─────────────────────┴──────────────────────────┘

[ Verify ]  [ Reject ]
```

### Testing

Artificially inject low-confidence chunks and verify that:

1. They enter the review queue
2. They are not returned during retrieval
3. They become retrievable after being marked `verified`

---

## 9. Embedding + Vector Store

### Purpose

Embed verified chunks and store them with their metadata.

Content types can include:

* Text
* Table data converted to searchable text
* Image captions

### Possible implementation

Embedding model:

* Multilingual E5

Vector databases:

* PostgreSQL + pgvector
* Qdrant

Example metadata:

```json
{
  "doc_id": "...",
  "page": 15,
  "section": "Pump Maintenance",
  "content_type": "text",
  "bbox": [100, 200, 500, 400],
  "verification_status": "verified"
}
```

### Testing

Take a known chunk, create a paraphrased query from it, and verify that the original chunk appears among the top retrieval results.

---

## 10. Entity / Relation Extraction → Knowledge Graph

### Purpose

Extract important entities and relationships from verified document content.

Example:

```text
Centrifugal Pump
        │
        ├── can experience → Cavitation
        │
        └── contains → Impeller

Cavitation
        │
        └── damages → Impeller
```

### Possible implementation

Use an LLM to extract triples:

```text
(entity, relation, entity)
```

Example:

```text
("cavitation", "damages", "impeller")
```

Store the resulting graph in:

* Neo4j
* Another graph database

### Testing

Use a Pump-related section and verify that expected entities and sensible relationships are extracted.

For example:

```text
Entities:
- centrifugal pump
- cavitation
- impeller

Relations:
- cavitation → damages → impeller
```

---

# Suggested Development Order

The components can be developed independently and then connected progressively.

```text
1. Deduplication
        ↓
2. Layout Detection
        ↓
3. OCR / Table / Figure Extraction
        ↓
4. Chunk Hierarchy
        ↓
5. Human Review
        ↓
6. Domain Classification
        ↓
7. Embedding + Vector Store
        ↓
8. Knowledge Graph
        ↓
9. Query / Retrieval Pipeline
```

The first stages mainly deal with document ingestion and data quality, while the later stages depend on the outputs produced by the earlier stages.

---

# Project Structure

```text
pdf-qa-pipeline/
│
├── config/
│   └── settings.py
│       # Thresholds, model names, DB configuration
│
├── storage/
│   ├── models.py
│   │   # Pydantic schemas for documents and chunks
│   │
│   ├── vector_store.py
│   │   # pgvector / Qdrant wrapper
│   │
│   └── graph_store.py
│       # Neo4j wrapper
│
├── ingestion/
│   │
│   ├── dedup/
│   │   ├── hasher.py
│   │   │   # SHA-256 exact duplicate detection
│   │   ├── near_dup.py
│   │   │   # Near-duplicate detection
│   │   ├── versioning.py
│   │   │   # Document revision handling
│   │   └── service.py
│   │       # Deduplication orchestration
│   │
│   ├── layout/
│   │   └── detector.py
│   │       # Page layout detection
│   │
│   ├── extractors/
│   │   ├── ocr_extractor.py
│   │   │   # OCR extraction
│   │   ├── table_extractor.py
│   │   │   # Table extraction
│   │   └── figure_extractor.py
│   │       # Figure/image extraction
│   │
│   ├── hierarchy/
│   │   └── assembler.py
│   │       # Section → page → region → chunk hierarchy
│   │
│   ├── hitl/
│   │   ├── queue.py
│   │   │   # Review queue
│   │   └── review_api.py
│   │       # Review endpoints
│   │
│   ├── domain/
│   │   ├── taxonomy_store.py
│   │   │   # Domain taxonomy storage
│   │   └── classifier.py
│   │       # Section/domain classification
│   │
│   ├── embedding/
│   │   └── embedder.py
│   │       # Embedding generation
│   │
│   ├── graph/
│   │   └── entity_extractor.py
│   │       # Entity and relation extraction
│   │
│   └── pipeline.py
│       # Ingestion pipeline orchestrator
│
├── query/
│   ├── router.py
│   │   # Query routing
│   ├── retriever.py
│   │   # Vector retrieval
│   ├── graph_traversal.py
│   │   # Knowledge graph retrieval
│   ├── synthesis.py
│   │   # Answer generation
│   └── session_state.py
│       # Session-level state / pending subqueries
│
├── api/
│   └── main.py
│       # FastAPI entrypoint
│
├── tests/
│   ├── test_dedup.py
│   ├── test_layout.py
│   ├── test_ocr.py
│   ├── test_tables.py
│   ├── test_figures.py
│   ├── test_hierarchy.py
│   ├── test_hitl.py
│   ├── test_domain.py
│   ├── test_embeddings.py
│   └── test_graph.py
│
├── data/
│   ├── uploads/
│   └── review_queue/
│
├── requirements.txt
│
└── README.md
```

## Overall Architecture

The overall idea is to treat the system as two major layers:

### Document Ingestion

```text
PDF
 │
 ▼
Deduplication
 │
 ▼
Layout Detection
 │
 ├── Text ──────► OCR / Text Extraction
 ├── Tables ────► Table Extraction
 └── Figures ───► Image Extraction + Captioning
 │
 ▼
Hierarchy Assembly
 │
 ▼
Human Review
 │
 ▼
Domain Classification
 │
 ├──────────────► Vector Database
 │
 └──────────────► Knowledge Graph
```

### Query Pipeline

```text
User Query
     │
     ▼
Query Router
     │
     ├──────────────► Vector Retrieval
     │
     └──────────────► Graph Traversal
              │
              ▼
         Context Assembly
              │
              ▼
           Synthesis
              │
              ▼
       Answer + Citations
```

The main goal is to keep each ingestion component independently testable, with public datasets providing ground truth wherever possible, before integrating everything into the final PDF QA system.

