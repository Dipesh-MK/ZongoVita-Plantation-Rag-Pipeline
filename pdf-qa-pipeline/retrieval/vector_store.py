"""Embedded Qdrant vector store (path=data/qdrant, cosine similarity).

Features:
- Local embedded mode (`path=data/qdrant`), shared client instance per path to prevent
  portalocker lock conflicts within the same process.
- Payload schema per chunk:
  chunk_id, doc_id, doc_title, section_title, page, page_end, block_type,
  is_ai_generated, verification_status, domain_ids (nullable), status (active|superseded),
  content, source_spans, prev_chunk_id, next_chunk_id.
- Payload indexes on doc_id, status, domain_ids, block_type.
- Idempotent upsert keyed by chunk_id.
- Superseded chunks are marked via payload update (`status="superseded"`), never deleted.
- Search ALWAYS enforces `status="active"` and `verification_status != "rejected"`.
"""

from __future__ import annotations

import atexit
import os
import uuid
import warnings
from pathlib import Path
from typing import Any, Optional, Sequence

from qdrant_client import QdrantClient, models

from observability.logger import log_data_change
from retrieval.embedder import EMBEDDING_DIM
from storage.models import Chunk

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QDRANT_PATH = PIPELINE_ROOT / "data" / "qdrant"
DEFAULT_COLLECTION = "pdf_chunks"

# Process-wide cache of QdrantClient instances per resolved directory path
_CLIENT_CACHE: dict[str, QdrantClient] = {}


def _close_cached_clients() -> None:
    for client in list(_CLIENT_CACHE.values()):
        try:
            client.close()
        except Exception:
            pass
    _CLIENT_CACHE.clear()


def close_qdrant_client(path: Optional[str | Path] = None) -> None:
    """Closes and removes a cached QdrantClient for a specific path (or all if path is None)."""
    if path is None:
        _close_cached_clients()
        return
    key = str(Path(path).resolve())
    client = _CLIENT_CACHE.pop(key, None)
    if client is not None:
        try:
            client.close()
        except Exception:
            pass


atexit.register(_close_cached_clients)


def _point_id_from_chunk_id(chunk_id: str) -> str:
    """Returns a deterministic UUID string for Qdrant point ID from chunk_id."""
    try:
        return str(uuid.UUID(str(chunk_id)))
    except Exception:
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, str(chunk_id)))


def _infer_doc_title(chunk: Chunk, explicit_doc_title: Optional[str] = None) -> Optional[str]:
    if explicit_doc_title:
        return explicit_doc_title
    if chunk.embed_text and "\n" in chunk.embed_text:
        header_line = chunk.embed_text.split("\n", 1)[0]
        if " | " in header_line:
            return header_line.split(" | ", 1)[0].strip() or None
    return None


def get_qdrant_client(path: Optional[str | Path] = None) -> QdrantClient:
    """Returns a shared local embedded QdrantClient for the given path."""
    target_path = Path(
        path or os.environ.get("QDRANT_PATH") or DEFAULT_QDRANT_PATH
    ).resolve()
    target_path.mkdir(parents=True, exist_ok=True)
    key = str(target_path)
    if key not in _CLIENT_CACHE:
        _CLIENT_CACHE[key] = QdrantClient(path=key)
    return _CLIENT_CACHE[key]


