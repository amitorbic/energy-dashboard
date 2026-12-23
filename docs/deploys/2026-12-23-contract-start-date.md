# Deploy 2026-12-23: contract start date stored as a real date

**Live now:** 3350ae20. **Rollback version (code only):** 187c31e8, via
`python deploy/release.py rollback --to 187c31e8`. No database changes in this deploy.

## Commits that went live (187c31e8 → 3350ae20)

- 4799763 Deploy 2026-12-23: report, migration log and ledger
- 3350ae2 Contracts: store contract_start_date as a real date (edit and upload)

Files: `api/routers/contract_renewal.py`, `deploy/ledger.jsonl`,
`docs/DB_MIGRATIONS.md`, `docs/deploys/2026-12-23-billing-engine.md`.
No `app/` changes, so no frontend build.

## Why

`contract_start_date` is a DATE column. The contract edit (PUT
`/api/contract-renewal/{id}`) and the contract upload wrote the MM/DD/YYYY text
as-is, and live stored `0000-00-00`. Both now store YYYY-MM-DD; a blank start
date in the edit clears it.

## Database

None. No migrations applied, no backup taken for this deploy.

## Checks

| Check | Result |
|---|---|
| Preflight (no tests) | READY: no keys, no old company name, no large files, no migration changes, compiles |
| Preflight `--tests` | `FAIL API tests: 1 failed, 330 passed`: preflight stops at the first failure (`-x`) |
| Full API test run, no `-x` | 10 failed, 442 passed. The 10 failures are the known ones (7 in `test_module_gating.py`, 3 in `test_tenant_isolation.py`); none new |
| Local check, edit | set 01/01/2026 → 2026-01-01; bad date → 422; blank → NULL (old code: 0000-00-00) |
| Local check, upload | 1/15/2026 → 2026-01-15; blank → NULL (old code: 0000-00-00) |
| `release.py push` / `pull` | PASS, server 187c31e8 → 3350ae20, 0 hand-edited files |
| `release.py restart` | energyapp-api and energyapp-frontend online and steady; `/health` 200 |
| `ledger.py verify` | PASS, chain intact |
| Live edit through the app | one test contract re-saved with start 01/01/2026: PUT 200, reads back 2026-01-01, still active |

## Not verified

- The contract upload on live: it is locked while live has contracts, so it was not run there.

## Open items (not part of this deploy)

- `migrate.py status` lists 050, 054, 055 and 083 as pending ("cannot tell from the schema"). The ledger shows 054, 055 and 083 applied in the earlier deploy today but not marked.
- Question for the user: should the edit refuse to blank the start date on a Future contract, as the upload does?
