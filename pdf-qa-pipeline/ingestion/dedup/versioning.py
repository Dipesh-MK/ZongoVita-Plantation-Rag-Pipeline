from storage.models import Document, Chunk

class VersioningService:
    """
    Handles the revision case: near-dup detected, human/rule confirms it's a
    correction of an existing document rather than a new one.
    """

    def create_new_version(self, old_doc: Document, new_file_hash: str) -> Document:
        return Document(
            doc_id=old_doc.doc_id,          # same identity
            version=old_doc.version + 1,
            file_hash=new_file_hash,
            status="active",
        )

    def diff_chunks(self, old_chunks: list[Chunk], new_chunks: list[Chunk],
                     near_dup: "NearDupDetector") -> tuple[list[Chunk], list[Chunk]]:
        """
        Returns (unchanged_new_chunks_to_relink, changed_new_chunks_to_reprocess).
        Unchanged chunks skip re-OCR/re-embedding entirely.
        """
        unchanged, changed = [], []
        for new_chunk in new_chunks:
            match = None
            for old_chunk in old_chunks:
                if old_chunk.page == new_chunk.page and old_chunk.block_type == new_chunk.block_type:
                    sim = float(
                        near_dup.embed(new_chunk.content) @ near_dup.embed(old_chunk.content)
                    )
                    if sim >= near_dup.threshold:
                        match = old_chunk
                        break
            if match:
                unchanged.append(new_chunk)
            else:
                changed.append(new_chunk)
        return unchanged, changed

    def supersede(self, old_chunks: list[Chunk]) -> list[Chunk]:
        for c in old_chunks:
            c.status = "superseded"
        return old_chunks