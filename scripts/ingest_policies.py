"""
Policy wording PDFs -> clauses -> embeddings -> policy_chunks (for the Policy Verification Agent).

Run from the project folder (after make_policy_wording.py, or after adding real wording PDFs):
    backend\\.venv\\Scripts\\python.exe scripts\\ingest_policies.py

Which policy type a PDF belongs to comes from its file name:
    *package* or *comprehensive*  -> comprehensive
    *own_damage* or *own-damage*  -> own_damage
    *liability* or *third_party*  -> third_party
    anything else                 -> all (searched for every policy type)

Clauses are found by their numbers ("1.7 Exclusion: ..."). PDFs without numbered clauses are split
into paragraphs of about 800 characters instead. Re-running replaces the chunks of each PDF.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.db import connect  # noqa: E402
from app.embeddings import embed, to_pgvector  # noqa: E402

POLICY_DIR = PROJECT_ROOT / "data" / "policies"
CLAUSE = re.compile(r"^([A-Z]\.\d+|\d+\.\d+(?:\.\d+)?)\s+([A-Z].*)$")  # "1.7 Exclusion: ...", "C.2 Documents ..."
SECTION = re.compile(r"^(Section\s+\d+:.*|Period of insurance.*|General exceptions|Claims|Add-on covers.*)$", re.IGNORECASE)


def policy_type_for(name: str) -> str:
    n = name.lower()
    if "package" in n or "comprehensive" in n:
        return "comprehensive"
    if "own_damage" in n or "own-damage" in n or "own damage" in n:
        return "own_damage"
    if "liability" in n or "third_party" in n or "third-party" in n:
        return "third_party"
    return "all"


def page_texts(path: Path) -> list[str]:
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [pdf[i].get_textpage().get_text_range() for i in range(len(pdf))]
    finally:
        pdf.close()


def chunk_pdf(path: Path) -> list[dict]:
    chunks: list[dict] = []
    section = None
    current = None
    for page_no, text in enumerate(page_texts(path), 1):
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("Sample wording written") or line.startswith("Claims Copilot Demo"):
                continue
            if SECTION.match(line):
                section = line
                current = None
                continue
            m = CLAUSE.match(line)
            if m and len(m.group(2)) < 80:  # a clause heading like "1.7 Exclusion: engine damage from water"
                current = {"section": section, "clause_no": m.group(1), "page": page_no, "text": m.group(2) + ". "}
                chunks.append(current)
            elif current is not None:
                current["text"] += line + " "
    if chunks:
        return [{**c, "text": c["text"].strip()} for c in chunks]

    # No numbered clauses: paragraphs of ~800 characters
    for page_no, text in enumerate(page_texts(path), 1):
        buf = ""
        for para in re.split(r"\n\s*\n", text):
            buf += para.strip() + " "
            if len(buf) > 800:
                chunks.append({"section": None, "clause_no": None, "page": page_no, "text": buf.strip()})
                buf = ""
        if buf.strip():
            chunks.append({"section": None, "clause_no": None, "page": page_no, "text": buf.strip()})
    return chunks


def ingest(pdfs: list[Path] | None = None, verbose: bool = True) -> int:
    """Chunks, embeds and stores every policy PDF. Returns the number of clauses stored."""
    pdfs = pdfs if pdfs is not None else sorted(POLICY_DIR.glob("*.pdf"))
    total = 0
    with connect() as conn:
        for path in pdfs:
            chunks = chunk_pdf(path)
            ptype = policy_type_for(path.name)
            # Embed "section + clause" so the heading's meaning helps the search
            vectors = embed([f"{c['section'] or ''} {c['clause_no'] or ''} {c['text']}" for c in chunks])
            conn.execute("DELETE FROM policy_chunks WHERE document_name = %s", (path.name,))
            for c, v in zip(chunks, vectors):
                conn.execute(
                    "INSERT INTO policy_chunks (policy_type, document_name, section, clause_no, page, text, embedding) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s::vector)",
                    (ptype, path.name, c["section"], c["clause_no"], c["page"], c["text"], to_pgvector(v)))
            total += len(chunks)
            if verbose:
                print(f"{path.name}: {len(chunks)} clauses ({ptype})")
    return total


def main():
    if not list(POLICY_DIR.glob("*.pdf")):
        sys.exit("No PDFs in data/policies. Run scripts/make_policy_wording.py first, or add wording PDFs there.")
    print(f"Stored {ingest()} clauses in policy_chunks.")


if __name__ == "__main__":
    main()
