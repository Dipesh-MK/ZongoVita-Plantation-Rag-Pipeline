import uuid
from storage.models import Document
from .hasher import HashStore
from .near_dup import NearDupDetector
from .versioning import VersioningService

class DedupResult:
    def __init__(self, action: str, doc_id: str, version: int = 1, matched_doc_id: str | None = None):
        self.action = action              # "reject_exact" | "revision_candidate" | "new"
        self.doc_id = doc_id
        self.version = version
        self.matched_doc_id = matched_doc_id

class DedupService:
    def __init__(self):
        self.hasher = HashStore()
        self.near_dup = NearDupDetector()
        self.versioning = VersioningService()
        self._docs: dict[str, Document] = {}

    def check(self, file_bytes: bytes, extracted_text: str) -> DedupResult:
        # Tier 1: exact match
        existing_doc_id = self.hasher.exact_match(file_bytes)
        if existing_doc_id:
            return DedupResult(action="reject_exact", doc_id=existing_doc_id)

        # Tier 2: fuzzy match — flag, don't auto-decide
        near = self.near_dup.find_near_duplicate(extracted_text)
        if near:
            matched_doc_id, score = near
            return DedupResult(
                action="revision_candidate",
                doc_id=matched_doc_id,
                version=self._docs[matched_doc_id].version + 1,
                matched_doc_id=matched_doc_id,
            )

        # Tier 3: genuinely new
        new_id = str(uuid.uuid4())
        file_hash = self.hasher.compute(file_bytes)
        self.hasher.register(file_hash, new_id)
        self.near_dup.register(new_id, extracted_text)
        self._docs[new_id] = Document(doc_id=new_id, file_hash=file_hash)
        return DedupResult(action="new", doc_id=new_id)