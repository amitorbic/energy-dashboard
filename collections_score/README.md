# Collections payment-risk score (experiment)

Stand-alone. Nothing in `api/` or `app/` imports it, it imports nothing from
them, and it opens the AR history read-only. It ranks; it never contacts anyone.

Needs Python with numpy, pandas, scikit-learn, joblib (pytest for tests). No GPU.

    python train.py               # about 2 minutes: build, choose, test, save
    python score.py 2021-12-05    # rank one past week's new bills -> out/
    python explain.py             # what drives the score
    python -m pytest tests

`out/` holds customer data and is git-ignored.

## What it predicts
When a bill is first listed at 1-20 days past due: will that same bill still be
open 18-45 days later? Identified by its due date, because partial sheets mean
"gone from the list" does not prove payment.

## Result (trained to 2019, tested once on 2020-2021)
14,534 bills, 1,084 still unpaid. Working the top 20% of each week's new bills:

| List order | Unpaid bills found | Unpaid dollars found |
|---|---|---|
| Score | 40% | 66% |
| Largest first | 28% | 85% |
| Oldest first | 21% | 20% |
| Score x amount | 32% | 86% |

- AUC 0.68 (0.5 = coin flip, 1.0 = perfect). Refitting quarterly did not help.
- The score finds more unpaid *bills* than largest first (+10 to +17 points).
- It does not clearly find more unpaid *dollars* (score x amount: 0 to +3 points).
- It runs slightly high: predicted 9.1% unpaid, actual 7.5%.

**Verdict: not ready for the product.** Largest first is as good for dollars.

## Limits
- One former REP. Weekly sheets only; the desk's calls and notices are not in it.
- An account disconnected and dropped from the sheets looks the same as paid.
- Excluded: full customer lists (2019-09-15, 2022) and two sheets with no days past due.
- The listing cutoff fell from about 9 to 1-3 days past due in April 2020.
- Business type added nothing in the 2018-2019 check and could be dropped.

2020-2021 has now been used as the final test. Tune on earlier years only.

## Billing history (daily extracts)

`pull_billing.py` saves the daily billing emails from Outlook (read-only) and
`load_bills.py` turns the extracts into one table. Both write to
`Desktop/Customer_csr/billing_extracts`, never the repo: customer data.

- 1,945 daily extracts, 2014-01-07 to 2022-01: 1,393,107 distinct bills, 45,516 customer IDs.
- Every row satisfies `due = bal_fwd + curr + tax + adj - pay`.
- Payment outcome comes from the customer's next bill: its `bal_fwd` equals this
  bill's `due` for 89% of consecutive pairs, its `pay` is what was paid in between and
  `last_paid` is the date of the latest payment.
- Not visible: payments after a customer's last bill, each separate payment when
  there were several, disconnect and write-off dates.
- 158 non-holiday weekdays have no extract; about 0.9% of consecutive bills have a
  one-cycle hole. 126 of those days fall in the date range of files in
  `Desktop/Actual Data/Billing Extract` (not loaded, contents not checked).
- `stated` in the `file` table is the billing day; the date in the file name can be
  a day off (email subject). When a bill number repeats, use the latest.
- The score above does not use this data. The newer score below does.

## Score from billing history

    python bill_train.py            # builds out/late_bills.pkl, compares models on 2018-2019
    python bill_train.py --final    # one test on 2020-2021, then saves out/bill_model.joblib

`bill_features.py` builds one row per bill of $20 or more that is still open 3 days after
its due date, for customers who are not on autopay (189k such bills, 2014 to 2021).
It predicts two things:

- `missed_next`: still open when the next bill is issued
- `serious`: still open one bill later, or the customer stopped being billed while owing

Final test, 2020-2021, trained on earlier bills only. "Top 20%" is the first fifth of
each week's list.

| | missed_next | serious |
|---|---|---|
| late bills tested / bad | 28,954 / 9,024 | 28,657 / 540 |
| AUC (95% range) | 0.76 (0.74-0.78) | 0.79 (0.74-0.83) |
| bad bills in top 20%: score | 41% | 62% |
| bad bills in top 20%: past missers first | 39% | 32% |
| bad bills in top 20%: largest first | 25% | 35% |
| bad dollars in top 20%: score x amount | 80% | 96% |
| bad dollars in top 20%: largest first | 77% | 93% |

Limits:

- The risk shown ran too high in 2020-2021 (41% predicted, 31% actual for `missed_next`;
  2.6% against 1.9% for `serious`). Use it to rank, not as a percentage, until recalibrated.
- By dollars, the gain over calling the largest balances first is small (2-6 points).
- For `missed_next`, the gain over "past missers first" is small, and not clear in Jan-Mar 2020.
- 1-3% of outcomes per year are unknown. A customer's final bill is never scored, because no
  later bill shows whether it was paid.
- The data holds no record of calls or letters, so it cannot say which action works.
- The company closed in January 2022, so that month is left out, both as bills and as proof
  of payment. The test stops at bills due by early October 2021, the last with full time to
  be paid. (Dropping that month did not change the model choice; results moved by about a point.)
- No newer bills will ever exist for this company. Before live use, test on the bills of the
  company that will use the score.
- Not comparable one to one with the first score: different bills and a different outcome.
  Both were tested on 2020-2021.

Traps found in the extracts: reissued bills repeat a service period 1-19 days later (the
latest is kept), and some payments never appear in `pay`, only as a lower balance brought
forward with a newer last-payment date.

## Adjustment lists (checked, not used)

Monthly "Customer Adjustment List" reports (returned payments, disconnect notices, late
fees, write-offs, early termination fees). Trial on 17,239 late bills of July-December 2018,
trained on earlier bills, with and without the previous 90 days of adjustments:

| | without | with |
|---|---|---|
| AUC, `missed_next` | 0.742 | 0.743 |
| AUC, `serious` | 0.784 | 0.782 |

The signals are real (a disconnect notice or fee goes with 10.6% serious against 2.7%), but
the payment history already carries them. One export covering July 2017 to December 2018 was
used; a longer period was not tried. Write-offs come about a year after the last bill
(median 360 days; nearly all sit in one May 2018 batch), so they suit judging what happened to final
balances, not the late-bill score.
