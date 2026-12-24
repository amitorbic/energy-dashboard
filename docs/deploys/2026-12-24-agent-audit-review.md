# Deploy 2026-12-24 (3): enrollment agent and audit, billing review, last login

The user's request was "commit and push the rest then deploy on live", which covers all stops.

## What went live

Server moved b657ad27 -> 50665cd5.

- dd0e973 Enrollment audit: Mismatches page, audit's done mark kept apart from the engine's (migration 088)
- 057dc5f Billing: Review screen queue, mass generate of billing periods (B3); delivery test follows 087's bill_mode
- bc9474e Logins: record each user's last successful sign-in (migration 089)
- bd86536 Enrollment: agent (today's work, batches ready, reject advice, staff answers, email drafts) with its rulebook, masters page; going-final and active home on one ESI ID (migration 090)
- 50665cd Billing: pre-bill exceptions on the Review screen; bill picks the home for its period when an ESI ID has a going-final and an active home

## Database

- Live backup: `/root/deploy-backups/energyapp-20261224-182233.sql.gz`.
- 088 adds the new table `enrollment_audit_marks`. 1 of 1 changes on live; marked.
- 089 adds `users.last_login`. 1 of 1 changes on live; marked.
- 090 adds the new tables `enrollment_agent_rules` and `enrollment_agent_emails`. 2 of 2 changes on live; marked.
- All three ran `--out-of-order`. 050 stays pending, by the user's decision.

## Checks

- Preflight: READY.
- Local tests: 521 passed. 10 failed, all known module-gating / tenant-isolation failures.
- Build: PASS. Restart: api and frontend online and steady; health check answers 200.
- Ledger: chain intact. The server has no hand-edited files.

## Open

- The enrollment agent words general answers through `utils/ai_provider`. Nobody checked that the server has an AI provider key set. Questions that name an ESI ID, a customer or an email address are answered by the code and never reach the AI.
- The server's `.env` settings from the earlier 2026-12-24 reports are still unchecked.

## Rollback

`python deploy/release.py rollback --to b657ad27` rolls back the code only. The new tables and column stay in the database; restore the backup above to remove them.
