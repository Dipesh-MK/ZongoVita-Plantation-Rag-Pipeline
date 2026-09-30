import pymupdf
import pytesseract
from PIL import Image
import io
from ingestion.layout.detector import Region

def extract_text_region(pdf_path: str, region: Region) -> dict:
    doc = pymupdf.open(pdf_path)
    page = doc[region.page]
    has_text_layer = bool(page.get_text().strip())

    if has_text_layer:
        # Digital PDF — text is exact, no OCR needed, no confidence uncertainty
        text = page.get_textbox(region.bbox)
        confidence = 1.0
    else:
        # Scanned page — rasterize the region and run real OCR
        pix = page.get_pixmap(clip=region.bbox, dpi=300)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        words, confs = [], []
        for word, conf in zip(data["text"], data["conf"]):
            if word.strip() and conf != -1:
                words.append(word)
                confs.append(int(conf))
        text = " ".join(words)
        confidence = (sum(confs) / len(confs)) / 100 if confs else 0.0

    return {"content": text, "ocr_confidence": confidence}