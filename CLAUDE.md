# Scope: do only what was asked

This applies to every session and every agent working in this repo.

- Change only what the user's request covers. If you find something else
  worth changing (a bug, a gap, a "while I'm here" fix, a reviewer's
  suggestion), describe it and ask. Do not write it until the user says yes.
- This holds even when the extra change is small, looks obviously right, or
  is needed for the requested change to work well. "Needed" is the user's
  call: explain why, then ask.
- When an agent or reviewer reports something as a question for the user,
  ask the user. Never answer it yourself in code.
- A detailed spec from the user is the whole job. Nothing beyond it.
- If you already made a change nobody asked for, say so plainly, list the
  files, and offer to take it out.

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
