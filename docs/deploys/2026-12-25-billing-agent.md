# Deploy 2026-12-25: billing agent, migration 091, superseded-migration rule

## What went live

The app was running f98a94e5. After the build and restart it runs 3bd1a6fc.

- 34948f4 Billing: agent (today's work by step, billing calls with OpenAI/Cartesia on DEMO customers, caller requests recorded for a person, its own rulebook), migration 091; DEMO billing loader with --server
- c9bfd3e Billing: DEMO loader --remove commits each delete on its own; gap B12 (no daily limit on billing agent AI use yet)
- a24b248 Deploy tools: a migration the doc marks SUPERSEDED (050) is settled: not pending, does not hold back later ones, never applied
- 3bd1a6f Migration 091 applied to live and marked

Another billing session pushed and pulled the first two commits on 2026-12-24 and took a backup. It stopped without applying 091 or restarting.

## Database

- Live backup: `/root/deploy-backups/energyapp-20261225-093737.sql.gz`.
- 091_billing_agent.sql adds the new tables `billing_agent_rules`, `billing_calls` and `billing_call_requests`. 3 of 3 changes on live; marked.
- It ran without `--out-of-order`, because 050 is now settled as superseded.
- `migrate.py status`: 90 applied, 1 superseded (050), 0 pending.

## Checks

- Preflight: READY.
- Local tests: 537 passed. 10 failed, all known module-gating / tenant-isolation failures.
- Build: PASS. Restart: api and frontend online and steady; health check answers 200.
- Ledger: chain intact. The server has no hand-edited files.

## Open

- The billing agent's AI use has no daily limit yet (gap B12).
- Nobody checked that the server has OpenAI / Cartesia keys set.
- The server's `.env` settings from the earlier reports are still unchecked.

## Rollback

`python deploy/release.py rollback --to f98a94e5` rolls back the code only. The 091 tables stay in the database.
