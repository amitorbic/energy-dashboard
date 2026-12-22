# Deploying ORBIC

How code and database changes reach the live server. Say **`/deploy`** (or
"deploy", "what's live?", "roll back") in Claude Code and the release manager
runs these steps. You answer questions; you do not type git or server
commands. Every step is also a plain Python command you can run yourself if
Claude is not available.

## The pieces

| | What | Where |
|---|---|---|
| Release manager | Plans, asks you at the three stops, writes the report | `/deploy` (`.claude/skills/deploy/SKILL.md`) |
| Auditor agent | Read-only checks before and after | `.claude/agents/deploy-auditor.md` |
| Code agent | git, server pull, build, pm2, rollback | `.claude/agents/deploy-code.md` |
| DB agent | backup, migrations, verify, mark | `.claude/agents/deploy-db.md` |
| Scripts | Do the work; no AI and no outside packages | `deploy/*.py` |
| Ledger | Every action, hash-chained so edits show | `deploy/ledger.jsonl` |
| Reports | One page per deploy | `docs/deploys/` |
| Settings | Server address, DB names, pm2 apps, backup folders | `deploy/config.json` (not in git; copy `config.example.json`) |

## Live server

| | |
|---|---|
| SSH | `ssh_target` in `deploy/config.json`, key login, no password |
| App | `/var/www/energyapp`, branch `master` |
| DB | `energyapp` (the only active tenant). Login read from `api/.env` on the server; the password there is URL-encoded (`%xx`) and the tools decode it, as the app does |
| Health | `energyapp-api` runs uvicorn on port **8002**: `http://127.0.0.1:8002/health`. Port 8000 is a different app |
| Processes | pm2: `energyapp-api`, `energyapp-frontend` (plus scheduled jobs from `api/ecosystem.*.config.js`) |
| DB dumps | `/root/deploy-backups/`, newest 5 kept |
| npm | server npm 10.9.9, this PC 11.6.2. Running `npm install` on the server rewrites `app/package-lock.json` (drops `"peer": true` markers, no version change); the build uses `npm ci`, which does not |

### Hand edits on the server

`release.py pull` refuses while the server has edited files, so nothing there is lost silently.
To undo one, only with the user's OK: `release.py pull --discard <path>`. The edit is first saved
as a patch in `/root/deploy-backups/server-edits-<time>.patch` and recorded in the ledger.

Open item (2026-12-22): `app/package-lock.json` on the server has the npm-10 rewrite above, from
the 19 Dec deploy. The user agreed to undo it at the next deploy: `pull --discard app/package-lock.json`.

## A deploy, step by step

The three **stops** are where the manager asks you and waits.

| # | Step | Command | Stops when |
|---|---|---|---|
| 1 | Where things stand | `python deploy/release.py status`, `python deploy/migrate.py status` | — |
| 2 | Save finished work as commits | `python deploy/release.py save -m "…" <files>` | a key, secret file or the old company name is in the change |
| 3 | Pre-check | `python deploy/preflight.py --tests` + auditor review | any FAIL |
| **Stop 1** | Code to GitHub and the server | `release.py push`, `release.py pull` | GitHub has commits this PC lacks; the server has hand-edited files |
| **Stop 2** | Live database | `migrate.py backup`, then per migration `migrate.py apply NNN --backup <file>`, `migrate.py mark NNN` | backup missing or old; file differs from this PC; live already has part of it; any SQL error |
| **Stop 3** | Build and restart | `release.py build`, `release.py restart` | build fails; app not online, crash-looping, or health URL not 200 |
| 4 | Post-check | auditor: `release.py health`, `migrate.py status`, `ledger.py verify` | — |
| 5 | Report | `docs/deploys/<date>-<name>.md`, saved and pushed with the ledger | — |

The order matters: new code is on the server before the migrations run, but
the running app keeps serving the old code until the restart in Stop 3. So a
failed migration leaves the live app as it was.

## When a migration counts as applied

A migration moves to "Applied to live" in `docs/DB_MIGRATIONS.md` only after
its changes were **seen on live**:

