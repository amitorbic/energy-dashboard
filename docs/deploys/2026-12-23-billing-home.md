# Deploy 2026-12-23: billing uses the period's contracts; customer ID from the enrollment home

**Server:** 9c739376 -> a466255d. **Rollback:** `python deploy/release.py rollback --to 9c739376` (code only; no database changes in this deploy).

## What went live
- 841fa56e Billing: bill uses the contracts for the billed period (energy split by days across every contract covering the period; the default contract fills only days no other contract covers; Ready to Bill no longer needs a rate).
- 9855a805 Billing: customer ID from the ESI's enrollment home; overlapping contracts, no home, and two homes are revert-only holds (`contracts_cover_same_days`, `no_customer_id`, `esi_has_two_active_customer_ids`).
- a466255d Gap list: P14 (payments go to their home), E8 (load existing customers into enrollment homes), plus E6/E7 and the E1 update from the earlier commits.

## Migrations
None. 050 is still listed as pending ("cannot tell from the schema"); unrelated to this deploy.

## Checks
- Full local test suite: 452 passed, 10 failed: the 10 known old failures (7 test_module_gating, 3 test_tenant_isolation). Preflight recorded `failed` because it runs with -x and stops at the first of those; no other failure.
- Pre-deploy audit: NOT READY only on that preflight line; no blocking bug in the review. Its questions went to the user (going final + active held: ship with the hold; payments rule recorded as P14; live count requested).
- Live read-only count before push: 10,792 active contracts, 0 with a customer ID; the one enrollment batch shows 0 homes. User chose "Ship now": live bills will be held as `no_customer_id` until enrollment homes exist (gap E8).
- push PASS (3 commits); pull PASS (19 files); build PASS (first run crashed in release.py printing on the Windows console, UnicodeEncodeError; re-run with PYTHONIOENCODING=utf-8; one build entry in the ledger); restart PASS; health 200.
- Post-deploy audit: VERIFIED. PC, GitHub and server on a466255d; ledger verify passes (99 entries).

## Not verified
- No bill was generated on live after the deploy.
- release.py build crashes when printing Next.js output on this console; not fixed.
