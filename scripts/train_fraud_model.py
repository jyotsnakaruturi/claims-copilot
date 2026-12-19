"""
Trains the XGBoost fraud model on our own synthetic motor claims (scripts/make_fraud_dataset.py).

    backend\\.venv\\Scripts\\python.exe scripts\\train_fraud_model.py

Writes models/fraud_model.joblib (used by the app), models/fraud_metrics.json and docs/evidence/fraud_model.json.

1. Creates the dataset if it is missing, then splits it 60% train / 20% validation / 20% test.
2. Trains XGBoost. Rules we are sure of are built in as monotonic constraints: for example, one more duplicate
   invoice can never lower the score.
3. Uses no class weights, so the output stays a probability; the score is that probability x 100. The validation
   set only decides when to stop training.
4. Reports results on the unseen test set at the review score (30) and the High score (60), checks that the
   probabilities are honest (calibration), and compares with logistic regression and with a model that cannot
   see the documents.

These numbers show the model learned the patterns in OUR synthetic data. They are not a promise about real claims:
before real use it must be checked on real, labelled claims.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, confusion_matrix, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import make_fraud_dataset  # noqa: E402
from app.config import settings  # noqa: E402
from app.fraud.features import DOCUMENT_FEATURES, FEATURES, MONOTONE  # noqa: E402

SEED = 42


def at_score(y, proba, score: float) -> dict:
    tn, fp, fn, tp = confusion_matrix(y, proba * 100 >= score).ravel()
    return {"score": score, "precision": round(tp / max(tp + fp, 1), 4), "recall": round(tp / (tp + fn), 4),
            "genuine_claims_flagged": round(fp / (fp + tn), 4),
            "confusion_matrix": {"true_negative": int(tn), "false_positive": int(fp), "false_negative": int(fn),
                                 "true_positive": int(tp)}}


def evaluate(y, proba) -> dict:
    return {"roc_auc": round(roc_auc_score(y, proba), 4), "pr_auc": round(average_precision_score(y, proba), 4),
            "brier_score": round(brier_score_loss(y, proba), 4),
            "at_review_score": at_score(y, proba, settings.fraud_review_score)}


def fit(X_train, y_train, X_val, y_val, columns: list[int]) -> xgb.XGBClassifier:
    model = xgb.XGBClassifier(
        n_estimators=600, max_depth=4, learning_rate=0.04, subsample=0.85, colsample_bytree=0.8, min_child_weight=4,
        reg_lambda=2.0, monotone_constraints=tuple(MONOTONE[i] for i in columns), eval_metric="logloss",
        early_stopping_rounds=40, tree_method="hist", random_state=SEED, n_jobs=4)
    return model.fit(X_train[:, columns], y_train, eval_set=[(X_val[:, columns], y_val)], verbose=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default=str(make_fraud_dataset.OUT))
    parser.add_argument("--out", default=str(PROJECT_ROOT / "models"))
    args = parser.parse_args()

    if not Path(args.data).exists():
        make_fraud_dataset.write()
    df = pd.read_csv(args.data)
    X, y, pattern = df[FEATURES].to_numpy(dtype=float), df["fraud"].to_numpy(), df["pattern"].fillna("").to_numpy()
    X_tmp, X_test, y_tmp, y_test, _, p_test = train_test_split(X, y, pattern, test_size=0.2, stratify=y, random_state=SEED)
    X_train, X_val, y_train, y_val = train_test_split(X_tmp, y_tmp, test_size=0.25, stratify=y_tmp, random_state=SEED)
    print(f"{len(df):,} claims, {y.mean():.1%} fraudulent. Train {len(X_train):,} | validation {len(X_val):,} | test {len(X_test):,}")

    everything = list(range(len(FEATURES)))
    model = fit(X_train, y_train, X_val, y_val, everything)
    proba = model.predict_proba(X_test)[:, 1]
    high = at_score(y_test, proba, settings.fraud_high_score)

    baseline = make_pipeline(SimpleImputer(), StandardScaler(), LogisticRegression(max_iter=2000)).fit(X_train, y_train)
    no_docs = [i for i, f in enumerate(FEATURES) if f not in DOCUMENT_FEATURES]
    blind = fit(X_train, y_train, X_val, y_val, no_docs)

    bins = np.digitize(proba, [0.05, 0.15, 0.3, 0.6, 0.9])
    calibration = [{"predicted": round(float(proba[bins == b].mean()), 3), "actual": round(float(y_test[bins == b].mean()), 3),
                    "claims": int((bins == b).sum())} for b in sorted(set(bins.tolist()))]
    contribs = model.get_booster().predict(xgb.DMatrix(X_test), pred_contribs=True)[:, :-1]
    importance = dict(sorted(zip(FEATURES, np.abs(contribs).mean(axis=0).astype(float).round(4).tolist()), key=lambda kv: -kv[1]))
    caught = {p: round(float((proba[p_test == p] * 100 >= settings.fraud_review_score).mean()), 3)
              for p in make_fraud_dataset.PATTERNS}

    version = f"motor-xgb-{date.today().isoformat()}"
    report = {
        "version": version,
        "dataset": {"name": Path(args.data).name, "kind": "synthetic, built from this project's claim fields",
                    "rows": len(df), "fraud_rate": round(float(y.mean()), 4)},
        "split": {"train": len(X_train), "validation": len(X_val), "test": len(X_test)},
        "features": FEATURES, "trees": int(model.best_iteration + 1),
        "test": {**evaluate(y_test, proba), "at_high_score": high},
        "fraud_caught_at_review_score_by_pattern": caught,
        "calibration": calibration,
        "baseline_logistic_regression": evaluate(y_test, baseline.predict_proba(X_test)[:, 1]),
        "same_model_without_document_features": evaluate(y_test, blind.predict_proba(X_test[:, no_docs])[:, 1]),
        "feature_importance_mean_abs_shap": importance,
        "limits": "Measured on synthetic claims. Must be validated on real labelled claims before real use.",
    }
    out, evidence = Path(args.out), PROJECT_ROOT / "docs" / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": model, "features": FEATURES, "version": version}, out / "fraud_model.joblib")
    for path in (out / "fraud_metrics.json", evidence / "fraud_model.json"):
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    review = report["test"]["at_review_score"]
    print(f"\nTest set: ROC-AUC {report['test']['roc_auc']:.3f} | PR-AUC {report['test']['pr_auc']:.3f} | {report['trees']} trees")
    for name, m in (("review", review), ("High", high)):
        print(f"  score >= {m['score']:.0f} ({name}): catches {m['recall']:.1%} of fraud, precision {m['precision']:.1%}, "
              f"{m['genuine_claims_flagged']:.1%} of genuine claims flagged")
    for label, key in (("without document features", "same_model_without_document_features"),
                       ("logistic regression", "baseline_logistic_regression")):
        m = report[key]
        print(f"  {label}: ROC-AUC {m['roc_auc']:.3f}, recall at review score {m['at_review_score']['recall']:.1%}")
    print("  caught by pattern:", caught)
    print("  calibration (predicted, actual, claims):", [(c["predicted"], c["actual"], c["claims"]) for c in calibration])
    print("  strongest features:", ", ".join(list(importance)[:8]))
    print(f"\nSaved {out / 'fraud_model.joblib'} ({version})")


if __name__ == "__main__":
    main()