- run by `migrate.py apply`: it reads the live schema afterwards and checks every
  table, column, index, view and trigger the file creates or removes;
- run by hand: `migrate.py mark NNN --ran-by-hand "<who, when>"` checks live now and refuses if anything is missing.

What the tool cannot see (data UPDATEs, a column's type or enum changed with
MODIFY) is listed as "not checked" in the doc row. A migration that is *only*
data changes also needs `--user-confirmed`, given only after you confirm it.

## Going back

```
python deploy/release.py rollback --to <version>
```

Puts the server's code back to a version the ledger recorded as live, rebuilds
and restarts. **It does not undo database changes.** New tables and columns
usually do no harm to older code. If the data itself must go back, the dump
from Stop 2 is in `/root/deploy-backups/`. Restoring it overwrites everything
written since, so it is done by hand, only after you decide.

## Backups (protection against losing the code)

Git already keeps full copies on this PC, GitHub and the server. These add
copies an attacker who reaches one of them cannot erase:

```
python deploy/backup.py all            # full history (bundle) + unsaved work (zip) to every backup folder, + mirror push
python deploy/backup.py restore-test   # rebuild from the newest bundle and compare
python deploy/backup.py db             # copy the newest live DB dump down from the server
```

Set `local_backup_dirs` to at least one place off this disk (USB drive, or a
cloud-synced folder that keeps file versions), and `mirror_remote` to a second
git host. Run `backup.py all` nightly with Windows Task Scheduler.

### Nightly backup to the home server (set up 2026-12-22)

Everything lands on the home server's 2 TB drive, `homeserver:/mnt/backup/orbic`
(`amit@192.168.1.41`; never the 5 TB `/mnt/media`, never `immich/` or `pcbackup/`).

| When (India time) | Where | What |
|---|---|---|
| 23:00 | this PC, task "ORBIC nightly unsaved-work backup" | zips unsaved/new files (not gitignored ones such as `api/.env`) and sends them; runs late if the PC was off |
| 01:00 (19:30 UTC) | VPS, `/etc/cron.d/orbic-nightly-dump` | `orbic-nightly-dump`: one zstd dump in `/root/deploy-backups/nightly/`, replaced nightly; refuses to start if free space < 3 GB + 2× last dump |
| 03:00 | home server, amit's crontab | `~/orbic-backup/orbic-backup.sh`: GitHub mirror + dated bundle (restore-tested), fetches the VPS dump and checks its sha256, keeps 30 days + Sundays for a year, writes `status.txt` |

Keys, each limited to one job (forced command with `restrict`):

- home server → VPS root: `homeserver-orbic-vps-dump`; may only run `orbic-send-dump` (status / sha / dump).
- home server → GitHub: deploy key `homeserver-orbic-github-ro`, read-only.
- this PC → home server: `~/.ssh/orbic_wip` (`pc-orbic-wip-drop`); may only add a new zip or read the status. It cannot list, change or delete backups.
  This PC's normal key (`id_ed25519`) still has a full login on the home server, which the setup commands need; removing it later locks the backups away from this PC completely.

```
python deploy/backup.py home-status    # what the last nightly run did
python deploy/backup.py send-wip       # send unsaved work now
python deploy/backup.py vps-dump-now   # make the VPS dump now
python deploy/backup.py run-home       # run the home collector now
```

Restore: code `git clone /mnt/backup/orbic/code/daily/orbic-YYYYMMDD.bundle`;
database `zstd -dc /mnt/backup/orbic/db/daily/energyapp-YYYYMMDD.sql.zst > dump.sql`;
unsaved work `unzip /mnt/backup/orbic/wip/orbic-wip-….zip` (HEAD.txt names the commit it sits on).
The scripts live in `deploy/server/` and `deploy/home/`; `backup.py setup-vps|setup-home|setup-pc`
reinstalls them (each needs `--user-ok` with the user's words).

## Doing it without Claude

Every row of the table above is a plain command. Run them from the repo folder
in the order shown. Each prints PASS/FAIL/WARN lines and stops itself on a failure.
