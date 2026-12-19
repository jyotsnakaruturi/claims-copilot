# Fraud model

Every claim gets a score from 0 to 100 and a level. The score is the probability that XGBoost predicts, times 100. No value is random or fixed.

| Score | Level | What happens |
|---|---|---|
| below 30 | Low | the fraud rule passes |
| 30 to below 60 | Medium | a person reviews the claim |
| 60 or more | High | a manager reviews the claim |
| no score yet | - | a person reviews the claim, and the score is added as soon as the model can be reached |

The limits are `FRAUD_REVIEW_SCORE` and `FRAUD_HIGH_SCORE` in `.env`. The model never rejects a claim.

## Why the first dataset was replaced

The first model was trained on the Kaggle file "Vehicle Claim Fraud Detection" (`fraud_oracle.csv`, 15,420 claims from the USA, 1994 to 1996). It did not fit this project:

- It has no amounts in rupees, no invoices, no estimates, and no check for repeated invoices or files. None of the 14 features used came from what a customer uploads.
- It used age, and features that only exist in that file. A missing date of birth meant no score at all.
- On its own test set it flagged 942 of 2,899 genuine claims, and 14% of the flagged claims were fraud.

## Why some claims had no score

1. Past claims created by the demo data were never sent to the model.
2. Claims that waited for documents stopped before the fraud step.
3. A missing date of birth stopped the scoring.
4. One demo scenario switches the fraud service off on purpose, and nothing scored the claim later.

Now the score is calculated for every claim, also while documents are missing (it is calculated again when they arrive). Unknown values stay "unknown", which XGBoost can handle. A background task scores claims that were missed.

## The dataset

`scripts/make_fraud_dataset.py` makes 12,000 motor claims in the form this project uses: policy, claim form, the fields read from the invoice, estimate and accident report, and earlier claims. About 12% are fraud, in five patterns:

| Pattern | Example |
|---|---|
| Staged accident | soon after the policy started, at night, no witness |
| Changed invoice | amounts that do not add up, much more than the estimate |
| Claimed twice | the same invoice, file or accident in another claim |
| Other papers | a different vehicle or policy number in a document |
| Repeat claimant | many claims, the same garage |

The two groups overlap on purpose: about 1 in 8 fraud claims shows no sign, and genuine claims also have typing mistakes, missing estimates, unreadable invoices and late invoices. With perfectly separated data the results would look excellent and mean nothing.

## From document to score

1. The Document agent reads the invoice, estimate and accident report, with a confidence for each value.
2. `backend/app/fraud/collect.py` puts together the claim form, the policy, the current version of each document (with a reviewer's corrections) and the earlier claims of the same insurer.
3. `build_features()` in `backend/app/fraud/features.py` makes 27 numbers from them. **Training and scoring use this same function**, and the model refuses to score if the list of features differs.
4. XGBoost gives the probability, and the main reasons that a reviewer sees.

12 of the 27 features need an uploaded document, for example: invoice number already used, invoice compared with the claimed amount and the estimate, amounts that do not add up, invoice dated before the accident, a different vehicle or policy number between documents, and answers that differ between the accident report and the claim form.

Not used: name, sex, marital status, age, phone and address. They describe who a customer is, not what happened.

An earlier claim counts as suspicious only if something was found (a possible or confirmed duplicate, or a rejection for fraud). A high score alone does not count. Otherwise one wrong score would raise the score of every later claim of that customer.

## Results

The test used 2,400 synthetic claims that the model had not seen.

| Measure | XGBoost | Logistic regression | XGBoost without documents |
|---|---|---|---|
| ROC-AUC | 0.907 | 0.880 | 0.660 |
| PR-AUC | 0.787 | 0.720 | 0.409 |
| Fraud found at score 30 | 68% | 62% | 32% |
| Flagged claims that are fraud | 75% | 70% | 58% |
| Genuine claims flagged | 3.1% | 3.6% | 3.3% |

At a score of 60 or more, 90% of the flagged claims are fraud. The last column shows how much the documents matter. All figures, also for calibration, are in [evidence/fraud_model.json](evidence/fraud_model.json).

**These numbers do not show how well the model finds real fraud.** They show that it learned the patterns in the synthetic data. Before real use it needs real claims with known outcomes: measure it on them, then train it again.

## Train it again

```
backend\.venv\Scripts\python.exe scripts\make_fraud_dataset.py
backend\.venv\Scripts\python.exe scripts\train_fraud_model.py
```

With real data, write the claims in the form that `build_features()` reads. Then restart the fraud service, or the API if no separate service is used.
