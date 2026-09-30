import json
import re
import uuid
import tiktoken
from ingestion.layout.detector import Region
from ingestion.hierarchy.section_detector import SectionHeader
from storage.models import Chunk

encoder = tiktoken.get_encoding("cl100k_base")

def count_tokens(text: str) -> int:
    return len(encoder.encode(text))

def split_sentences(text: str) -> list[str]:
    # simple, dependency-free sentence splitter — good enough for technical prose
    return [s.strip() for s in re.split(r'(?<=[.!?])\s+', text) if s.strip()]

def _find_section(page: int, bbox: list[float], headers: list[SectionHeader]) -> str | None:
    """Assigns the nearest preceding header (by page, then y-position) as this content's section."""
    best = None
    for h in headers:
        if h.page > page:
            continue
        if h.page == page and h.bbox[1] > bbox[1]:  # header appears below this content on same page
            continue
        if best is None or (h.page, h.bbox[1]) > (best.page, best.bbox[1]):
            best = h
    return best.section_id if best else None

def chunk_text(content: str, doc_id: str, page: int, bbox: list[float],
                section_id: str | None, target_tokens: int = 400,
                overlap_tokens: int = 60) -> list[Chunk]:
    """
    Dynamic: merges short paragraphs up to target_tokens, splits long
    paragraphs by sentence, and only falls back to a hard character cut
    if a single sentence is still too long (rare, but must not crash).
    """
    sentences = split_sentences(content)
    chunks = []
    buffer, buffer_tokens = [], 0

    def flush():
        nonlocal buffer, buffer_tokens
        if not buffer:
            return
        text = " ".join(buffer)
        chunks.append(Chunk(
            chunk_id=str(uuid.uuid4()), doc_id=doc_id, page=page, bbox=bbox,
            block_type="text", parent_section_id=section_id, content=text,
        ))
        buffer, buffer_tokens = [], 0

    for sentence in sentences:
        sent_tokens = count_tokens(sentence)

        if sent_tokens > target_tokens:
            # a single sentence is unusually long — hard-split as last resort
            flush()
            words = sentence.split()
            step = max(1, int(len(words) * target_tokens / sent_tokens))
            for i in range(0, len(words), step):
                chunks.append(Chunk(
                    chunk_id=str(uuid.uuid4()), doc_id=doc_id, page=page, bbox=bbox,
                    block_type="text", parent_section_id=section_id,
                    content=" ".join(words[i:i+step]),
                ))
            continue

        if buffer_tokens + sent_tokens > target_tokens:
            flush()
            # carry overlap from the tail of the previous chunk for context continuity
            if chunks and overlap_tokens > 0:
                tail = chunks[-1].content.split()[-overlap_tokens:]
                buffer = [" ".join(tail)]
                buffer_tokens = count_tokens(buffer[0])

        buffer.append(sentence)
        buffer_tokens += sent_tokens

    flush()
    return chunks

def chunk_table(table_json: str, doc_id: str, page: int, bbox: list[float],
                 section_id: str | None, max_rows: int = 25) -> list[Chunk]:
    """
    Never split mid-row. Only split if the table is large, and repeat the
    header row in every piece so each chunk is independently interpretable.
    """
    rows = json.loads(table_json)
    if not rows:
        return []

    header, body = rows[0], rows[1:]

    if len(body) <= max_rows:
        return [Chunk(
            chunk_id=str(uuid.uuid4()), doc_id=doc_id, page=page, bbox=bbox,
            block_type="table", parent_section_id=section_id,
            content=json.dumps(rows),
        )]

    chunks = []
    for i in range(0, len(body), max_rows):
        piece = [header] + body[i:i+max_rows]
        chunks.append(Chunk(
            chunk_id=str(uuid.uuid4()), doc_id=doc_id, page=page, bbox=bbox,
            block_type="table", parent_section_id=section_id,
            content=json.dumps(piece),
        ))
    return chunks

def chunk_figure(caption: str, image_path: str, doc_id: str, page: int,
                  bbox: list[float], section_id: str | None) -> list[Chunk]:
    # captions are short by construction — one chunk, no splitting logic needed
    return [Chunk(
        chunk_id=str(uuid.uuid4()), doc_id=doc_id, page=page, bbox=bbox,
        block_type="figure", parent_section_id=section_id,
        content=caption, image_path=image_path,
    )]