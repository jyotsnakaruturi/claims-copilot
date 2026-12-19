"""
Writes sample motor policy wordings as PDFs for the Policy Verification Agent (RAG).

These are ORIGINAL, simplified wordings for a fictional insurer ("Claims Copilot Demo Insurance"),
written for this project so the RAG pipeline has something to search. They follow the usual
structure of Indian private car policies but are not any insurer's real wording.
Real policy wording PDFs can be added to data/policies/ later; ingest_policies.py reads them too.

Run from the project folder:
    backend\\.venv\\Scripts\\python.exe scripts\\make_policy_wording.py

Writes data/policies/package_policy_2025.pdf       (comprehensive, version 1.0: losses up to 31/12/2025)
       data/policies/package_policy.pdf            (comprehensive, version 2.0: losses from 01/01/2026)
       data/policies/standalone_own_damage_policy.pdf (own_damage)
       data/policies/liability_only_policy.pdf     (third_party)
       data/policies/engine_protection_endorsement.pdf (endorsement ENG-PROTECT)
       data/policies/manifest.json                 (type, version and validity dates of each file)
"""

from __future__ import annotations

import json
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

OUT = Path(__file__).resolve().parents[1] / "data" / "policies"
INSURER = "Claims Copilot Demo Insurance"
NOTE = "Sample wording written for the Motor Claims Copilot project. Not a real insurance policy."

PERIOD = ("A", "Period of insurance and scope", [
    ("A.1", "Period of insurance", "This policy covers only events that happen during the period of insurance shown "
     "in the schedule. There is no cover for any accident, loss or damage that happens before the start date or after "
     "the end date. If the policy is not renewed by the end date it lapses, and no cover applies until a new policy "
     "starts."),
    ("A.2", "Geographical area", "Cover applies to events in India only."),
    ("A.3", "Insured vehicle", "Cover applies only to the vehicle whose registration number is shown in the schedule."),
])

OWN_DAMAGE = ("1", "Section 1: Loss of or damage to the insured vehicle (own damage)", [
    ("1.1", "What is covered", "We will pay for loss of or damage to the insured vehicle and its accessories caused by "
     "an accident by external means, fire, explosion, self-ignition or lightning, burglary, house-breaking or theft, "
     "riot and strike, malicious act, earthquake, flood, inundation, storm, cyclone, hailstorm or landslide, and while "
     "the vehicle is carried by road, rail, inland waterway, lift or air."),
    ("1.2", "How we settle", "We may repair the vehicle, replace damaged parts, or pay the cost of repair in cash. "
     "Repairs should be done at a garage that provides an itemised estimate before work starts and a final tax "
     "invoice after the repair."),
    ("1.3", "Depreciation on parts", "When parts are replaced we deduct depreciation: 50 percent on rubber, nylon and "
     "plastic parts, tyres and batteries; 30 percent on fibre glass parts; nil on glass. Metal parts are depreciated by "
     "the age of the vehicle: nil up to 6 months, 5 percent up to 1 year, 10 percent up to 2 years, 15 percent up to "
     "3 years, 25 percent up to 4 years, 35 percent up to 5 years and 40 percent above 5 years. Labour charges are "
     "paid without depreciation."),
    ("1.4", "Compulsory deductible", "For every claim under this section the insured bears the deductible shown in the "
     "schedule (Rs. 1,000 for cars up to 1500 cc and Rs. 2,000 above 1500 cc, plus any voluntary deductible chosen). "
     "We pay the approved loss minus the deductible."),
    ("1.5", "Most we will pay", "The most we will pay in the period of insurance is the insured declared value (IDV) "
     "shown in the schedule. Each payment reduces the amount remaining for later claims in the same period."),
    ("1.6", "Exclusion: wear and tear and breakdown", "We will not pay for consequential loss, depreciation, wear and "
     "tear, or mechanical or electrical breakdown, failure or breakage. Replacing worn parts such as clutch plates, "
     "brake pads, belts and bulbs is routine maintenance and is not covered."),
    ("1.7", "Exclusion: engine damage from water", "We will not pay for damage to the engine caused by water entering "
     "it (hydrostatic lock), including when the vehicle is driven through or started in flood water, because this is "
     "consequential loss. This exclusion does not apply if the Engine Protection add-on is shown in the schedule."),
    ("1.8", "Exclusion: tyres", "We will not pay for damage to tyres and tubes unless the vehicle is damaged at the "
     "same time. Our liability for tyres is then limited to 50 percent of the replacement cost."),
    ("1.9", "Exclusion: alcohol and drugs", "We will not pay for any loss or damage while the vehicle is driven by a "
     "person under the influence of alcohol or drugs."),
    ("1.10", "Exclusion: driver without a licence", "We will not pay for any loss or damage while the vehicle is driven "
     "by a person who does not hold a valid driving licence for that class of vehicle."),
])

