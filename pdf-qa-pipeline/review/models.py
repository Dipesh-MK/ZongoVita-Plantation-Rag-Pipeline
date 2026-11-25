"""Pydantic data models for the review queue."""

from __future__ import annotations

from datetime import datetime
from typing import Any, List, Literal, Optional
from pydantic import BaseModel, Field


class ReviewItem(BaseModel):
    item_id: str
    kind: Literal["web", "web_page", "web_pdf_page", "ocr_region", "pdf", "contradiction_conflict"]
    source_id: str
    url_or_page: str
    version: int = 1
    status: Literal["pending", "approved", "rejected", "changes_requested"] = "pending"
    flags: List[str] = Field(default_factory=list)
    reviewer: Optional[str] = None
    note: Optional[str] = None
    created_at: datetime
    decided_at: Optional[datetime] = None
    page_title: Optional[str] = None
    doc_status: Optional[str] = "current"
    doc_class: Optional[str] = "other"
    raw_content_preview: Optional[str] = None
    cleaned_markdown: Optional[str] = None
    content_hash: Optional[str] = None
    diff_summary: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class ChunkEdit(BaseModel):
    edit_id: Optional[int] = None
    chunk_id: str
    original: str
    edited: str
    reviewer: str = "local"
    ts: datetime

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
