from pydantic import BaseModel
from typing import Optional, Literal
from datetime import datetime

class Document(BaseModel):
    doc_id: str
    version: int = 1
    file_hash: str
    status: Literal["active", "superseded"] = "active"
    superseded_by: Optional[str] = None
    uploaded_at: datetime = datetime.utcnow()
    allowed_roles: list[str] = ["all"]

class Chunk(BaseModel):
    chunk_id: str
    doc_id: str
    allowed_roles: list[str] = ["all"]
    page: int = 1
    bbox: list[float] = []
    block_type: Literal["text", "table", "figure"] = "text"
    parent_section_id: Optional[str] = None
    domain_ids: Optional[list[str]] = None
    verification_status: Literal["pending", "unverified", "verified", "rejected", "staged"] = "pending"
    ocr_confidence: Optional[float] = None
    content: str
    image_path: Optional[str] = None
    embedding: Optional[list[float]] = None
    status: Literal["active", "superseded"] = "active"
    section_title: Optional[str] = None
    page_end: Optional[int] = None
    source_spans: list[dict] = []
    prev_chunk_id: Optional[str] = None
    next_chunk_id: Optional[str] = None
    embed_text: Optional[str] = None
    is_ai_generated: bool = False
    machinery: list[str] = []
    equipment_class: Optional[Literal["utility", "process_equipment", "process_step", "quality_system", "general"]] = None
    chunk_role: Optional[Literal[
        "principle", "construction", "operation", "applications", "maintenance",
        "safety", "quality", "testing", "requirements", "definitions", "scope",
        "applicability", "recommendations", "references", "effective_dates", "other"
    ]] = None
    topic_tags: list[str] = []
    ambiguity_group_id: Optional[str] = None
    meta_version: Optional[str] = "v1"

    # Optional fields for web ingestion & provenance
    source_type: Optional[Literal["pdf", "web", "web_pdf"]] = "pdf"
    source_id: Optional[str] = None
    source_url: Optional[str] = None
    canonical_url: Optional[str] = None
    page_title: Optional[str] = None
    section_path: Optional[str] = None
    heading_anchor: Optional[str] = None
    retrieved_at: Optional[datetime] = None
    content_hash: Optional[str] = None
    doc_status: Optional[Literal["current", "draft", "archived", "withdrawn", "superseded", "unknown"]] = None
    doc_class: Optional[Literal["guidance", "regulation", "faq", "news", "other"]] = None
    license_note: Optional[str] = None
    parent_page_url: Optional[str] = None
    injection_suspect: bool = False