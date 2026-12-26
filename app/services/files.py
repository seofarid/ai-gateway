import asyncio
import base64
import io
import os
import re
import secrets
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from pypdf import PdfReader

import config
from security import ALLOWED_DOC_EXTS, ALLOWED_IMAGE_EXTS, ALLOWED_TEXT_EXTS, sanitize_filename, validate_image_magic

STORED_FILENAME_PATTERN = re.compile(r"^img_[a-f0-9]{32}\.(png|jpg|jpeg|webp)$")
MAX_DOCX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024


def get_uploads_dir() -> Path:
    env_dir = os.environ.get("DATA_DIR")
    base = Path(env_dir) if env_dir else config.DATA_DIR
    uploads = base / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    return uploads


def resolve_stored_upload(stored_name: str) -> Path | None:
    if not stored_name or not STORED_FILENAME_PATTERN.match(stored_name):
        return None
    uploads = get_uploads_dir().resolve()
    candidate = (uploads / stored_name).resolve()
    if candidate.parent != uploads or not candidate.is_file():
        return None
    return candidate


def load_stored_image_data_uri(stored_name: str | None, mime: str | None) -> str | None:
    if not stored_name or not mime:
        return None
    path = resolve_stored_upload(stored_name)
    if not path:
        return None
    try:
        raw = path.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return None


def cleanup_stored_uploads(stored_names: list[str]) -> None:
    for name in stored_names:
        path = resolve_stored_upload(name)
        if path:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass


def _extract_pdf_sync(raw_bytes: bytes) -> tuple[str, int, int]:
    reader = PdfReader(io.BytesIO(raw_bytes))
    total_pages = len(reader.pages)
    pages_text = []
    char_count = 0
    for idx, page in enumerate(reader.pages[:50], start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages_text.append(f"--- Page {idx} ---\n{txt}")
            char_count += len(txt)
            if char_count >= config.MAX_EXTRACTED_CHARS:
                break
    extracted = "\n\n".join(pages_text).replace("\x00", "")
    return extracted, total_pages, len(extracted)


def _extract_docx_sync(raw_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        total_uncompressed = sum(info.file_size for info in zf.infolist())
        if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
            raise ValueError("DOCX archive uncompressed content exceeds limit.")
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX document.")
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p"):
            texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
            line = "".join(texts).strip()
            if line:
                paragraphs.append(line)
    return "\n".join(paragraphs).replace("\x00", "")


async def parse_uploaded_file(upload: UploadFile) -> tuple[str, str | None, str | None, str | None, str | None]:
    safe_name = sanitize_filename(upload.filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in (ALLOWED_IMAGE_EXTS | ALLOWED_TEXT_EXTS | ALLOWED_DOC_EXTS):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Allowed: PNG, JPG, WEBP, PDF, DOCX, TXT, MD, CSV, JSON, and code files.",
        )

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > config.MAX_UPLOAD_FILE_BYTES:
            limit_mb = config.MAX_UPLOAD_FILE_BYTES // (1024 * 1024)
            raise HTTPException(status_code=413, detail=f"Uploaded file exceeds {limit_mb} MB limit.")
        chunks.append(chunk)

    raw_bytes = b"".join(chunks)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if ext in ALLOWED_IMAGE_EXTS:
        mime = validate_image_magic(raw_bytes, ext)
        if not mime:
            raise HTTPException(status_code=400, detail="Invalid or corrupted image file.")
        stored_ext = ".jpg" if ext == ".jpeg" else ext
        stored_name = f"img_{secrets.token_hex(16)}{stored_ext}"
        dest = get_uploads_dir() / stored_name
        dest.write_bytes(raw_bytes)
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        return safe_name, f"data:{mime};base64,{b64}", None, stored_name, mime

    if ext == ".pdf":
        try:
            extracted, total_pages, raw_len = await asyncio.to_thread(_extract_pdf_sync, raw_bytes)
        except Exception:
            raise HTTPException(status_code=400, detail="Could not extract text from PDF.")
        if not extracted.strip():
            raise HTTPException(
                status_code=400,
                detail="No selectable text found in PDF (for scanned PDFs, upload screenshots instead).",
            )
        truncated = extracted[:config.MAX_EXTRACTED_CHARS]
        trunc_note = (
            f"\n[Note: Truncated to first {config.MAX_EXTRACTED_CHARS} chars of {total_pages}-page PDF]"
            if raw_len > config.MAX_EXTRACTED_CHARS or total_pages > 50
            else ""
        )
        return safe_name, None, f"[Attached PDF: {safe_name}]{trunc_note}\n{truncated}\n[End of PDF]", None, None

    if ext == ".docx":
        try:
            extracted = await asyncio.to_thread(_extract_docx_sync, raw_bytes)
        except Exception:
            raise HTTPException(status_code=400, detail="Could not extract text from DOCX file.")
        if not extracted.strip():
            raise HTTPException(status_code=400, detail="No readable text found in DOCX file.")
        truncated = extracted[:config.MAX_EXTRACTED_CHARS]
        trunc_note = (
            f"\n[Note: Truncated to first {config.MAX_EXTRACTED_CHARS} chars]"
            if len(extracted) > config.MAX_EXTRACTED_CHARS
            else ""
        )
        return safe_name, None, f"[Attached DOCX: {safe_name}]{trunc_note}\n{truncated}\n[End of DOCX]", None, None

    decoded = raw_bytes.decode("utf-8", errors="replace").replace("\x00", "")
    truncated = decoded[:config.MAX_EXTRACTED_CHARS]
    trunc_note = (
        f"\n[Note: Truncated to first {config.MAX_EXTRACTED_CHARS} chars]"
        if len(decoded) > config.MAX_EXTRACTED_CHARS
        else ""
    )
    return safe_name, None, f"[Attached File: {safe_name}]{trunc_note}\n```\n{truncated}\n```\n[End of File]", None, None
