"""
Document Intelligence Agent: reads claim documents and pulls out the fields the other steps need.

1. Clean (digital) PDFs: read the text layer directly (fast, exact).
2. Scanned PDFs and photos of documents: Tesseract OCR.
3. Regular expressions turn the text into fields (invoice number, vehicle number, total, dates...).
4. Evidence check: required documents present, and the documents agree with the claim and the policy.

No language model is used here: the fields are checked by rules, so the result is repeatable.
"""

from __future__ import annotations

import io
import re
from datetime import date

from .. import clock
from ..config import settings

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

def _ocr_image(image) -> str:
    try:
        import pytesseract
        if settings.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
        return pytesseract.image_to_string(image)
    except ImportError as e:
        raise OcrUnavailable("pytesseract is not installed") from e
    except Exception as e:  # pytesseract.TesseractNotFoundError and friends
        if "tesseract" in type(e).__name__.lower() or "tesseract" in str(e).lower():
            raise OcrUnavailable(str(e)) from e
        raise


def read_text(data: bytes, content_type: str | None, file_name: str = "") -> tuple[str, str]:
    """Returns (text, method) where method is 'pdf_text' or 'ocr'."""
    is_pdf = (content_type or "").endswith("pdf") or file_name.lower().endswith(".pdf") or data[:4] == b"%PDF"
    if is_pdf:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        try:
            pages = [pdf[i] for i in range(len(pdf))]
            text = "\n".join(p.get_textpage().get_text_range() for p in pages)
            if len(re.sub(r"\s", "", text)) >= 40:
                return text, "pdf_text"
            # No text layer: a scan. Render each page at 200 dpi and OCR it.
            images = [p.render(scale=200 / 72).to_pil() for p in pages[:5]]
        finally:
            pdf.close()
        return "\n".join(_ocr_image(img) for img in images), "ocr"

    from PIL import Image
    return _ocr_image(Image.open(io.BytesIO(data))), "ocr"


# ---------------------------------------------------------------------------
# Field parsing
# ---------------------------------------------------------------------------

AMOUNT = r"([0-9][0-9,]*(?:\.\d{1,2})?)"
DATE = r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})"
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


def _find(pattern: str, text: str, flags: int = re.IGNORECASE) -> str | None:
    match = re.search(pattern, text, flags)
    return match.group(1).strip() if match else None


def _line_items(text: str) -> list[dict]:
    items = []
    for line in text.splitlines():
        m = re.match(r"^\s*\d{1,2}\s+(.+?)\s+(Part|Labour|Labor)\s+" + AMOUNT + r"\s*$", line.strip(), re.IGNORECASE)
        if m:
            items.append({"description": m.group(1).strip(), "type": m.group(2).title(), "amount": to_amount(m.group(3))})
    return items


def _bill_fields(text: str) -> dict:
    return {
        "garage_name": text.strip().splitlines()[0].strip() if text.strip() else None,
        "vehicle_reg_no": normalize_reg(_find(r"Vehicle\s*(?:No|Number|Reg(?:istration)?\.?\s*No)\.?\s*:?\s*" + REG, text)),
        "policy_number": _find(r"Policy\s*(?:No|Number)\.?\s*:?\s*([A-Z]{2,5}-\d{4}-\d{4,8})", text),
        "customer_name": _find(r"Customer\s*(?:Name)?\s*:\s*([A-Za-z .]+?)(?:\s{2,}|\s+Vehicle|\n|$)", text),
        "line_items": _line_items(text),
        "subtotal": to_amount(_find(r"Sub\s*-?\s*total[^0-9\n]{0,12}" + AMOUNT, text)),
        "gst": to_amount(_find(r"GST\s*@?\s*\d{1,2}\s*%[^0-9\n]{0,5}" + AMOUNT, text)),
        "total": to_amount(_find(r"\b(?:grand\s+)?total\b(?:\s*\(Rs\.?\))?[^0-9\n]{0,8}" + AMOUNT, text)),
    }


def parse_fields(doc_type: str, text: str) -> dict:
    if doc_type == "repair_invoice":
        return {
            "invoice_number": _find(r"Invoice\s*(?:No|Number)\.?\s*[:#]?\s*([A-Z0-9][A-Z0-9/\-]{3,})", text),
            "invoice_date": to_date(_find(r"Invoice\s*Date\s*:?\s*" + DATE, text)),
            **_bill_fields(text),
        }
    if doc_type == "repair_estimate":
        return {
            "estimate_number": _find(r"Estimate\s*(?:No|Number)\.?\s*[:#]?\s*([A-Z0-9][A-Z0-9/\-]{3,})", text),
            "estimate_date": to_date(_find(r"Estimate\s*Date\s*:?\s*" + DATE, text)),
            **_bill_fields(text),
        }
    if doc_type == "accident_report":
        fault_text = (_find(r"Who\s+was\s+at\s+fault\s*:\s*(.+)", text) or "").lower()
        fault = ("Policy Holder" if ("insured" in fault_text or "policy holder" in fault_text)
                 else "Third Party" if ("third party" in fault_text or "other party" in fault_text) else None)
        police = _find(r"Police\s+report\s+filed\s*:\s*(Yes|No)", text)
        witness = _find(r"Witness\s+present\s*:\s*(Yes|No)", text)
        return {
            "policy_number": _find(r"Policy\s*(?:No|number)\.?\s*:?\s*([A-Z]{2,5}-\d{4}-\d{4,8})", text),
            "vehicle_reg_no": normalize_reg(_find(r"Vehicle\s+registration\s+no\.?\s*:\s*" + REG, text)),
            "accident_date": to_date(_find(r"Date\s+of\s+accident\s*:\s*" + DATE, text)),
            "accident_time": _find(r"Time\s+of\s+accident\s*:\s*(\d{1,2}:\d{2})", text),
            "location": _find(r"Place\s+of\s+accident\s*:\s*(.+)", text),
            "fault": fault,
            "police_report_filed": None if police is None else police.lower() == "yes",
            "fir_number": _find(r"FIR\s*No\.?\s*([\w/]+)", text),
            "witness_present": None if witness is None else witness.lower() == "yes",
        }
    return {}


def extract(doc_type: str, data: bytes, content_type: str | None, file_name: str = "") -> dict:
    """Reads one document. Returns fields, missing fields, confidence and the raw text."""
    if doc_type not in READABLE_TYPES:
        return {"fields": {"document_type": doc_type}, "missing_fields": [], "confidence": None,
                "text": "", "method": "skipped"}
    text, method = read_text(data, content_type, file_name)
    fields = {"document_type": doc_type, **parse_fields(doc_type, text)}
    required = REQUIRED_FIELDS[doc_type]
    missing = [f for f in required if fields.get(f) in (None, "", [])]
    confidence = round((len(required) - len(missing)) / len(required) * (0.9 if method == "ocr" else 1.0), 2)
    return {"fields": fields, "missing_fields": missing, "confidence": confidence, "text": text[:20000],
            "method": method}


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
