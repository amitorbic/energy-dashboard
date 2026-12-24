# Deploy 2026-12-24 (4): after-billing checks

The user asked to "push the committed things and deploy". Only committed work went; the unsaved enrollment agent edits stayed on this PC.

## What went live

Server moved 50665cd5 -> f98a94e5.

- f98a94e Billing: after-billing checks (old 36) on the Review screen's Generated tab. The account's Bills tab shows Master Bill No, Posted Date, Market and the bill PDF.

## Database

No migrations, so no live backup was taken. 050 stays pending, by the user's decision.

## Checks

- Preflight: READY.
- Local tests: 524 passed. 10 failed, all known module-gating / tenant-isolation failures. The local run also included the unsaved enrollment agent edits.
- Build: PASS. Restart: api and frontend online and steady; health check answers 200.
- Ledger: chain intact. The server has no hand-edited files.

## Rollback

`python deploy/release.py rollback --to 50665cd5`
