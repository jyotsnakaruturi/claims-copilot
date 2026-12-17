"""
Fraud Detection Agent: scores the claim with the XGBoost model (app/fraud) and explains the score.

A fraud score is a reason to investigate, never proof of fraud and never a rejection.
If the model is missing or FRAUD_SERVICE_ENABLED=false, this raises FraudUnavailable and the
decision engine sends the claim to review (fail safe).
"""

from __future__ import annotations

from .. import clock
from ..config import settings


class FraudUnavailable(RuntimeError):
    pass


FEATURE_LABELS = {
    "Days_Policy_Accident": "days from policy start to accident",
    "Days_Policy_Claim": "days from policy start to claim",
    "PastNumberOfClaims": "number of past claims",
    "AgeOfVehicle": "vehicle age",
    "AgeOfPolicyHolder": "policyholder age",
    "BasePolicy": "policy type",
    "VehicleCategory": "vehicle category",
    "VehiclePrice": "vehicle value",
    "Deductible": "deductible",
    "AccidentArea": "accident area",
    "Fault": "who was at fault",
    "PoliceReportFiled": "police report filed",
    "WitnessPresent": "witness present",
    "AddressChange_Claim": "recent address change",
}


def score(claim: dict, policy: dict, customer: dict, past_claims: int) -> dict:
    if not settings.fraud_service_enabled:
        raise FraudUnavailable("Fraud scoring is switched off (FRAUD_SERVICE_ENABLED=false)")
    try:
        from ..fraud.features import claim_to_features
        from ..fraud.model import score_claim
    except ImportError as e:
        raise FraudUnavailable(f"Fraud model packages missing: {e}") from e

    if customer.get("date_of_birth") is None:
        raise FraudUnavailable("Customer date of birth is missing, so the score cannot be computed")
    claim_date = clock.local_date(claim["created_at"]) if hasattr(claim["created_at"], "date") else clock.today()
    features = claim_to_features(
        policy_start=policy["start_date"], accident_date=claim["accident_date"], claim_date=claim_date,
        past_claims=past_claims, vehicle_year=policy["vehicle_year"] or claim["accident_date"].year,
        holder_birth_date=customer["date_of_birth"], policy_type=policy["policy_type"],
        vehicle_category=policy["vehicle_category"] or "Sedan", insured_value_inr=float(policy["sum_insured"]),
        deductible_inr=float(policy["deductible"]), accident_area=claim["accident_area"] or "Urban",
        fault=claim["fault"] or "Policy Holder", police_report_filed=claim["police_report_filed"],
        witness_present=claim["witness_present"], address_changed_on=customer.get("address_changed_at"))
    try:
        result = score_claim(features)
    except FileNotFoundError as e:
        raise FraudUnavailable(str(e)) from e

    threshold = settings.fraud_risk_threshold
    level = "High" if result["score"] >= threshold else "Medium" if result["score"] >= threshold / 2 else "Low"
    return {
        "score": result["score"],
        "risk_level": level,
        "threshold": threshold,
        "model_version": result["model_version"],
        "indicators": [{**i, "label": FEATURE_LABELS.get(i["feature"], i["feature"])} for i in result["indicators"]],
        "features": features,
    }