LIABILITY = ("2", "Section 2: Liability to third parties", [
    ("2.1", "Death or bodily injury", "We will cover the insured's legal liability for death of or bodily injury to any "
     "person caused by or arising out of the use of the insured vehicle, as required by the Motor Vehicles Act."),
    ("2.2", "Damage to third party property", "We will cover the insured's legal liability for damage to property of "
     "other people caused by the insured vehicle, up to Rs. 7,50,000 for any one accident."),
    ("2.3", "Exclusion: own vehicle", "This section does not cover loss of or damage to the insured vehicle itself or "
     "to property belonging to the insured."),
])

GENERAL = ("G", "General exceptions", [
    ("G.1", "Limitations as to use", "There is no cover while the vehicle is used for hire or reward, racing, "
     "pace-making, speed testing or reliability trials, unless the schedule allows it."),
    ("G.2", "War and nuclear risks", "There is no cover for loss caused by war, invasion, civil war, mutiny, or "
     "nuclear weapons or radioactive contamination."),
    ("G.3", "Contractual liability", "There is no cover for liability the insured accepts under a contract that would "
     "not exist otherwise."),
])

CLAIMS = ("C", "Claims", [
    ("C.1", "Telling us", "Tell us about any accident as soon as possible and within 7 days. Do not authorise repairs "
     "beyond what is needed to make the vehicle safe before we have seen the estimate."),
    ("C.2", "Documents we need", "A completed claim form or accident report, the garage's itemised repair estimate, "
     "the final repair tax invoice, and photographs of the damage. A police report (FIR) is needed for theft, "
     "burglary, injury or death of any person, or damage to third party property."),
    ("C.3", "Fast-track settlement", "Claims of Rs. 20,000 or less with complete and consistent documents, a policy "
     "in force on the date of accident and no adverse findings may be settled without a surveyor. All other claims "
     "are reviewed by an authorised claims officer."),
    ("C.4", "Payment", "We pay the registered insured, or the garage with the insured's consent. A claim is paid only "
     "once; the same loss or the same invoice cannot be claimed again."),
    ("C.5", "Fraud", "If any claim is fraudulent, or supported by a false document or statement, all benefits under "
     "the claim are forfeited."),
])

ADDONS = ("D", "Add-on covers (apply only if shown in the schedule)", [
    ("D.1", "Zero depreciation", "Depreciation under clause 1.3 is not deducted, for up to two claims in the period "
     "of insurance."),
    ("D.2", "Engine Protection", "Covers engine damage from water ingress or oil leakage, which clause 1.7 otherwise "
     "excludes."),
])

ENGINE_PROTECTION = ("E", "Endorsement ENG-PROTECT: Engine Protection", [
    ("E.1", "Cover added", "In return for an additional premium, exclusion 1.7 of Section 1 (engine damage from water) does "
     "not apply. We will pay for damage to the engine, gearbox or differential caused by water entering it, or by leakage "
     "of lubricating oil after an accident."),
    ("E.2", "When this endorsement applies", "This endorsement applies only to losses that happen on or after the date the "
     "endorsement starts and while the policy is in force. It does not apply to losses before that date."),
    ("E.3", "Conditions", "There is no cover if the insured tries to start or drive the vehicle after it has stalled in "
     "water and this makes the damage worse."),
])