class VectorStore:
    """Local embedded Qdrant vector store for refined document chunks."""

    def __init__(
        self,
        path: Optional[str | Path] = None,
        collection_name: str = DEFAULT_COLLECTION,
        vector_size: int = EMBEDDING_DIM,
    ) -> None:
        self.path = Path(
            path or os.environ.get("QDRANT_PATH") or DEFAULT_QDRANT_PATH
        ).resolve()
        self.collection_name = collection_name
        self.vector_size = vector_size
        self.client = get_qdrant_client(self.path)
        self._ensure_collection()

    def _ensure_collection(self) -> None:
        """Creates collection with cosine distance and payload indexes if not present."""
        existing = [c.name for c in self.client.get_collections().collections]
        if self.collection_name not in existing:
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=models.VectorParams(
                    size=self.vector_size,
                    distance=models.Distance.COSINE,
                ),
            )

        # Create payload indexes on doc_id, status, domain_ids, machinery, chunk_role, block_type
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for field_name in (
                "doc_id",
                "status",
                "domain_ids",
                "machinery",
                "chunk_role",
                "block_type",
                "allowed_roles",
                "verification_status",
                "doc_status",
            ):
                try:
                    self.client.create_payload_index(
                        collection_name=self.collection_name,
                        field_name=field_name,
                        field_schema=models.PayloadSchemaType.KEYWORD,
                    )
                except Exception:
                    pass

    def mark_doc_superseded(
        self,
        doc_id: str,
        keep_chunk_ids: Optional[set[str]] = None,
        *,
        actor: str = "ingestion",
        reason: str = "supersede_doc",
    ) -> int:
        """Marks existing active chunks for doc_id as status='superseded' via payload update (never deleted)."""
        count_before = self.count_active_chunks()
        points, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="doc_id", match=models.MatchValue(value=doc_id)
                    ),
                    models.FieldCondition(
                        key="status", match=models.MatchValue(value="active")
                    ),
                ]
            ),
            limit=10000,
            with_payload=True,
            with_vectors=False,
        )
        point_ids_to_supersede = []
        superseded_chunk_ids = []
        for pt in points:
            cid = (pt.payload or {}).get("chunk_id")
            if keep_chunk_ids and cid in keep_chunk_ids:
                continue
            point_ids_to_supersede.append(pt.id)
            if cid:
                superseded_chunk_ids.append(str(cid))

        if point_ids_to_supersede:
            self.client.set_payload(
                collection_name=self.collection_name,
                payload={"status": "superseded"},
                points=point_ids_to_supersede,
            )
            count_after = self.count_active_chunks()
            log_data_change(
                store="vector_store",
                operation="supersede",
                count_before=count_before,
                count_after=count_after,
                affected_count=len(point_ids_to_supersede),
                affected_ids_sample=superseded_chunk_ids[:20],
                actor=actor,
                reason=reason,
                component="retrieval.vector_store",
            )
        return len(point_ids_to_supersede)

    def mark_canonical_url_superseded(
        self,
        canonical_url: str,
        keep_chunk_ids: Optional[set[str]] = None,
        *,
        actor: str = "review",
        reason: str = "supersede_canonical_url",
    ) -> int:
        """Marks existing active chunks for canonical_url as status='superseded' via payload update."""
        count_before = self.count_active_chunks()
        points, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="canonical_url", match=models.MatchValue(value=canonical_url)
                    ),
                    models.FieldCondition(
                        key="status", match=models.MatchValue(value="active")
                    ),
                ]
            ),
            limit=10000,
            with_payload=True,
            with_vectors=False,
        )
        point_ids_to_supersede = []
        superseded_chunk_ids = []
        for pt in points:
            cid = (pt.payload or {}).get("chunk_id")
            if keep_chunk_ids and cid in keep_chunk_ids:
                continue
            point_ids_to_supersede.append(pt.id)
            if cid:
                superseded_chunk_ids.append(str(cid))

        if point_ids_to_supersede:
            self.client.set_payload(
                collection_name=self.collection_name,
                payload={"status": "superseded"},
                points=point_ids_to_supersede,
            )
            count_after = self.count_active_chunks()
            log_data_change(
                store="vector_store",
                operation="supersede",
                count_before=count_before,
                count_after=count_after,
                affected_count=len(point_ids_to_supersede),
                affected_ids_sample=superseded_chunk_ids[:20],
                actor=actor,
                reason=reason,
                component="retrieval.vector_store",
            )
        return len(point_ids_to_supersede)

    def upsert_chunks(
        self,
        chunks: Sequence[Chunk],
        embeddings: Optional[Sequence[Sequence[float]]] = None,
        doc_title: Optional[str] = None,
        supersede_existing_for_doc: bool = True,
        *,
        explicit_doc_title: Optional[str] = None,
        actor: str = "ingestion",
        reason: str = "upsert_chunks",
        skip_logging: bool = False,
    ) -> int:
        """Idempotently upserts chunks by chunk_id into Qdrant.

        If supersede_existing_for_doc is True, any prior active chunks for the same
        doc_id not in this batch are marked status='superseded' via payload update.
        """
        if not chunks:
            return 0

        effective_title = doc_title or explicit_doc_title

        if supersede_existing_for_doc:
            by_doc: dict[str, set[str]] = {}
            for ch in chunks:
                by_doc.setdefault(ch.doc_id, set()).add(ch.chunk_id)
            for did, cids in by_doc.items():
                self.mark_doc_superseded(did, keep_chunk_ids=cids, actor=actor)

        count_before = self.count_active_chunks()

        eff_embeddings = list(embeddings) if embeddings is not None else [ch.embedding for ch in chunks]
        missing_indices = [i for i, v in enumerate(eff_embeddings) if v is None]
        if missing_indices:
            from retrieval.embedder import get_embedder
            emb = get_embedder()
            missing_texts = [chunks[i].embed_text or chunks[i].content for i in missing_indices]
            computed_vecs = emb.encode_documents(missing_texts)
            for m_idx, v in zip(missing_indices, computed_vecs):
                eff_embeddings[m_idx] = v

        points: list[models.PointStruct] = []
        for idx, ch in enumerate(chunks):
            vec = list(eff_embeddings[idx]) if eff_embeddings[idx] is not None else None
            if vec is None:
                raise ValueError(f"Chunk {ch.chunk_id} is missing an embedding vector.")

            resolved_doc_title = _infer_doc_title(ch, explicit_doc_title=effective_title)
            domain_val = list(ch.domain_ids) if ch.domain_ids else None
            mach_val = list(ch.machinery) if ch.machinery else []
            tags_val = list(ch.topic_tags) if ch.topic_tags else []

            payload: dict[str, Any] = {
                "chunk_id": ch.chunk_id,
                "doc_id": ch.doc_id,
                "doc_title": resolved_doc_title,
                "section_title": ch.section_title,
                "page": ch.page,
                "page_end": ch.page_end if ch.page_end is not None else ch.page,
                "block_type": ch.block_type,
                "is_ai_generated": bool(
                    ch.is_ai_generated or ch.block_type == "figure"
                ),
                "verification_status": ch.verification_status,
                "domain_ids": domain_val,
                "machinery": mach_val,
                "equipment_class": ch.equipment_class,
                "chunk_role": ch.chunk_role,
                "topic_tags": tags_val,
                "ambiguity_group_id": ch.ambiguity_group_id,
                "meta_version": ch.meta_version or "v1",
                "embed_text": ch.embed_text,
                "status": ch.status,
                "content": ch.content,
                "source_spans": ch.source_spans
                if ch.source_spans
                else [{"page": ch.page, "bbox": list(ch.bbox)}],
                "prev_chunk_id": ch.prev_chunk_id,
                "next_chunk_id": ch.next_chunk_id,
                "image_path": ch.image_path,
                "allowed_roles": list(getattr(ch, "allowed_roles", None) or ["all"]),
                "source_type": getattr(ch, "source_type", None) or "pdf",
                "source_url": getattr(ch, "source_url", None),
                "canonical_url": getattr(ch, "canonical_url", None),
                "page_title": getattr(ch, "page_title", None),
                "section_path": getattr(ch, "section_path", None),
                "heading_anchor": getattr(ch, "heading_anchor", None),
                "retrieved_at": ch.retrieved_at.isoformat() if getattr(ch, "retrieved_at", None) else None,
                "content_hash": getattr(ch, "content_hash", None),
                "doc_status": getattr(ch, "doc_status", None),
                "doc_class": getattr(ch, "doc_class", None),
            }

            points.append(
                models.PointStruct(
                    id=_point_id_from_chunk_id(ch.chunk_id),
                    vector=vec,
                    payload=payload,
                )
            )

        self.client.upsert(
            collection_name=self.collection_name,
            points=points,
        )
        count_after = self.count_active_chunks()
        log_data_change(
            store="vector_store",
            operation="insert",
            count_before=count_before,
            count_after=count_after,
            affected_count=len(points),
            affected_ids_sample=[ch.chunk_id for ch in chunks[:20]],
            actor=actor,
            reason=reason,
            component="retrieval.vector_store",
        )
        return len(points)

    def search(
        self,
        query_vector: Optional[Sequence[float]] = None,
        k: int = 8,
        domain_ids: Optional[Sequence[str]] = None,
        doc_ids: Optional[Sequence[str]] = None,
        block_types: Optional[Sequence[str]] = None,
        user_roles: Optional[Sequence[str]] = None,
        query_text: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Queries Qdrant with cosine similarity.

        ALWAYS filters:
          - status == "active"
          - verification_status != "rejected"
        """
        if query_vector is None:
            if query_text:
                from retrieval.embedder import get_embedder
                embedder = get_embedder()
                query_vector = embedder.embed_query(query_text)
            else:
                raise ValueError("Must provide either query_vector or query_text to search()")

        must_conditions: list[Any] = [
            models.FieldCondition(
                key="status",
                match=models.MatchValue(value="active"),
            )
        ]

        include_legacy_pending = os.environ.get("RETRIEVAL_INCLUDE_LEGACY_PENDING", "true").lower() in ("true", "1", "yes")
        must_not_conditions: list[Any] = [
            models.FieldCondition(
                key="verification_status",
                match=models.MatchValue(value="rejected"),
            ),
            models.FieldCondition(
                key="verification_status",
                match=models.MatchValue(value="staged"),
            ),
            models.FieldCondition(
                key="verification_status",
                match=models.MatchValue(value="unverified"),
            ),
        ]
        if not include_legacy_pending:
            must_not_conditions.append(
                models.FieldCondition(
                    key="verification_status",
                    match=models.MatchValue(value="pending"),
                )
            )

        include_statuses_raw = os.environ.get("RETRIEVAL_INCLUDE_STATUSES", "current,draft,unknown")
        include_statuses = {s.strip().lower() for s in include_statuses_raw.split(",") if s.strip()}
        for st in ("archived", "withdrawn", "superseded"):
            if st not in include_statuses:
                must_not_conditions.append(
                    models.FieldCondition(
                        key="doc_status",
                        match=models.MatchValue(value=st),
                    )
                )

        if doc_ids:
            must_conditions.append(
                models.FieldCondition(
                    key="doc_id",
                    match=models.MatchAny(any=list(doc_ids)),
                )
            )

        if domain_ids:
            must_conditions.append(
                models.FieldCondition(
                    key="domain_ids",
                    match=models.MatchAny(any=list(domain_ids)),
                )
            )

        if block_types:
            must_conditions.append(
                models.FieldCondition(
                    key="block_type",
                    match=models.MatchAny(any=list(block_types)),
                )
            )

        if user_roles is not None:
            roles_lower = [str(r).strip().lower() for r in user_roles if str(r).strip()]
            if "admin" not in roles_lower:
                valid_roles = set(user_roles) | {"all", "All", "ALL"}
                for r in user_roles:
                    r_str = str(r).strip()
                    valid_roles.add(r_str)
                    valid_roles.add(r_str.lower())
                    valid_roles.add(r_str.capitalize())
                    valid_roles.add(r_str.title())
                    valid_roles.add(r_str.upper())
                must_conditions.append(
                    models.FieldCondition(
                        key="allowed_roles",
                        match=models.MatchAny(any=list(valid_roles)),
                    )
                )

        q_filter = models.Filter(
            must=must_conditions,
            must_not=must_not_conditions,
        )

        res = self.client.query_points(
            collection_name=self.collection_name,
            query=list(query_vector),
            query_filter=q_filter,
            limit=k,
            with_payload=True,
            with_vectors=False,
        )

        hits: list[dict[str, Any]] = []
        for pt in res.points:
            payload = dict(pt.payload or {})
            payload["score"] = float(pt.score)
            hits.append(payload)
        return hits

    def get_chunk_by_id(self, chunk_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single chunk payload by chunk_id."""
        pid = _point_id_from_chunk_id(chunk_id)
        try:
            pts = self.client.retrieve(
                collection_name=self.collection_name,
                ids=[pid],
                with_payload=True,
                with_vectors=False,
            )
            if pts:
                return dict(pts[0].payload or {})
        except Exception:
            pass
        return None

    def update_chunk_payload(
        self,
        chunk_id: str,
        updates: dict[str, Any],
        *,
        actor: str = "ui",
        reason: str = "update_chunk_payload",
    ) -> bool:
        """Updates payload fields (e.g. verification_status, content, status) for a chunk."""
        pid = _point_id_from_chunk_id(chunk_id)
        try:
            count_before = self.count_active_chunks()
            pts = self.client.retrieve(
                collection_name=self.collection_name,
                ids=[pid],
                with_payload=True,
                with_vectors=False,
            )
            if not pts:
                return False
            self.client.set_payload(
                collection_name=self.collection_name,
                payload=updates,
                points=[pid],
            )
            count_after = self.count_active_chunks()
            op = "supersede" if updates.get("status") == "superseded" else "update"
            log_data_change(
                store="vector_store",
                operation=op,
                count_before=count_before,
                count_after=count_after,
                affected_count=1,
                affected_ids_sample=[chunk_id],
                actor=actor,
                reason=reason,
                component="retrieval.vector_store",
            )
            return True
        except Exception:
            return False

    def bulk_verify_doc_chunks(
        self,
        doc_id: str,
        *,
        actor: str = "ui",
        reason: str = "bulk_verify_doc_chunks",
    ) -> int:
        """Sets verification_status='verified' on all active pending/unverified chunks for doc_id."""
        count_before = self.count_active_chunks()
        points, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="doc_id", match=models.MatchValue(value=doc_id)
                    ),
                    models.FieldCondition(
                        key="status", match=models.MatchValue(value="active")
                    ),
                ]
            ),
            limit=10000,
            with_payload=True,
            with_vectors=False,
        )
        target_ids = []
        target_chunk_ids = []
        for pt in points:
            if (pt.payload or {}).get("verification_status") in ("pending", "unverified"):
                target_ids.append(pt.id)
                cid = (pt.payload or {}).get("chunk_id")
                if cid:
                    target_chunk_ids.append(str(cid))
        if target_ids:
            self.client.set_payload(
                collection_name=self.collection_name,
                payload={"verification_status": "verified"},
                points=target_ids,
            )
            count_after = self.count_active_chunks()
            log_data_change(
                store="vector_store",
                operation="update",
                count_before=count_before,
                count_after=count_after,
                affected_count=len(target_ids),
                affected_ids_sample=target_chunk_ids[:20],
                actor=actor,
                reason=reason,
                component="retrieval.vector_store",
            )
        return len(target_ids)

    def count_active_chunks(self, doc_ids: Optional[Sequence[str]] = None) -> int:
        """Returns the count of active, non-rejected chunks in the vector store."""
        must_conds: list[Any] = [
            models.FieldCondition(
                key="status", match=models.MatchValue(value="active")
            )
        ]
        if doc_ids:
            must_conds.append(
                models.FieldCondition(
                    key="doc_id", match=models.MatchAny(any=list(doc_ids))
                )
            )
        res = self.client.count(
            collection_name=self.collection_name,
            count_filter=models.Filter(
                must=must_conds,
                must_not=[
                    models.FieldCondition(
                        key="verification_status",
                        match=models.MatchValue(value="rejected"),
                    )
                ],
            ),
            exact=True,
        )
        return int(res.count)

    def list_active_chunk_ids(self, limit: int = 10000) -> list[str]:
        """Returns all active chunk_ids in the vector store."""
        try:
            points, _ = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="status", match=models.MatchValue(value="active")
                        )
                    ]
                ),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
            return [
                str((pt.payload or {}).get("chunk_id"))
                for pt in points
                if (pt.payload or {}).get("chunk_id")
            ]
        except Exception:
            return []

    def scroll_all_active_chunks(
        self,
        with_vectors: bool = False,
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        """Scrolls all active chunks in the vector store with their payload (and optionally vector)."""
        try:
            points, _ = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="status", match=models.MatchValue(value="active")
                        )
                    ]
                ),
                limit=limit,
                with_payload=True,
                with_vectors=with_vectors,
            )
            res: list[dict[str, Any]] = []
            for pt in points:
                d = dict(pt.payload or {})
                if with_vectors and pt.vector is not None:
                    d["vector"] = list(pt.vector)
                res.append(d)
            return res
        except Exception:
            return []

    def clear_all(
        self,
        *,
        actor: str = "ui",
        reason: str = "clear_vector_store",
        backup_path: Optional[str] = None,
        log_event: bool = True,
    ) -> int:
        """Recreates the collection (used when clearing all documents/chunks)."""
        try:
            sample_ids = self.list_active_chunk_ids(limit=20)
            total = self.count_active_chunks()
        except Exception:
            sample_ids = []
            total = 0
        try:
            self.client.delete_collection(collection_name=self.collection_name)
        except Exception:
            pass
        self._ensure_collection()
        if log_event:
            log_data_change(
                store="vector_store",
                operation="clear",
                count_before=total,
                count_after=0,
                affected_count=total,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="retrieval.vector_store",
            )
        return total
