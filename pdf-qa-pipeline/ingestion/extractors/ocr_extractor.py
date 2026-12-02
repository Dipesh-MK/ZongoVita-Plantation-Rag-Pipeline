from __future__ import annotations

import io
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

import numpy as np
import pymupdf
from PIL import Image

from ingestion.layout.detector import Region

logger = logging.getLogger(__name__)

_rapidocr_engine = None


def find_tesseract_binary() -> Optional[str]:
    """Locate the Tesseract OCR executable across Linux, macOS, and Windows."""
    env_cmd = os.environ.get("TESSERACT_CMD")
    if env_cmd and Path(env_cmd).is_file():
        return env_cmd

    on_path = shutil.which("tesseract")
    if on_path:
        return on_path

    candidates = [
        "/opt/homebrew/bin/tesseract",  # macOS Apple Silicon Homebrew
        "/usr/local/bin/tesseract",     # macOS Intel Homebrew / Linux local
        "/usr/bin/tesseract",           # Linux standard package
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        str(Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _ocr_with_tesseract(img: Image.Image, tesseract_bin: str) -> tuple[str, float]:
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = tesseract_bin
    data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
    words, confs = [], []
    for word, conf in zip(data["text"], data["conf"]):
        if word.strip() and str(conf) != "-1":
            try:
                conf_val = float(conf)
            except (TypeError, ValueError):
                continue
            if conf_val >= 0:
                words.append(word)
                confs.append(conf_val)
    text = " ".join(words)
    confidence = (sum(confs) / len(confs)) / 100.0 if confs else 0.0
    return text, confidence


def _ocr_with_rapidocr(img: Image.Image) -> tuple[str, float]:
    global _rapidocr_engine
    from rapidocr_onnxruntime import RapidOCR

    if _rapidocr_engine is None:
        _rapidocr_engine = RapidOCR()
    result, _ = _rapidocr_engine(np.array(img.convert("RGB")))
    if not result:
        return "", 0.0
    words, confs = [], []
    for entry in result:
        if len(entry) >= 3 and entry[1]:
            words.append(str(entry[1]).strip())
            try:
                confs.append(float(entry[2]))
            except (TypeError, ValueError):
                pass
    text = " ".join(words)
    confidence = (sum(confs) / len(confs)) if confs else 0.0
    return text, confidence


def extract_text_region(pdf_path: str, region: Region) -> dict:
    doc = pymupdf.open(pdf_path)
    try:
        page = doc[region.page]
        has_text_layer = bool(page.get_text().strip())

        if has_text_layer:
            # Digital PDF — text is exact, no OCR needed, no confidence uncertainty
            text = page.get_textbox(region.bbox)
            confidence = 1.0
        else:
            # Scanned page — rasterize the region and run cross-platform OCR
            pix = page.get_pixmap(clip=region.bbox, dpi=300)
            img = Image.open(io.BytesIO(pix.tobytes("png")))

            tesseract_bin = find_tesseract_binary()
            if tesseract_bin:
                text, confidence = _ocr_with_tesseract(img, tesseract_bin)
            else:
                try:
                    text, confidence = _ocr_with_rapidocr(img)
                except ImportError:
                    logger.warning(
                        "Neither Tesseract binary nor 'rapidocr-onnxruntime' is available for scanned PDF OCR. "
                        "Install tesseract (brew install tesseract / apt install tesseract-ocr) or pip install rapidocr-onnxruntime."
                    )
                    text, confidence = "", 0.0
    finally:
        doc.close()

    return {"content": text, "ocr_confidence": confidence}