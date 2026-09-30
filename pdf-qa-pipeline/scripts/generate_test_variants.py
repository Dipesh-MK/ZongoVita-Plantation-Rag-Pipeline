# scripts/generate_test_variants.py
import os
import ollama
import pymupdf
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from reportlab.lib.units import inch
import textwrap

MODEL = "qwen2.5:14b-instruct"
VARIANTS_DIR = "data/variants"   # separate subfolder, kept apart from real uploads

def extract_text(pdf_path: str) -> str:
    doc = pymupdf.open(pdf_path)
    return "\n\n".join(page.get_text() for page in doc)

def write_pdf(text: str, output_path: str):
    c = canvas.Canvas(output_path, pagesize=letter)
    width, height = letter
    x_margin, y_margin = inch, inch
    y = height - y_margin
    line_height = 14
    for paragraph in text.split("\n\n"):
        for line in textwrap.wrap(paragraph, width=95):
            if y < y_margin:
                c.showPage()
                y = height - y_margin
            c.drawString(x_margin, y, line)
            y -= line_height
        y -= line_height
    c.save()

def llm_revise(text: str, instruction: str) -> str:
    response = ollama.chat(
        model=MODEL,
        messages=[{
            "role": "user",
            "content": (
                f"{instruction}\n\n"
                f"Return ONLY the revised text, no preamble, no explanation.\n\n"
                f"TEXT:\n{text}"
            )
        }]
    )
    return response["message"]["content"].strip()

def make_variant(original_text: str, edit_type: str) -> str:
    paragraphs = original_text.split("\n\n")
    long_paragraphs = [i for i, p in enumerate(paragraphs) if len(p) > 150]

    if edit_type == "one_word":
        i = long_paragraphs[0]
        paragraphs[i] = llm_revise(
            paragraphs[i],
            "Change exactly one technical term or number in this paragraph "
            "(e.g. a unit, a value, or a synonym swap). Keep everything else word-for-word identical."
        )

    elif edit_type == "one_paragraph_reworded":
        i = long_paragraphs[len(long_paragraphs) // 2]
        paragraphs[i] = llm_revise(
            paragraphs[i],
            "Paraphrase this paragraph, keeping the same technical meaning and all facts, "
            "but rewriting the sentence structure and wording."
        )

    elif edit_type == "one_paragraph_removed":
        del paragraphs[long_paragraphs[len(long_paragraphs) // 2]]

    elif edit_type == "heavy_rewrite":
        for i in long_paragraphs[:max(1, len(long_paragraphs) // 5)]:
            paragraphs[i] = llm_revise(
                paragraphs[i],
                "Substantially rewrite this paragraph in a different style, "
                "while preserving the technical facts."
            )

    return "\n\n".join(paragraphs)

if __name__ == "__main__":
    os.makedirs(VARIANTS_DIR, exist_ok=True)

    original_path = "data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf"
    original_text = extract_text(original_path)

    for edit_type in ["one_word", "one_paragraph_reworded", "one_paragraph_removed", "heavy_rewrite"]:
        print(f"Generating variant: {edit_type} ...")
        variant_text = make_variant(original_text, edit_type)
        out_path = os.path.join(VARIANTS_DIR, f"variant_{edit_type}.pdf")
        write_pdf(variant_text, out_path)
        print(f"  → {out_path}")