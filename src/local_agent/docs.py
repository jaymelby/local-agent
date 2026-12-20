from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .ocr import ocr_image_files, ocr_pdf_pages

_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})


def extract_document_text(
    path: Path,
    *,
    max_chars: int = 10_000,
    max_pages: int = 10,
    max_rows: int = 80,
    ocr_fallback: bool = True,
) -> dict[str, Any]:
    """Extract readable text from PDF (with offline OCR fallback), DOCX, XLSX, PPTX, images, or text."""
    suffix = path.suffix.lower()

    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        total_pages = len(reader.pages)
        page_limit = min(total_pages, max_pages)
        page_texts: dict[int, str] = {}
        empty_indices: list[int] = []

        for idx in range(page_limit):
            text = (reader.pages[idx].extract_text() or "").strip()
            page_texts[idx] = text
            if len(text) < 15:
                empty_indices.append(idx)

        ocr_used = False
        ocr_pages: list[int] = []
        ocr_error: str | None = None
        if ocr_fallback and empty_indices:
            try:
                ocr_results = ocr_pdf_pages(path, empty_indices)
                for idx, ocr_text in ocr_results.items():
                    if ocr_text.strip():
                        page_texts[idx] = ocr_text.strip()
                        ocr_used = True
                        ocr_pages.append(idx + 1)
            except Exception as exc:
                ocr_error = str(exc)

        chunks: list[str] = []
        pages_read = 0
        for idx in range(page_limit):
            pages_read += 1
            text = page_texts.get(idx, "").strip()
            if text:
                tag = " (OCR)" if (idx + 1) in ocr_pages else ""
                chunks.append(f"--- Page {idx + 1}/{total_pages}{tag} ---\n{text}")
            if sum(len(c) for c in chunks) >= max_chars:
                break

        joined = "\n\n".join(chunks)
        truncated = len(joined) > max_chars or total_pages > pages_read
        result: dict[str, Any] = {
            "format": "pdf",
            "total_pages": total_pages,
            "pages_read": pages_read,
            "ocr_used": ocr_used,
            "ocr_pages": ocr_pages,
            "truncated": truncated,
            "content": joined[:max_chars],
        }
        if ocr_error:
            result["ocr_error"] = ocr_error
        if not joined.strip():
            result["note"] = (
                "No extractable text found even after offline OCR. "
                "Do not re-read this PDF with larger max_pages."
            )
        return result

    if suffix in _IMAGE_EXTS:
        texts = ocr_image_files([path])
        text = texts[0].strip() if texts else ""
        return {
            "format": "image_ocr",
            "ocr_used": True,
            "truncated": len(text) > max_chars,
            "content": text[:max_chars],
        }

    if suffix == ".docx":
        import docx

        document = docx.Document(str(path))
        lines: list[str] = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        for t_idx, table in enumerate(document.tables[:10], start=1):
            lines.append(f"--- Table {t_idx} ---")
            for row in table.rows[:max_rows]:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    lines.append(" | ".join(cells))
        joined = "\n".join(lines)
        return {
            "format": "docx",
            "paragraphs": len(document.paragraphs),
            "tables": len(document.tables),
            "truncated": len(joined) > max_chars,
            "content": joined[:max_chars],
        }

    if suffix in {".xlsx", ".xlsm"}:
        import openpyxl

        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            sheet_names = list(wb.sheetnames)
            parts: list[str] = []
            for sname in sheet_names[:5]:
                ws = wb[sname]
                parts.append(f"--- Sheet: {sname} ---")
                row_count = 0
                for row in ws.iter_rows(values_only=True):
                    if row_count >= max_rows:
                        parts.append(f"... [sheet truncated at {max_rows} rows]")
                        break
                    vals = ["" if v is None else str(v).strip() for v in row]
                    if any(vals):
                        parts.append(" | ".join(vals))
                        row_count += 1
            joined = "\n".join(parts)
            return {
                "format": "xlsx",
                "sheets": sheet_names,
                "truncated": len(joined) > max_chars,
                "content": joined[:max_chars],
            }
        finally:
            wb.close()

    if suffix == ".pptx":
        slides_text: list[str] = []
        with zipfile.ZipFile(path, "r") as zf:
            slide_files = sorted(
                (n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                key=lambda s: (len(s), s),
            )
            for idx, sfile in enumerate(slide_files[:max_pages], start=1):
                root = ET.fromstring(zf.read(sfile))
                texts = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
                if texts:
                    slides_text.append(f"--- Slide {idx}/{len(slide_files)} ---\n" + " ".join(texts))
        joined = "\n\n".join(slides_text)
        return {
            "format": "pptx",
            "slides_read": min(len(slides_text), max_pages),
            "truncated": len(joined) > max_chars,
            "content": joined[:max_chars],
        }

    # Plain-text fallback (.txt, .md, .csv, .json, .html, .eml, etc.)
    raw = path.read_bytes()
    text = raw[:max_chars].decode("utf-8", errors="replace")
    return {
        "format": suffix.lstrip(".") or "text",
        "size_bytes": len(raw),
        "truncated": len(raw) > max_chars,
        "content": text,
    }
