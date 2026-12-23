# Deploy 2026-12-23: bill PDF reads MM/DD/YYYY contract end dates

**Live now:** 9c739376. **Rollback version (code only):** 3350ae20, via
`python deploy/release.py rollback --to 3350ae20`. No database changes.

## Commits that went live (3350ae20 → 9c739376)

- beb4749 Deploy 2026-12-23: contract start date report and ledger
- 9c73937 Bill PDF: read MM/DD/YYYY contract end dates

Files: `api/controllers/bill_pdf.py`, `deploy/ledger.jsonl`,
`docs/deploys/2026-12-23-contract-start-date.md`. No `app/` changes, no build.

## Why

`contract_end_date` is stored as MM/DD/YYYY text. The bill's date formatter
(`_d()`) only read YYYY-MM-DD, so every bill PDF on live returned 500. It now
tries YYYY-MM-DD first, then MM/DD/YYYY.

## Database

None.

## Checks

| Check | Result |
|---|---|
| Preflight (no tests) | passes: no keys, no old company name, no migration changes, compiles |
| Preflight `--tests` | `FAIL API tests: 1 failed, 330 passed`: stops at the first failure (`-x`) |
| Full API test run, no `-x` | 10 failed, 442 passed: the 10 known failures (7 `test_module_gating.py`, 3 `test_tenant_isolation.py`); `test_bill_pdf.py` 8 passed |
| Local repeat of the live test bill (throwaway DB) | before: PDF crashed on the end date; after: PDF 200, with and without a customer ID |
| `release.py push` / `pull` | PASS, server 3350ae20 → 9c739376 |
| `release.py restart` | energyapp-api and energyapp-frontend online and steady; `/health` 200 |
| Live, through the app | invoice 1 PDF: 200, `application/pdf`, file `B2612230001_20261223.pdf` (was 500) |

## Not verified

- End dates in any format other than YYYY-MM-DD or MM/DD/YYYY would still fail.
  Whether live has any is not checked (auditor's question to the user).
- No test was added for the MM/DD/YYYY case.

## Open items (not part of this deploy)

- The bill picks a contract by comparing the end-date text with a date
  (`_contract()` ORDER BY); with several active contracts on one ESI it may pick the wrong one.
