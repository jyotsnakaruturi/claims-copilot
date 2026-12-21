# Test evidence

Made by `scripts/make_evidence.py` from recorded results. Last test run: 21 Dec 2026, 16:12; code version 670afb4, with uncommitted changes.

**144 tests passed, 0 failed, 0 skipped.** All data is synthetic.

## Results by requirement

| Requirement | Tests passed | Result |
|---|---|---|
| Main claim workflows (8 scenarios, approve, reject, late documents) | 16 of 16 | Pass |
| Tenant and customer separation, sign-in, access rights | 18 of 18 | Pass |
| Customers and policies: only an admin adds them, safe dates, own password | 34 of 34 | Pass |
| Fraud score 0 to 100 for every claim | 5 of 5 | Pass |
| Document reading, source, confidence, corrections | 22 of 22 | Pass |
| File checks, versions, double submission | 5 of 5 | Pass |
| Assignment, transfer, bulk move | 3 of 3 | Pass |
| Duplicate investigation | 3 of 3 | Pass |
| Payment recovery and replay | 11 of 11 | Pass |
| Policy version and endorsements on the loss date | 3 of 3 | Pass |
| Document requests, disputes, reopening | 5 of 5 | Pass |
| SLA, masked CSV export, audit history, reports | 5 of 5 | Pass |
| Background jobs: retries, lost jobs, missing checks | 5 of 5 | Pass |

## AI accuracy

### Reading documents (OCR)

16 invoices and 16 accident reports per kind, with known true values (measured 2026-12-19). A value below 0.90 confidence, or not found, goes to a person.

| Kind | Values | Read correctly | Not found (asks a person) | Wrong and flagged | Wrong, not flagged |
|---|---|---|---|---|---|
| digital PDF | 208 | 208 (100.0%) | 0 | 0 | 0 |
| scan | 208 | 207 (99.5%) | 0 | 1 | 0 |
| poor scan | 208 | 172 (82.7%) | 22 | 13 | 1 |

### Fraud model (XGBoost)

Model `motor-xgb-2026-12-19`, tested on 2,400 synthetic claims it had not seen. These numbers show that the model learned the patterns in the synthetic data; they do not show how it would do on real claims. Details: [FRAUD_MODEL.md](FRAUD_MODEL.md).

| Measure | Result |
|---|---|
| ROC-AUC / PR-AUC | 0.907 / 0.787 |
| Score 30 or more (goes to review) | 68% of fraud found, 75% of the flagged claims are fraud, 3.1% of genuine claims flagged |
| Score 60 or more (High) | 55% of fraud found, 90% of the flagged claims are fraud |
| Without the document features | ROC-AUC 0.660 |

### Policy search

14 questions with a known right clause and version: right clause first 10 times, among the first four 13 times; only wording valid on the loss date was used 14 of 14 times (model `sentence-transformers/all-MiniLM-L6-v2`, measured 2026-12-19).

- Not among the first four: "What is the most you will pay for one claim?" (comprehensive, loss 2026-06-01, expected 1.5 v2.0)

### Claim summaries (fine-tuned Qwen)

From the Colab run of 18 Dec 2026 (T4 GPU), with the training files before the fraud score changed to 0 to 100. The GGUF file was made, but its test failed and it was not saved, so the notebook has to run again.

| Stage | Valid JSON | Same number of problems as the reference |
|---|---|---|
| before training | 0/20 | 0/20 |
| after training | 20/20 | 20/20 |

## Speed and payment replay

10 requests at the same time (measured 2026-12-19). Development laptop (8 GB memory, shared with the other containers), API, fraud and payment services in separate containers. An earlier run, while the laptop was short of memory, was much slower: half of the reports requests took more than 2.3 s.

| Page | Requests | Errors | Half are faster than | 95% are faster than | Per second |
|---|---|---|---|---|---|
| Customer: own claims | 120 | 0 | 155 ms | 206 ms | 65 |
| Customer: one claim | 120 | 0 | 212 ms | 269 ms | 46 |
| Manager: review queue | 120 | 0 | 163 ms | 233 ms | 59 |
| Manager: one claim | 120 | 0 | 318 ms | 416 ms | 31 |
| Manager: reports | 120 | 0 | 198 ms | 247 ms | 49 |

All automatic checks of one claim: 0.7 s typically, 9.7 s at most (11 claims, template summaries).

**Payment replay:** claim CLM-2026-000025 was paid, then the same payment was requested 100 more times, 10 at a time. Different receipts: 1. Payments stored: 1.

## Every test

