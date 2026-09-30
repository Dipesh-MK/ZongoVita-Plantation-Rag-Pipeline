import hashlib

class HashStore:
    """In-memory for testing — swap for a DB table (doc_id, file_hash) in production."""
    def __init__(self):
        self._hashes: dict[str, str] = {}  # file_hash -> doc_id

    def compute(self, file_bytes: bytes) -> str:
        return hashlib.sha256(file_bytes).hexdigest()

    def exact_match(self, file_bytes: bytes) -> str | None:
        h = self.compute(file_bytes)
        return self._hashes.get(h)

    def register(self, file_hash: str, doc_id: str):
        self._hashes[file_hash] = doc_id