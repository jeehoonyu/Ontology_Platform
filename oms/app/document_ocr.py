"""Bounded local OCR for image uploads and pages without selectable text."""

from contextlib import closing
from functools import lru_cache
from io import BytesIO
from threading import Lock

from fastapi import HTTPException

_lock = Lock()
_pdf_lock = Lock()


@lru_cache(maxsize=1)
def engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def recognize(image):
    import numpy as np
    from PIL import ImageOps

    if image.width * image.height > 16000000:
        raise HTTPException(413, "Image exceeds 16 megapixels")
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((2400, 2400))
    with _lock:
        lines, _ = engine()(np.array(image)[:, :, ::-1].copy())
    return "\n".join(line[1] for line in lines or [])


def image_text(raw):
    from PIL import Image

    with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
        return recognize(image)


def pdf_text(raw):
    from pypdf import PdfReader

    pdf = PdfReader(BytesIO(raw))
    if len(pdf.pages) > 30:
        raise HTTPException(413, "Choose at most 30 pages")
    pages, scanned = [], []
    for index, page in enumerate(pdf.pages):
        text = page.extract_text() or ""
        if not text.strip():
            import pypdfium2 as pdfium

            if len(scanned) >= 8:
                raise HTTPException(
                    413, "Choose at most eight scanned pages per upload"
                )
            with _pdf_lock, closing(pdfium.PdfDocument(raw)) as document:
                source = document[index]
                scale = min(2.5, 2200 / max(source.get_size()))
                bitmap = source.render(scale=scale)
                image = bitmap.to_pil().copy()
                bitmap.close()
                source.close()
            text = recognize(image)
            scanned.append(index + 1)
            if not text.strip():
                text = f"[No text recognized on page {index + 1}]"
        pages.append(text)
    return "\n\n".join(pages), scanned