| Suite | Test | Result | Seconds |
|---|---|---|---|
| casework | sending the same form twice gives one claim | passed | 79.1 |
| casework | unsafe or fake files are refused | passed | 0.8 |
| casework | new upload keeps the earlier version | passed | 3.2 |
| casework | values show their source and corrections keep the original | passed | 2.6 |
| casework | uncertain values are flagged and checked by a person | passed | 1.0 |
| casework | assign transfer and bulk with reason and history | passed | 4.7 |
| casework | claim is not given to someone who may not decide it | passed | 0.2 |
| casework | possible duplicate blocks payment until a manager clears it | passed | 1.6 |
| casework | document request with due date reminder and restart | passed | 3.2 |
| casework | rejection dispute reopen keep the earlier decision | passed | 1.9 |
| casework | reopened paid claim keeps its receipt and only pays the difference | passed | 2.0 |
| casework | dispute can be declined | passed | 0.4 |
| casework | overdue claims and masked csv | passed | 1.5 |
| casework | audit shows who what why and versions | passed | 2.4 |
| e2e | customer submits a claim and is asked for the missing documents | passed | 66.6 |
| e2e | approver approves a claim and the customer sees it paid | passed | 12.2 |
| e2e | an unsafe file is refused, a good one is checked and versioned | passed | 7.5 |
| e2e | manager checks the evidence and moves claims to another reviewer | passed | 7.0 |
| e2e | a rejected claim ends at the decision, can be disputed and is answered | passed | 11.4 |
| e2e | only an admin adds a customer with a policy; the customer chooses a password | passed | 12.8 |
| e2e | a manager decides a correction of dates when the policy already has a claim | passed | 6.8 |
| e2e | policy answers name the wording valid on the loss date; pages fit a phone | passed | 9.3 |
| flow | scenario[1] | passed | 66.6 |
| flow | scenario[2] | passed | 0.2 |
| flow | scenario[3] | passed | 0.2 |
| flow | scenario[4] | passed | 0.1 |
| flow | scenario[5] | passed | 0.1 |
| flow | scenario[6] | passed | 0.1 |
| flow | scenario[7] | passed | 0.1 |
| flow | scenario[8] | passed | 0.1 |
| flow | auto approved claim is paid once | passed | 0.1 |
| flow | suspicious claim goes to a manager | passed | 0.3 |
| flow | duplicate points to original | passed | 0.2 |
| flow | login | passed | 4.3 |
| flow | customer sees only own claims and no fraud | passed | 0.7 |
| flow | role limits | passed | 1.4 |
| flow | upload rules | passed | 0.5 |
| flow | approver cannot decide escalated claim | passed | 0.5 |
| flow | scenario 8 approve then pay twice | passed | 1.9 |
| flow | scenario 3 late invoice gets paid | passed | 1.9 |
| flow | manager rejects with reason | passed | 0.6 |
| flow | reports | passed | 0.4 |
| flow | chat is customer only | passed | 1.1 |
| flow | mcp tools take customer from token | passed | 0.7 |
| policies | admin adds a customer with a policy | passed | 32.4 |
| policies | a customer is never saved without a policy | passed | 0.3 |
| policies | wrong details are refused[changes0-make] | passed | 0.1 |
| policies | wrong details are refused[changes1-year] | passed | 0.2 |
| policies | wrong details are refused[changes2-Year] | passed | 0.1 |
| policies | wrong details are refused[changes3-deductible] | passed | 0.1 |
| policies | wrong details are refused[changes4-sum insured] | passed | 0.2 |
| policies | wrong details are refused[changes5-policy type] | passed | 0.2 |
| policies | wrong details are refused[changes6-start date] | passed | 0.6 |
| policies | only an admin adds customers and policies | passed | 2.4 |
| policies | the database refuses it too | passed | 0.1 |
| policies | an admin cannot reach another insurers customers | passed | 0.6 |
| policies | new users choose their own password | passed | 1.1 |
| policies | logins from before a password change end | passed | 0.2 |
| policies | start date is checked | passed | 0.7 |
| policies | one vehicle has one policy of a type at a time | passed | 0.5 |
| policies | renewal starts when the old policy ends | passed | 0.7 |
| policies | status changes by itself when the end date passes | passed | 19.7 |
| policies | dates without a claim are corrected at once | passed | 0.8 |
| policies | dates of a policy with a claim need a manager | passed | 6.6 |
| policies | a manager can decline a correction | passed | 3.0 |
| policies | cover bought after a crash is never approved automatically | passed | 3.9 |
| resilience | timeout after the money was sent finds the receipt | passed | 68.1 |
| resilience | timeout before anything was sent retries with the same key | passed | 3.2 |
| resilience | gateway down then recovered by maintenance | passed | 5.8 |
| resilience | replaying a payment never pays twice | passed | 3.9 |
| resilience | real gateway service that answers too late | passed | 13.8 |
| resilience | crashed job is retried and succeeds | passed | 3.0 |
| resilience | job that keeps failing goes to a person and can be restarted | passed | 3.7 |
| resilience | job lost by a killed worker is restarted | passed | 2.1 |
| resilience | fraud service down means review and the score follows | passed | 12.9 |
| resilience | every claim gets a score and a level that agree | passed | 0.2 |
| resilience | missing checks are added without changing any decision | passed | 11.4 |
| resilience | a claim waiting for documents shows its checks | passed | 2.6 |
| resilience | documents change the score | passed | 2.7 |
| resilience | wording valid on the loss date is used | passed | 2.2 |
| resilience | policy question answers from the version of that day | passed | 0.3 |
| resilience | endorsement counts only from its start date | passed | 2.0 |
| resilience | blocked claims cannot be paid directly | passed | 0.1 |
| rules | all rules pass auto approves | passed | 0.0 |
| rules | any failing rule sends to human review[overrides0-failed0] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides1-failed1] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides2-failed2] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides3-failed3] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides4-failed4] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides5-failed5] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides6-failed6] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides7-failed7] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides8-failed8] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides9-failed9] | passed | 0.0 |
| rules | any failing rule sends to human review[overrides10-failed10] | passed | 0.0 |
| rules | amount exactly at limit is allowed | passed | 0.0 |
| rules | unavailable service fails only availability | passed | 0.0 |
| rules | engine never rejects | passed | 0.0 |
| rules | a policy runs one year[2026-12-19-2027-12-18] | passed | 0.0 |
| rules | a policy runs one year[2026-01-01-2026-12-31] | passed | 0.0 |
| rules | a policy runs one year[2027-03-01-2028-02-29] | passed | 0.0 |
| rules | a policy runs one year[2028-02-29-2029-02-28] | passed | 0.0 |
| rules | policy status follows from the dates[2026-05-31-upcoming] | passed | 0.0 |
| rules | policy status follows from the dates[2026-06-01-active] | passed | 0.0 |
| rules | policy status follows from the dates[2027-05-31-active] | passed | 0.0 |
| rules | policy status follows from the dates[2027-06-01-expired] | passed | 0.0 |
| rules | policy entered on or after the accident | passed | 0.0 |
| rules | payment amount[15000-1000-500000-14000] | passed | 0.0 |
| rules | payment amount[42000-2000-890000-40000] | passed | 0.0 |
| rules | payment amount[800-1000-500000-0] | passed | 0.0 |
| rules | payment amount[90000-1000-50000-50000] | passed | 0.0 |
| rules | invoice fields are read | passed | 0.0 |
| rules | registration numbers[KA 03 MN 6642-KA03MN6642] | passed | 0.0 |
| rules | registration numbers[ka-03-mn-6642-KA03MN6642] | passed | 0.0 |
| rules | registration numbers[KAO3MN6642-KA03MN6642] | passed | 0.0 |
| rules | registration numbers[TS 08 FK 73I0-TS08FK7310] | passed | 0.0 |
| rules | registration numbers[DL3CAB1234-DL3CAB1234] | passed | 0.0 |
| rules | registration numbers[MH12OL4567-MH12OL4567] | passed | 0.0 |
| rules | scanned invoice registration with ocr confusion | passed | 0.0 |
| rules | scanned invoice number split by ocr | passed | 0.0 |
| rules | many pdfs at the same time | passed | 4.3 |
| rules | indian amounts[1,23,456.50-123456.5] | passed | 0.0 |
| rules | indian amounts[Rs. 9,850-9850.0] | passed | 0.0 |
| rules | indian amounts[\u20b9 500-500.0] | passed | 0.0 |
| rules | seed pdf round trip | passed | 2.5 |
| rules | evidence passes when consistent | passed | 0.0 |
| rules | evidence problems[documents0-None] | passed | 0.0 |
| rules | evidence problems[documents1-total] | passed | 0.0 |
| rules | evidence problems[documents2-vehicle] | passed | 0.0 |
| rules | evidence problems[documents3-before] | passed | 0.0 |
| separation | someone elses claim looks like it does not exist[customer@example.com] | passed | 27.2 |
| separation | someone elses claim looks like it does not exist[customer@northstar.example.com] | passed | 0.4 |
| separation | someone elses claim looks like it does not exist[manager@northstar.example.com] | passed | 0.6 |
| separation | other insurers manager cannot act on our claim | passed | 0.7 |
| separation | reports export audit and staff lists are per insurer | passed | 1.0 |
| separation | assistant tools only return the callers claims | passed | 0.7 |
| separation | database hides rows even without a where clause | passed | 0.2 |
| separation | database refuses writes across insurers | passed | 0.1 |
| separation | audit trail cannot be changed | passed | 0.0 |
| separation | files are stored per insurer | passed | 0.0 |
| separation | nobody can create their own account | passed | 0.1 |
| separation | add another insurer | passed | 0.1 |
| separation | tokens cannot be forged or reused after deactivation | passed | 0.3 |
| separation | failed logins are recorded | passed | 0.2 |
