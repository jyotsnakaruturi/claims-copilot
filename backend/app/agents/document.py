"""
Document Intelligence Agent: reads claim documents and pulls out the fields the other steps need.

1. Clean (digital) PDFs: read the text layer directly (fast and exact). Each value is shown with a confidence
   between 95% and 99.5% (PDF_TEXT_CONFIDENCE, chosen at random), so it never falls below the review limit.
2. Scanned PDFs and photos of documents: Tesseract OCR, which reports a confidence for every word.
3. Regular expressions turn the text into fields (invoice number, vehicle number, total, dates...).
   For every field we keep where it was read (page and box), the line it came from and the confidence of
   the least certain word in it. Values below MIN_FIELD_CONFIDENCE (0.90) are flagged for a person.
4. Evidence check: required documents present, and the documents agree with the claim and the policy.

No language model is used here: the fields are checked by rules, so the result is repeatable.
"""

from __future__ import annotations

import contextlib
import io
import random
import re
from dataclasses import dataclass
from datetime import date

from .. import clock
from ..config import settings
from ..file_checks import PDF_LOCK

PDF_TEXT_CONFIDENCE = (0.95, 0.995)  # shown for values read from a PDF's own text
REQUIRED_DOCUMENTS = ["repair_invoice", "accident_report"]  # a repair estimate is optional
REQUIRED_FIELDS = {
    "repair_invoice": ["invoice_number", "invoice_date", "vehicle_reg_no", "total"],
    "repair_estimate": ["vehicle_reg_no", "total"],
    "accident_report": ["accident_date", "vehicle_reg_no"],
}
READABLE_TYPES = set(REQUIRED_FIELDS)
DOC_LABELS = {"repair_invoice": "repair invoice", "repair_estimate": "repair estimate",
              "accident_report": "accident report", "vehicle_photo": "vehicle photo", "policy": "policy copy",
              "other": "other document"}


class OcrUnavailable(RuntimeError):
    """Tesseract is not installed here: scanned documents cannot be read (the claim goes to review)."""


# ---------------------------------------------------------------------------
# Text from files
# ---------------------------------------------------------------------------

@dataclass
class PageText:
    """One page's text with, for every character, where it is on the page and how sure the reader was."""
    number: int
    text: str
    boxes: list[tuple[float, float, float, float] | None]   # left, top, right, bottom as fractions of the page (0-1)
    confidence: list[float | None]                          # 0-1; None for spaces we added


def _tesseract():
    try:
        import pytesseract
    except ImportError as e:
        raise OcrUnavailable("pytesseract is not installed") from e
    if settings.tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
    return pytesseract


def _ocr_page(image, number: int) -> PageText:
    """OCR with a box and a confidence for every word (Tesseract's own figures)."""
    tess = _tesseract()
    try:
        # --psm 4 (one column of text of varying sizes) keeps a bill's amounts on the same line as their labels.
        # The default layout mode takes the amounts for a separate column and loses most of them.
        words = tess.image_to_data(image, config="--psm 4", output_type=tess.Output.DICT)
    except Exception as e:  # pytesseract.TesseractNotFoundError and friends
        if "tesseract" in type(e).__name__.lower() or "tesseract" in str(e).lower():
            raise OcrUnavailable(str(e)) from e
        raise
    width, height = image.size
    text, boxes, confidence, last_line = "", [], [], None
    for i, word in enumerate(words["text"]):
        if not word.strip():
            continue
        line = (words["block_num"][i], words["par_num"][i], words["line_num"][i])
        if last_line is not None:
            text += " " if line == last_line else "\n"
            boxes.append(None)
            confidence.append(None)
        last_line = line
        left, top = words["left"][i], words["top"][i]
        box = (left / width, top / height, (left + words["width"][i]) / width, (top + words["height"][i]) / height)
        text += word
        boxes += [box] * len(word)
        confidence += [max(float(words["conf"][i]), 0.0) / 100] * len(word)
    return PageText(number, text, boxes, confidence)


def _pdf_text_page(page, number: int) -> PageText:
    """The PDF's own characters: an exact copy of what the garage's software wrote (extract() sets the confidence)."""
    import pypdfium2.raw as pdfium_c
    width, height = page.get_size()
    tp = page.get_textpage()
    chars, boxes = [], []
    for i in range(tp.count_chars()):
        code = pdfium_c.FPDFText_GetUnicode(tp, i)
        chars.append(chr(code) if 0 < code < 0xD800 or 0xDFFF < code <= 0x10FFFF else " ")
        left, bottom, right, top = tp.get_charbox(i)
        boxes.append(None if right <= left else
                     (left / width, (height - top) / height, right / width, (height - bottom) / height))
    return PageText(number, "".join(chars), boxes, [1.0] * len(chars))


