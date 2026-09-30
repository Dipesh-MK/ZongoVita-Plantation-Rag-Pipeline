from ingestion.layout.detector import detect_regions
from ingestion.hierarchy.section_detector import detect_section_headers, _find_section
from ingestion.hierarchy.chunker import chunk_text, chunk_table, chunk_figure
from ingestion.extractors.ocr_extractor import extract_text_region
from ingestion.extractors.table_extractor import extract_table_region
from ingestion.extractors.figure_extractor import extract_figure_region
from storage.models import Chunk

def assemble_chunks(pdf_path: str, doc_id: str) -> list[Chunk]:
    headers = detect_section_headers(pdf_path)
    regions = detect_regions(pdf_path)

    all_chunks: list[Chunk] = []

    for region in regions:
        section_id = _find_section(region.page, region.bbox, headers)

        if region.block_type == "text":
            result = extract_text_region(pdf_path, region)
            all_chunks.extend(chunk_text(
                result["content"], doc_id, region.page, region.bbox, section_id
            ))

        elif region.block_type == "table":
            result = extract_table_region(pdf_path, region)
            all_chunks.extend(chunk_table(
                result["content"], doc_id, region.page, region.bbox, section_id
            ))

        elif region.block_type == "figure":
            result = extract_figure_region(pdf_path, region, doc_id)
            all_chunks.extend(chunk_figure(
                result["content"], result["image_path"], doc_id, region.page, region.bbox, section_id
            ))

    return all_chunks