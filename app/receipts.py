"""Receipt uploads: checked by content (not by what the browser claims), size-capped,
and stored encrypted in the database alongside the expense."""
from __future__ import annotations

import re

from .web import FormError

MAX_BYTES = 10 * 1024 * 1024
INLINE_TYPES = {"image/jpeg", "image/png", "image/webp"}  # shown in the page; others download


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"heis"):
        return "image/heic"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def clean_filename(name: str, ctype: str) -> str:
    base = re.sub(r"[^\w.\- ]+", "", (name or "").replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")[:80]
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic",
           "application/pdf": ".pdf"}[ctype]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return (stem or "receipt") + ext


def validate(upload) -> tuple[bytes, str, str]:
    data = upload.file.read(MAX_BYTES + 1)
    if not data:
        raise FormError("The receipt file is empty.")
    if len(data) > MAX_BYTES:
        raise FormError("Receipts can be at most 10 MB.")
    ctype = sniff(data)
    if ctype is None:
        raise FormError("Receipts must be a photo (JPEG, PNG, WebP or HEIC) or a PDF.")
    return data, ctype, clean_filename(upload.filename, ctype)
