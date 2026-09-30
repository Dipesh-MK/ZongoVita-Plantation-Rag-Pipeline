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

class Chunk(BaseModel):
    chunk_id: str
    doc_id: str
    page: int
    bbox: list[float]
    block_type: Literal["text", "table", "figure"]
    parent_section_id: Optional[str] = None
    domain_ids: list[str] = []
    verification_status: Literal["pending", "unverified", "verified", "rejected"] = "pending"
    ocr_confidence: Optional[float] = None
    content: str
    image_path: Optional[str] = None
    embedding: Optional[list[float]] = None
    status: Literal["active", "superseded"] = "active"