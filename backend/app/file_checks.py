"""
Checks every uploaded file before it is stored. An unsafe or unreadable file is refused, never saved.

1. Size, and that the content really is the type the name says (first bytes, then actually opening it).
2. PDFs: not password-protected, sensible page count, no scripts, launch actions or embedded files.
3. Virus scan with ClamAV when CLAMAV_HOST is set; always the standard EICAR test signature.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import socket
import struct
import threading
from dataclasses import dataclass

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAGES = 40
MAX_PIXELS = 60_000_000
TYPES = {"application/pdf": (".pdf",), "image/jpeg": (".jpg", ".jpeg"), "image/png": (".png",)}
EICAR = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"
PDF_LOCK = threading.Lock()   # the PDF library (PDFium) is not thread-safe: one thread at a time in this process
ACTIVE_PDF = re.compile(rb"/(JavaScript|Launch|EmbeddedFile|RichMedia)\b")


class FileRejected(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class CheckedFile:
    content_type: str
    page_count: int
    scan_detail: str


def _sniff(data: bytes) -> str | None:
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def _clamav(data: bytes) -> str | None:
    """clamd INSTREAM: returns the virus name, or None when clean. Raises OSError when the scanner is down."""
    address = (os.environ["CLAMAV_HOST"], int(os.getenv("CLAMAV_PORT", "3310")))
    with socket.create_connection(address, timeout=20) as s:
        s.sendall(b"zINSTREAM\0")
        for i in range(0, len(data), 65536):
            chunk = data[i:i + 65536]
            s.sendall(struct.pack("!I", len(chunk)) + chunk)
        s.sendall(struct.pack("!I", 0))
        reply = b""
        while not reply.endswith(b"\0"):
            part = s.recv(4096)
            if not part:
                break
            reply += part
    text = reply.rstrip(b"\0").decode(errors="replace")
    if text.endswith("OK"):
        return None
    if text.endswith("FOUND"):
        return text.split(":", 1)[-1].removesuffix("FOUND").strip()
    raise OSError(f"unexpected scanner reply: {text[:100]}")


def check_file(name: str, data: bytes) -> CheckedFile:
    if not data:
        raise FileRejected(422, f"{name} is empty")
    if len(data) > MAX_FILE_BYTES:
        raise FileRejected(413, f"{name} is larger than 10 MB")
    extension = os.path.splitext(name.lower())[1]
    if extension not in [e for group in TYPES.values() for e in group]:
        raise FileRejected(415, f"{name}: only PDF, JPG and PNG files are accepted")
    if EICAR in data:
        raise FileRejected(422, f"{name} was refused by the security check (test virus signature)")
    content_type = _sniff(data)
    if content_type is None or extension not in TYPES[content_type]:
        raise FileRejected(415, f"{name}: the content is not a real {extension[1:].upper()} file")

    if content_type == "application/pdf":
        import pypdfium2 as pdfium
        try:
            with PDF_LOCK, contextlib.closing(pdfium.PdfDocument(data)) as pdf:
                pages = len(pdf)
                active = (pdfium.raw.FPDFDoc_GetJavaScriptActionCount(pdf) > 0 or pdfium.raw.FPDFDoc_GetAttachmentCount(pdf) > 0)
        except pdfium.PdfiumError as e:
            locked = "password" in str(e).lower()
            raise FileRejected(422, f"{name} is password-protected: please upload it without a password" if locked
                               else f"{name} is damaged and cannot be opened") from e
        if active or ACTIVE_PDF.search(data):
            raise FileRejected(422, f"{name} was refused by the security check (it contains scripts or attachments)")
        if not 1 <= pages <= MAX_PAGES:
            raise FileRejected(422, f"{name} has {pages} pages (the limit is {MAX_PAGES})")
    else:
        from PIL import Image
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise FileRejected(422, f"{name} is too large an image")
                image.load()
        except FileRejected:
            raise
        except Exception as e:  # Pillow raises many types for damaged files
            raise FileRejected(422, f"{name} is damaged and cannot be opened") from e
        pages = 1

    detail = "File type, structure and active content checked"
    if os.getenv("CLAMAV_HOST"):
        try:
            virus = _clamav(data)
        except OSError as e:
            raise FileRejected(503, "Files cannot be virus-checked right now. Please try again in a few minutes") from e
        if virus:
            raise FileRejected(422, f"{name} was refused by the virus scanner ({virus})")
        detail += "; ClamAV: no virus found"
    return CheckedFile(content_type, pages, detail)
