# Database migrations

Any schema change (new table, new/altered column) is a new numbered file
under `api/migrations/` — never edit an already-numbered one. Nothing runs
them on its own: they go live through `/deploy` (`deploy/migrate.py`), only
after the user says yes at the database stop, or by hand over SSH.

Before/after creating a migration, read and update
[`docs/DB_MIGRATIONS.md`](docs/DB_MIGRATIONS.md) — it tracks which
migrations are applied on live (VPS `/var/www/energyapp/`, db `energyapp`)
vs. only local, and has the exact SSH/`mysql` commands to run one. Add new
migrations to its "Pending" table as soon as you create them.

A row moves to "Applied to live" only through `python deploy/migrate.py mark`,
which refuses unless live was checked and has the migration's changes. Never
move a row by editing the doc, and never on "the command finished" alone.

# Deploying

Follow [`docs/DEPLOY.md`](docs/DEPLOY.md) (`/deploy`). Git, server and live-DB
steps go through `deploy/*.py` only. Do not run `git push`, `ssh`, `mysql` or
`pm2` against live directly.