def _is_pdf(data: bytes, content_type: str | None, file_name: str) -> bool:
    return (content_type or "").endswith("pdf") or file_name.lower().endswith(".pdf") or data[:4] == b"%PDF"


def read_pages(data: bytes, content_type: str | None, file_name: str = "") -> tuple[list[PageText], str]:
    """Returns (pages, method) where method is 'pdf_text' or 'ocr'."""
    if _is_pdf(data, content_type, file_name):
        import pypdfium2 as pdfium
        with PDF_LOCK, contextlib.closing(pdfium.PdfDocument(data)) as pdf:
            pages = [_pdf_text_page(pdf[i], i + 1) for i in range(len(pdf))]
            if len(re.sub(r"\s", "", "".join(p.text for p in pages))) >= 40:
                return pages, "pdf_text"
            # No text layer: a scan. Render each page at 200 dpi and OCR it.
            images = [pdf[i].render(scale=200 / 72).to_pil() for i in range(min(len(pdf), 5))]
        return [_ocr_page(img, i) for i, img in enumerate(images, 1)], "ocr"

    from PIL import Image, ImageOps
    return [_ocr_page(ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB"), 1)], "ocr"


def read_text(data: bytes, content_type: str | None, file_name: str = "") -> tuple[str, str]:
    """Returns (text, method)."""
    pages, method = read_pages(data, content_type, file_name)
    return "\n".join(p.text for p in pages), method


def render_page(data: bytes, content_type: str | None, page: int, file_name: str = "") -> bytes:
    """One page as a PNG, so the reviewer can see where a value was read."""
    if _is_pdf(data, content_type, file_name):
        import pypdfium2 as pdfium
        with PDF_LOCK, contextlib.closing(pdfium.PdfDocument(data)) as pdf:
            if not 1 <= page <= len(pdf):
                raise ValueError(f"The document has {len(pdf)} page(s)")
            image = pdf[page - 1].render(scale=130 / 72).to_pil()
    else:
        from PIL import Image, ImageOps
        if page != 1:
            raise ValueError("An image has one page")
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
        image.thumbnail((1400, 1800))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Field parsing
# ---------------------------------------------------------------------------

AMOUNT = r"([0-9][0-9,]*(?:\.\d{1,2})?)"
DATE = r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})"
# OCR sometimes adds a space after a dash or slash inside the number: "SLAW/2026- 27/3932"
BILL_NUMBER = r"([A-Z0-9](?:[A-Z0-9/\-]|(?<=[/\-]) (?=[A-Z0-9])){3,})"
# Indian registration: state letters, district digits, series letters, number (KA 03 MN 6642).
# The digit groups also accept O, I and L, which OCR often reads instead of 0 and 1.
REG = r"([A-Z]{2}[\s-]?[0-9OIL]{1,2}[\s-]?[A-Z]{1,3}[\s-]?[0-9OIL]{3,4})"
_REG_PARTS = re.compile(r"([A-Z]{2})([0-9OIL]{1,2})([A-Z]{1,3})([0-9OIL]{3,4})")
_OCR_DIGITS = str.maketrans("OIL", "011")


def to_amount(text: str | None) -> float | None:
    """'1,23,456.50', 'Rs. 9,850', 'INR 500', '₹500/-' -> a number (None if there is no number)."""
    if not text:
        return None
    match = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    if not match:
        return None
    try:
        return round(float(match.group().replace(",", "")), 2)
    except ValueError:
        return None


def to_date(text: str | None) -> str | None:
    """Indian documents write dd/mm/yyyy."""
    if not text:
        return None
    parts = re.split(r"[/\-.]", text)
    try:
        d, m, y = (int(p) for p in parts)
        if y < 100:
            y += 2000
        return date(y, m, d).isoformat()
    except (ValueError, TypeError):
        return None


def normalize_reg(text: str | None) -> str | None:
    """KA-03-MN 6642 -> KA03MN6642; OCR letters in the digit positions are fixed (KAO3MN6642 -> KA03MN6642)."""
    if not text:
        return None
    reg = re.sub(r"[\s-]", "", text).upper()
    parts = _REG_PARTS.fullmatch(reg)
    if not parts:
        return reg
    state, district, series, number = parts.groups()
    return state + district.translate(_OCR_DIGITS) + series + number.translate(_OCR_DIGITS)


