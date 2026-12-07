"""Document preflight and PDF/image extraction mode selection (ARCHITECTURE.md §1.9.6)."""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError, PdfStreamError

from proofpath.contracts.common import ExtractionMethod, MimeType
from proofpath.ports.extractor import PreparedDocument, ProofPathError

PDF_TEXT_MIN_CHARS = 200
PDF_TEXT_MAX_CHARS = 50_000


def prepare_document(
    data: bytes,
    mime_type: MimeType,
    *,
    max_pdf_pages: int,
) -> PreparedDocument:
    """Validate document readability/page limits and pick PDF_TEXT vs MULTIMODAL (§1.9.6)."""
    if mime_type in (MimeType.PNG, MimeType.JPEG):
        return PreparedDocument(
            mime_type=mime_type,
            extraction_method=ExtractionMethod.MULTIMODAL,
            raw_bytes=data,
            extracted_text=None,
            page_count=1,
            text_truncated=False,
        )

    try:
        reader = PdfReader(BytesIO(data), strict=False)
    except (PdfReadError, PdfStreamError, Exception) as exc:
        raise ProofPathError("PDF_CORRUPT", f"Failed to parse PDF: {exc}") from exc

    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise ProofPathError("PDF_ENCRYPTED", "PDF is password-protected.") from exc
        if decrypted == 0:
            raise ProofPathError("PDF_ENCRYPTED", "PDF is password-protected.")

    try:
        pages = list(reader.pages)
    except (PdfReadError, PdfStreamError, Exception) as exc:
        raise ProofPathError("PDF_CORRUPT", f"Failed reading PDF pages: {exc}") from exc

    page_count = len(pages)
    if page_count > max_pdf_pages:
        raise ProofPathError(
            "PDF_TOO_MANY_PAGES",
            f"PDF has {page_count} pages; maximum allowed is {max_pdf_pages}.",
        )

    chunks: list[str] = []
    total_chars = 0
    truncated = False
    for page in pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            raise ProofPathError("PDF_CORRUPT", f"Failed extracting PDF text: {exc}") from exc
        if not text:
            continue
        remaining = PDF_TEXT_MAX_CHARS - total_chars
        if len(text) > remaining:
            chunks.append(text[:remaining])
            total_chars = PDF_TEXT_MAX_CHARS
            truncated = True
            break
        chunks.append(text)
        total_chars += len(text)

    combined = "\n".join(chunks)
    if len(combined.strip()) >= PDF_TEXT_MIN_CHARS:
        return PreparedDocument(
            mime_type=mime_type,
            extraction_method=ExtractionMethod.PDF_TEXT,
            raw_bytes=data,
            extracted_text=combined,
            page_count=page_count,
            text_truncated=truncated,
        )

    return PreparedDocument(
        mime_type=mime_type,
        extraction_method=ExtractionMethod.MULTIMODAL,
        raw_bytes=data,
        extracted_text=None,
        page_count=page_count,
        text_truncated=False,
    )