def edition_2025(section: tuple) -> tuple:
    """The older wording (version 1.0): clauses 1.4, 1.8 and C.3 were different."""
    changed = {
        "1.4": "For every claim under this section the insured bears the deductible shown in the schedule (Rs. 500 for cars "
               "up to 1500 cc and Rs. 1,000 above 1500 cc, plus any voluntary deductible chosen). We pay the approved loss "
               "minus the deductible.",
        "1.8": "We will not pay for damage to tyres and tubes in any event.",
        "C.3": "Claims of Rs. 10,000 or less with complete and consistent documents, a policy in force on the date of accident "
               "and no adverse findings may be settled without a surveyor. All other claims are reviewed by an authorised "
               "claims officer.",
    }
    letter, heading, clauses = section
    return letter, heading, [(no, name, changed.get(no, text)) for no, name, text in clauses]


# file -> (title, sections, what the Policy agent needs to know about it)
PACKAGE = [PERIOD, OWN_DAMAGE, LIABILITY, GENERAL, CLAIMS, ADDONS]
POLICIES = {
    "package_policy_2025.pdf": ("Private Car Package Policy", [edition_2025(s) for s in PACKAGE],
                                {"policy_type": "comprehensive", "version": "1.0", "effective_from": None, "effective_to": "2025-12-31"}),
    "package_policy.pdf": ("Private Car Package Policy", PACKAGE,
                           {"policy_type": "comprehensive", "version": "2.0", "effective_from": "2026-01-01", "effective_to": None}),
    "standalone_own_damage_policy.pdf": ("Private Car Standalone Own Damage Policy", [PERIOD, OWN_DAMAGE, GENERAL, CLAIMS, ADDONS],
                                         {"policy_type": "own_damage", "version": "1.0"}),
    "liability_only_policy.pdf": ("Private Car Liability Only Policy", [PERIOD, LIABILITY, GENERAL, CLAIMS],
                                  {"policy_type": "third_party", "version": "1.0"}),
    "engine_protection_endorsement.pdf": ("Endorsement: Engine Protection", [ENGINE_PROTECTION],
                                          {"policy_type": "all", "version": "1.0", "kind": "endorsement",
                                           "endorsement_code": "ENG-PROTECT"}),
}


def validity(info: dict) -> str:
    if info.get("effective_from"):
        return f"for losses from {info['effective_from']}"
    return f"for losses up to {info['effective_to']}" if info.get("effective_to") else "for all loss dates"


class WordingPDF(FPDF):
    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", "I", 7)
        self.set_text_color(120)
        self.cell(0, 5, f"{NOTE}  Page {self.page_no()}", align="C")


def write_policy(file_name: str, title: str, info: dict, sections: list) -> None:
    pdf = WordingPDF(format="A4")
    pdf.set_margins(18, 18, 18)
    pdf.set_auto_page_break(True, 20)
    pdf.set_title(title)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, INSURER, align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, title, align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(0, 6, f"Policy type: {info['policy_type']}  |  Version {info['version']}, {validity(info)}", align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(4)
    for _, heading, clauses in sections:
        pdf.set_font("Helvetica", "B", 12)
        pdf.multi_cell(0, 7, heading, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1)
        for number, name, text in clauses:
            pdf.set_font("Helvetica", "B", 10)
            pdf.multi_cell(0, 5.5, f"{number} {name}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 10)
            pdf.multi_cell(0, 5.5, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.ln(2)
        pdf.ln(2)
    OUT.mkdir(parents=True, exist_ok=True)
    pdf.output(str(OUT / file_name))


def main():
    for file_name, (title, sections, info) in POLICIES.items():
        write_policy(file_name, title, info, sections)
        print(f"Wrote data/policies/{file_name} ({info['policy_type']}, version {info['version']}, {validity(info)})")
    manifest = {name: {"title": title, **info} for name, (title, _, info) in POLICIES.items()}
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