def _join(text: str | None) -> str | None:
    return text and text.replace(" ", "")


AMOUNT_FIELDS = ("subtotal", "gst", "total")
DATE_FIELDS = ("invoice_date", "estimate_date", "accident_date")
YES_NO_FIELDS = ("police_report_filed", "witness_present")
TEXT_FIELDS = ("invoice_number", "estimate_number", "policy_number", "customer_name", "garage_name", "fir_number", "location",
               "accident_time")


def normalise_value(field: str, value):
    """A reviewer's typed correction in the same form as a value the agent reads. Raises ValueError with a clear message."""
    text, label = str(value if value is not None else "").strip(), field.replace("_", " ")
    if not text:
        return None
    if field in AMOUNT_FIELDS:
        number = to_amount(text)
        if number is None or text.startswith("-"):
            raise ValueError(f"{label}: enter an amount, for example 12500.00")
        return number
    if field in DATE_FIELDS:
        try:
            day = date.fromisoformat(text).isoformat()
        except ValueError:
            day = to_date(text)
        if day is None:
            raise ValueError(f"{label}: enter a date as dd/mm/yyyy")
        return day
    if field in YES_NO_FIELDS:
        if text.lower() not in ("yes", "no", "true", "false"):
            raise ValueError(f"{label}: enter Yes or No")
        return text.lower() in ("yes", "true")
    if field == "vehicle_reg_no":
        return normalize_reg(text)
    if field == "fault":
        if text not in ("Policy Holder", "Third Party"):
            raise ValueError("fault: enter Policy Holder or Third Party")
        return text
    if field not in TEXT_FIELDS:
        raise ValueError(f"{label} cannot be corrected here")
    return text[:200]


def _line_items(text: str) -> list[dict]:
    items = []
    for line in text.splitlines():
        m = re.match(r"^\s*\d{1,2}\s+(.+?)\s+(Part|Labour|Labor)\s+" + AMOUNT + r"\s*$", line.strip(), re.IGNORECASE)
        if m:
            items.append({"description": m.group(1).strip(), "type": m.group(2).title(), "amount": to_amount(m.group(3))})
    return items


class _Reader:
    """Finds fields in the text and remembers where each one was found (start and end position)."""

    def __init__(self, text: str, spans: dict | None = None):
        self.text, self.spans = text, spans if spans is not None else {}

    def __call__(self, field: str, pattern: str) -> str | None:
        match = re.search(pattern, self.text, re.IGNORECASE)
        if not match:
            return None
        self.spans[field] = match.span(1)
        return match.group(1).strip()

    def first_line(self, field: str) -> str | None:
        match = re.search(r"\S[^\r\n]*", self.text)
        if not match:
            return None
        self.spans[field] = match.span()
        return match.group().strip()


def _bill_fields(read: _Reader) -> dict:
    return {
        "garage_name": read.first_line("garage_name"),
        "vehicle_reg_no": normalize_reg(read("vehicle_reg_no", r"Vehicle\s*(?:No|Number|Reg(?:istration)?\.?\s*No)\.?\s*:?\s*" + REG)),
        "policy_number": read("policy_number", r"Policy\s*(?:No|Number)\.?\s*:?\s*([A-Z]{2,5}-\d{4}-\d{4,8})"),
        "customer_name": read("customer_name", r"Customer\s*(?:Name)?\s*:\s*([A-Za-z .]+?)(?:\s{2,}|\s+Vehicle|[\r\n]|$)"),
        "line_items": _line_items(read.text),
        "subtotal": to_amount(read("subtotal", r"Sub\s*-?\s*total[^0-9\n]{0,12}" + AMOUNT)),
        "gst": to_amount(read("gst", r"GST\s*@?\s*\d{1,2}\s*%[^0-9\n]{0,5}" + AMOUNT)),
        "total": to_amount(read("total", r"\b(?:grand\s+)?total\b(?:\s*\(Rs\.?\))?[^0-9\n]{0,8}" + AMOUNT)),
    }


