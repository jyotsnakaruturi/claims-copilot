"""
Policy wording PDFs -> clauses -> embeddings -> policy_chunks (for the Policy Verification Agent).

Run from the project folder (after make_policy_wording.py, or after adding real wording PDFs):
    backend\\.venv\\Scripts\\python.exe scripts\\ingest_policies.py

data/policies/manifest.json says which policy type, version and validity dates each PDF has (and, for an
endorsement, its code). The Policy agent uses only documents valid on the loss date. Example entry:
    "package_policy.pdf": {"title": "...", "policy_type": "comprehensive", "version": "2.0",
                           "effective_from": "2026-01-01", "effective_to": null}
Optional: "kind": "endorsement" with "endorsement_code", and "insurer" (a tenant code) for wording of one insurer only.

A PDF without an entry is version 1.0, valid for every loss date, and its policy type comes from the file name:
    *package* or *comprehensive*  -> comprehensive
    *own_damage* or *own-damage*  -> own_damage
    *liability* or *third_party*  -> third_party
    anything else                 -> all (searched for every policy type)

Clauses are found by their numbers ("1.7 Exclusion: ..."). PDFs without numbered clauses are split
into paragraphs of about 800 characters instead. Re-running replaces the chunks of each PDF.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app import migrate  # noqa: E402
from app.db import connect  # noqa: E402
from app.embeddings import embed, to_pgvector  # noqa: E402

POLICY_DIR = PROJECT_ROOT / "data" / "policies"
CLAUSE = re.compile(r"^([A-Z]\.\d+|\d+\.\d+(?:\.\d+)?)\s+([A-Z].*)$")  # "1.7 Exclusion: ...", "C.2 Documents ..."
SECTION = re.compile(r"^(Section\s+\d+:.*|Endorsement\s+[A-Z-]+:.*|Period of insurance.*|General exceptions|Claims|Add-on covers.*)$", re.IGNORECASE)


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


def register(conn, path: Path, info: dict) -> int:
    """Saves the document with its version and dates; returns its id."""
    tenant = None
    if info.get("insurer"):
        tenant = conn.execute("SELECT id FROM tenants WHERE code = %s", (info["insurer"],)).fetchone()
        if not tenant:
            sys.exit(f"{path.name}: unknown insurer code {info['insurer']!r} in manifest.json")
    return conn.execute(
        "INSERT INTO policy_documents (document_name, policy_type, title, kind, endorsement_code, version, effective_from, "
        "effective_to, tenant_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (document_name) DO UPDATE SET "
        "policy_type = EXCLUDED.policy_type, title = EXCLUDED.title, kind = EXCLUDED.kind, endorsement_code = EXCLUDED.endorsement_code, "
        "version = EXCLUDED.version, effective_from = EXCLUDED.effective_from, effective_to = EXCLUDED.effective_to, "
        "tenant_id = EXCLUDED.tenant_id RETURNING id",
        (path.name, info.get("policy_type") or policy_type_for(path.name), info.get("title"), info.get("kind", "wording"),
         info.get("endorsement_code"), info.get("version", "1.0"), info.get("effective_from"), info.get("effective_to"),
         tenant and tenant["id"])).fetchone()["id"]


def ingest(pdfs: list[Path] | None = None, verbose: bool = True) -> int:
    """Chunks, embeds and stores every policy PDF. Returns the number of clauses stored."""
    migrate.run()
    pdfs = pdfs if pdfs is not None else sorted(POLICY_DIR.glob("*.pdf"))
    manifest_file = POLICY_DIR / "manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {}
    total = 0
    with connect() as conn:
        for path in pdfs:
            chunks = chunk_pdf(path)
            info = manifest.get(path.name, {})
            ptype = info.get("policy_type") or policy_type_for(path.name)
            document_id = register(conn, path, info)
            # Embed "section + clause" so the heading's meaning helps the search
            vectors = embed([f"{c['section'] or ''} {c['clause_no'] or ''} {c['text']}" for c in chunks])
            conn.execute("DELETE FROM policy_chunks WHERE document_name = %s", (path.name,))
            for c, v in zip(chunks, vectors):
                conn.execute(
                    "INSERT INTO policy_chunks (policy_type, document_name, section, clause_no, page, text, embedding, policy_document_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    (ptype, path.name, c["section"], c["clause_no"], c["page"], c["text"], to_pgvector(v), document_id))
            total += len(chunks)
            if verbose:
                print(f"{path.name}: {len(chunks)} clauses ({ptype}, version {info.get('version', '1.0')})")
    return total


def main():
    if not list(POLICY_DIR.glob("*.pdf")):
        sys.exit("No PDFs in data/policies. Run scripts/make_policy_wording.py first, or add wording PDFs there.")
    print(f"Stored {ingest()} clauses in policy_chunks.")


if __name__ == "__main__":
    main()
