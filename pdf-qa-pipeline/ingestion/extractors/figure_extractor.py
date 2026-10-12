import pymupdf
import os
from ingestion.layout.detector import Region
from observability import llm_client

def extract_figure_region(pdf_path: str, region: Region, doc_id: str,
                           output_dir: str = "data/images") -> dict:
    os.makedirs(output_dir, exist_ok=True)
    doc = pymupdf.open(pdf_path)
    page = doc[region.page]

    pix = page.get_pixmap(clip=region.bbox, dpi=200)
    x0, y0 = int(region.bbox[0]), int(region.bbox[1])
    image_path = os.path.join(output_dir, f"{doc_id}_p{region.page}_{x0}_{y0}.png")
    pix.save(image_path)

    with open(image_path, "rb") as f:
        img_bytes = f.read()

    response = llm_client.chat(
        messages=[{
            "role": "user",
            "content": (
                "Describe this technical diagram or image in detail — labeled "
                "components, equipment names, and what it illustrates. This "
                "caption will be used for search indexing, so be specific."
            ),
            "images": [img_bytes],
        }],
        component="figure_extractor",
        image_paths=[image_path],
        metadata={"doc_id": doc_id, "page": region.page, "bbox": region.bbox},
    )
    caption = response["message"]["content"].strip()
    return {"content": caption, "image_path": image_path}