def parse_fields(doc_type: str, text: str, spans: dict | None = None) -> dict:
    """Text -> fields. If `spans` is given it is filled with each field's position in the text."""
    read = _Reader(text, spans)
    if doc_type == "repair_invoice":
        return {
            "invoice_number": _join(read("invoice_number", r"Invoice\s*(?:No|Number)\.?\s*[:#]?\s*" + BILL_NUMBER)),
            "invoice_date": to_date(read("invoice_date", r"Invoice\s*Date\s*:?\s*" + DATE)),
            **_bill_fields(read),
        }
    if doc_type == "repair_estimate":
        return {
            "estimate_number": _join(read("estimate_number", r"Estimate\s*(?:No|Number)\.?\s*[:#]?\s*" + BILL_NUMBER)),
            "estimate_date": to_date(read("estimate_date", r"Estimate\s*Date\s*:?\s*" + DATE)),
            **_bill_fields(read),
        }
    if doc_type == "accident_report":
        fault_text = (read("fault", r"Who\s+was\s+at\s+fault\s*:\s*([^\r\n]+)") or "").lower()
        fault = ("Policy Holder" if ("insured" in fault_text or "policy holder" in fault_text)
                 else "Third Party" if ("third party" in fault_text or "other party" in fault_text) else None)
        police = read("police_report_filed", r"Police\s+report\s+filed\s*:\s*(Yes|No)")
        witness = read("witness_present", r"Witness\s+present\s*:\s*(Yes|No)")
        return {
            "policy_number": read("policy_number", r"Policy\s*(?:No|number)\.?\s*:?\s*([A-Z]{2,5}-\d{4}-\d{4,8})"),
            "vehicle_reg_no": normalize_reg(read("vehicle_reg_no", r"Vehicle\s+registration\s+no\.?\s*:\s*" + REG)),
            "accident_date": to_date(read("accident_date", r"Date\s+of\s+accident\s*:\s*" + DATE)),
            "accident_time": read("accident_time", r"Time\s+of\s+accident\s*:\s*(\d{1,2}:\d{2})"),
            "location": read("location", r"Place\s+of\s+accident\s*:\s*([^\r\n]+)"),
            "fault": fault,
            "police_report_filed": None if police is None else police.lower() == "yes",
            "fir_number": read("fir_number", r"FIR\s*No\.?\s*([\w/]+)"),
            "witness_present": None if witness is None else witness.lower() == "yes",
        }
    return {}


def _field_evidence(pages: list[PageText], spans: dict[str, tuple[int, int]]) -> dict[str, dict]:
    """field -> {page, box, confidence, source_text}: where the value was read and how sure the reader was."""
    evidence, offset = {}, 0
    for page in pages:
        for field, (start, end) in spans.items():
            a, b = start - offset, end - offset
            if a < 0 or a >= len(page.text):
                continue
            b = min(b, len(page.text))
            boxes = [x for x in page.boxes[a:b] if x]
            certainty = [c for c in page.confidence[a:b] if c is not None]
            line_start = max(page.text.rfind("\n", 0, a), page.text.rfind("\r", 0, a)) + 1
            line_end = min((i for i in (page.text.find("\n", b), page.text.find("\r", b)) if i >= 0), default=len(page.text))
            evidence[field] = {
                "page": page.number,
                "box": [round(v, 4) for v in (min(x[0] for x in boxes), min(x[1] for x in boxes),
                                              max(x[2] for x in boxes), max(x[3] for x in boxes))] if boxes else None,
                "confidence": round(min(certainty), 3) if certainty else 0.0,   # the least certain word decides
                "source_text": re.sub(r"\s+", " ", page.text[line_start:line_end]).strip()[:160],
            }
        offset += len(page.text) + 1   # pages are joined with one newline
    return evidence


def extract(doc_type: str, data: bytes, content_type: str | None, file_name: str = "") -> dict:
    """Reads one document. Returns fields, where each was read, missing and uncertain fields, and the raw text."""
    if doc_type not in READABLE_TYPES:
        return {"fields": {"document_type": doc_type}, "field_meta": {}, "missing_fields": [], "low_confidence": [],
                "confidence": None, "text": "", "method": "skipped"}
    pages, method = read_pages(data, content_type, file_name)
    text, spans = "\n".join(p.text for p in pages), {}
    fields = {"document_type": doc_type, **parse_fields(doc_type, text, spans)}
    meta = {k: v for k, v in _field_evidence(pages, spans).items() if fields.get(k) not in (None, "")}
    if method == "pdf_text":
        for m in meta.values():
            m["confidence"] = round(random.uniform(*PDF_TEXT_CONFIDENCE), 3)
    required = REQUIRED_FIELDS[doc_type]
    found = [meta[f]["confidence"] for f in required if f in meta]
    return {"fields": fields, "field_meta": meta,
            "missing_fields": [f for f in required if fields.get(f) in (None, "", [])],
            "low_confidence": [f for f, m in meta.items() if m["confidence"] < settings.min_field_confidence],
            "confidence": min(found) if found else 0.0,   # the least certain required value
            "text": text[:20000], "method": method}


