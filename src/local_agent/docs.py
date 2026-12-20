from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any


def extract_document_text(
    path: Path,
    *,
    max_chars: int = 10_000,
    max_pages: int = 10,
    max_rows: int = 80,
) -> dict[str, Any]:
    """Extract readable text from PDF, DOCX, XLSX, PPTX, or plain-text files."""
    suffix = path.suffix.lower()

    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        total_pages = len(reader.pages)
        chunks: list[str] = []
        pages_read = 0
        for idx, page in enumerate(reader.pages[:max_pages], start=1):
            pages_read += 1
            text = (page.extract_text() or "").strip()
            if text:
                chunks.append(f"--- Page {idx}/{total_pages} ---\n{text}")
            if sum(len(c) for c in chunks) >= max_chars:
                break
        joined = "\n\n".join(chunks)
        truncated = len(joined) > max_chars or total_pages > pages_read
        result: dict[str, Any] = {
            "format": "pdf",
            "total_pages": total_pages,
            "pages_read": pages_read,
            "truncated": truncated,
            "content": joined[:max_chars],
        }
        if not joined.strip():
            result["note"] = (
                "No extractable text found (likely a scanned/image-based PDF). "
                "Do not re-read this PDF with larger max_pages."
            )
        return result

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