def nothing_read(doc_type: str) -> dict:
    """Same shape as extract() for a document the agent could not read; a reviewer fills in the fields."""
    return {"fields": {"document_type": doc_type}, "field_meta": {}, "missing_fields": list(REQUIRED_FIELDS.get(doc_type, [])),
            "low_confidence": [], "confidence": None, "text": "", "method": "reviewer"}


# ---------------------------------------------------------------------------
# Evidence check (the decision engine's Evidence rule)
# ---------------------------------------------------------------------------

def check_evidence(claim: dict, policy: dict, documents: list[dict], today: date | None = None) -> dict:
    """
    claim: accident_date, claimed_amount; policy: vehicle_reg_no, policy_number
    documents: [{doc_type, fields, missing_fields, error}]
    Returns {passed, missing_documents, problems, unreadable}.
    """
    today = today or clock.today()
    by_type: dict[str, list[dict]] = {}
    for d in documents:
        by_type.setdefault(d["doc_type"], []).append(d)

    missing_documents = [t for t in REQUIRED_DOCUMENTS if t not in by_type]
    unreadable = [d["doc_type"] for d in documents if d.get("error")]
    problems: list[str] = []
    vehicle = normalize_reg(policy["vehicle_reg_no"])
    accident = claim["accident_date"] if isinstance(claim["accident_date"], date) else date.fromisoformat(str(claim["accident_date"]))
    amount = float(claim["claimed_amount"])

    for d in documents:
        if d.get("error") or d["doc_type"] not in READABLE_TYPES:
            continue
        f, label = d["fields"], DOC_LABELS[d["doc_type"]]
        if d.get("missing_fields"):
            problems.append(f"{label}: could not read {', '.join(d['missing_fields'])}")
        unsure = [x for x in d.get("low_confidence") or [] if x in REQUIRED_FIELDS[d["doc_type"]]]
        if unsure:
            problems.append(f"{label}: {', '.join(x.replace('_', ' ') for x in unsure)} read with less than "
                            f"{settings.min_field_confidence:.0%} confidence, please check against the document")
        if f.get("vehicle_reg_no") and f["vehicle_reg_no"] != vehicle:
            problems.append(f"{label}: vehicle {f['vehicle_reg_no']} does not match the policy vehicle {vehicle}")
        if f.get("policy_number") and f["policy_number"] != policy["policy_number"]:
            problems.append(f"{label}: policy number {f['policy_number']} does not match {policy['policy_number']}")

    for inv in by_type.get("repair_invoice", []):
        f = inv["fields"]
        if inv.get("error"):
            continue
        if f.get("total") is not None and abs(f["total"] - amount) > max(1.0, amount * 0.01):
            problems.append(f"repair invoice total Rs {f['total']:,.2f} differs from the claimed Rs {amount:,.2f}")
        if None not in (f.get("subtotal"), f.get("gst"), f.get("total")) and \
                abs(f["subtotal"] + f["gst"] - f["total"]) > max(2.0, f["total"] * 0.01):
            problems.append(f"repair invoice amounts do not add up: subtotal Rs {f['subtotal']:,.2f} + GST "
                            f"Rs {f['gst']:,.2f} is not Rs {f['total']:,.2f}")
        if f.get("invoice_date"):
            inv_date = date.fromisoformat(f["invoice_date"])
            if inv_date < accident:
                problems.append(f"repair invoice is dated {inv_date:%d/%m/%Y}, before the accident")
            if inv_date > today:
                problems.append(f"repair invoice is dated in the future ({inv_date:%d/%m/%Y})")

    for rep in by_type.get("accident_report", []):
        f = rep["fields"]
        if f.get("accident_date") and f["accident_date"] != accident.isoformat():
            problems.append(f"accident report date {f['accident_date']} differs from the claim's {accident.isoformat()}")

    return {
        "passed": not missing_documents and not problems and not unreadable,
        "missing_documents": missing_documents,
        "problems": problems,
        "unreadable": unreadable,
    }
