"""
Live database migrations: check, back up, apply one, verify, mark.

  python deploy/migrate.py status                      # which migrations live has, by looking at its schema
  python deploy/migrate.py check 079                   # what 079 changes, and whether live has it
  python deploy/migrate.py backup                      # full dump of every live DB, checked
  python deploy/migrate.py apply 077 --backup <file>   # run one migration, then verify it
  python deploy/migrate.py mark 077                    # move it to "Applied to live" in docs/DB_MIGRATIONS.md

Rules this tool enforces:
  * apply needs a backup taken in the last 6 hours, on the server.
  * apply runs the file the server has from git, and only if it is byte-for-byte
    the file on this PC.
  * apply refuses when an earlier migration is still pending (unless
    --out-of-order), when live already has some or all of the changes, or
    when the migration is already in the Applied log.
  * a migration whose Pending row in docs/DB_MIGRATIONS.md says SUPERSEDED
    (e.g. 050, replaced by 051) is settled: it is not pending, it does not
    hold back later ones, and apply refuses to run it.
  * mysql stops at the first error; the tool then stops too.
  * mark only moves a migration whose changes were checked on live: after a
    verified apply, or after `--ran-by-hand "<note>"` and a passing check now.
    A migration with nothing the tool can check (data-only changes) also needs
    --user-confirmed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re

from common import (
    MIGRATIONS_DIR, ROOT, DeployError, bad, git, ledger_entries, load_config,
    main_wrapper, mysql_prefix, ok, q, record, say, ssh, warn,
)

DOC = os.path.join(ROOT, "docs", "DB_MIGRATIONS.md")
_MASTER_ONLY = {"001", "042", "046"}  # run against the master DB, not a tenant DB
_ID = r"`?(\w+)`?"
_NOT_COLUMN = r"(?:INDEX|KEY|UNIQUE|PRIMARY|CONSTRAINT|FOREIGN|FULLTEXT|SPATIAL|PARTITION|CHECK|COLUMN)\b"


# ── reading migration files ─────────────────────────────────────────────────

def migration_files() -> dict[str, str]:
    """{'077': '077_create_account_ledger.sql', ...}; a number used twice keeps the first."""
    out: dict[str, str] = {}
    for f in sorted(os.listdir(MIGRATIONS_DIR)):
        m = re.match(r"(\d{3})_.*\.sql$", f)
        if m and m.group(1) not in out:
            out[m.group(1)] = f
    return out


def resolve(num_or_name: str) -> tuple[str, str]:
    files = migration_files()
    num = re.match(r"\d{1,3}", num_or_name)
    if not num:
        raise DeployError(f"not a migration number: {num_or_name}")
    n = num.group(0).zfill(3)
    if n not in files:
        raise DeployError(f"no migration {n} in api/migrations/")
    return n, files[n]


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return "\n".join(re.sub(r"(--\s|#).*$", "", line) for line in sql.splitlines())


def effects(fname: str) -> tuple[list[tuple[str, bool]], list[str]]:
    """
    What a migration file does to the schema, as checkable facts, in order:
    (key, should_exist). Keys: table:t, view:v, column:t.c, index:t.i,
    constraint:t.k, trigger:g. Also returns notes on statements the tool
    cannot check (data changes, MODIFY of a column type).
    """
    with open(os.path.join(MIGRATIONS_DIR, fname), encoding="utf-8") as fh:
        sql = _strip_comments(fh.read())
    facts: list[tuple[int, str, bool]] = []  # (position in file, key, should_exist)
    notes: list[str] = []
    I = re.IGNORECASE

    for m in re.finditer(r"CREATE\s+(?:TEMPORARY\s+)?TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+" + _ID, sql, I):
        if "TEMPORARY" not in m.group(0).upper():
            facts.append((m.start(), f"table:{m.group(1)}", True))
    for m in re.finditer(r"DROP\s+TABLE(?:\s+IF\s+EXISTS)?\s+([`\w\s,]+?)\s*;", sql, I):
        for t in re.findall(r"`?(\w+)`?", m.group(1)):
            facts.append((m.start(), f"table:{t}", False))
    for m in re.finditer(r"RENAME\s+TABLE\s+" + _ID + r"\s+TO\s+" + _ID, sql, I):
        facts += [(m.start(), f"table:{m.group(1)}", False), (m.start() + 1, f"table:{m.group(2)}", True)]
    for m in re.finditer(
        r"CREATE(?:\s+OR\s+REPLACE)?(?:\s+ALGORITHM\s*=\s*\w+)?(?:\s+DEFINER\s*=\s*\S+)?"
        r"(?:\s+SQL\s+SECURITY\s+\w+)?\s+VIEW\s+" + _ID, sql, I):
        facts.append((m.start(), f"view:{m.group(1)}", True))
    for m in re.finditer(r"DROP\s+VIEW(?:\s+IF\s+EXISTS)?\s+" + _ID, sql, I):
        facts.append((m.start(), f"view:{m.group(1)}", False))
    for m in re.finditer(r"CREATE\s+(?:DEFINER\s*=\s*\S+\s+)?TRIGGER\s+" + _ID, sql, I):
        facts.append((m.start(), f"trigger:{m.group(1)}", True))
    for m in re.finditer(r"DROP\s+TRIGGER(?:\s+IF\s+EXISTS)?\s+" + _ID, sql, I):
        facts.append((m.start(), f"trigger:{m.group(1)}", False))
    for m in re.finditer(r"CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+)?INDEX\s+" + _ID + r"\s+ON\s+" + _ID, sql, I):
        facts.append((m.start(), f"index:{m.group(2)}.{m.group(1)}", True))

    for alter in re.finditer(r"ALTER\s+TABLE\s+" + _ID + r"(.*?);", sql, I | re.DOTALL):
        t, body = alter.group(1), alter.group(2)
        for c in re.finditer(r"\bADD\s+(?:COLUMN\s+)?(?!" + _NOT_COLUMN + ")" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"column:{t}.{c.group(1)}", True))
        for c in re.finditer(r"\bDROP\s+(?:COLUMN\s+)?(?!" + _NOT_COLUMN + r")`?(\w+)`?", body, I):
            if c.group(1).upper() != "IF":
                facts.append((alter.start() + c.start(), f"column:{t}.{c.group(1)}", False))
        for c in re.finditer(r"\bCHANGE\s+(?:COLUMN\s+)?" + _ID + r"\s+" + _ID, body, I):
            if c.group(1).lower() != c.group(2).lower():
                facts.append((alter.start() + c.start(), f"column:{t}.{c.group(1)}", False))
            facts.append((alter.start() + c.start(), f"column:{t}.{c.group(2)}", True))
        for c in re.finditer(r"\bRENAME\s+COLUMN\s+" + _ID + r"\s+TO\s+" + _ID, body, I):
            facts += [(alter.start() + c.start(), f"column:{t}.{c.group(1)}", False), (alter.start() + c.start() + 1, f"column:{t}.{c.group(2)}", True)]
        for c in re.finditer(r"\bADD\s+(?:UNIQUE\s+|FULLTEXT\s+)?(?:INDEX|KEY)\s+" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"index:{t}.{c.group(1)}", True))
        for c in re.finditer(r"\bADD\s+UNIQUE\s+(?!INDEX|KEY)" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"index:{t}.{c.group(1)}", True))
        for c in re.finditer(r"\bADD\s+PRIMARY\s+KEY", body, I):
            facts.append((alter.start() + c.start(), f"index:{t}.PRIMARY", True))
        for c in re.finditer(r"\bDROP\s+(?:INDEX|KEY)\s+" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"index:{t}.{c.group(1)}", False))
        for c in re.finditer(r"\bADD\s+CONSTRAINT\s+" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"constraint:{t}.{c.group(1)}", True))
        for c in re.finditer(r"\bDROP\s+FOREIGN\s+KEY\s+" + _ID, body, I):
            facts.append((alter.start() + c.start(), f"constraint:{t}.{c.group(1)}", False))
        if re.search(r"\bMODIFY\b", body, I) or re.search(r"\bCHANGE\b", body, I):
            notes.append(f"{t}: a column's type/default/enum is changed (not checked)")

    for kw in ("INSERT", "UPDATE", "DELETE", "REPLACE INTO", "CALL", "PREPARE"):
        n = len(re.findall(r"(?:^|;)\s*" + kw + r"\b", sql, I | re.MULTILINE))
        if n:
            notes.append(f"{n} {kw} statement(s): data changes (not checked)")
    facts.sort(key=lambda f: f[0])
    return [(k, v) for _, k, v in facts], notes


def expected_after(num: str) -> dict[str, bool]:
    """The state of the keys `num` touches once migrations up to `num` have run."""
    files = migration_files()
    own = {k for k, _ in effects(files[num])[0]}
    state: dict[str, bool] = {}
    for n in sorted(files):
        if n > num:
            break
        for k, v in effects(files[n])[0]:
            if k in own:
                state[k] = v
    return state


def own_changes(num: str) -> dict[str, bool]:
    """
    The facts of `num` that differ from the state the earlier migrations left:
    the only ones whose presence on live says anything about `num` itself.
    A migration that only rebuilds what an earlier one made (052 re-creating
    048's triggers) has none, so the schema cannot tell whether it ran.
    """
    files = migration_files()
    after = expected_after(num)
    before: dict[str, bool] = {}
    for n in sorted(files):
        if n >= num:
            break
        for k, v in effects(files[n])[0]:
            if k in after:
                before[k] = v
    return {k: v for k, v in after.items() if before.get(k) != v}


def judge(num: str, have: set[str]) -> tuple[str, list[str], list[str]]:
    """
    ('applied' | 'not' | 'partly' | 'unknown', matching, not matching), from
    num's own changes. What it adds decides first: a 'gone' fact also holds when
    the thing was never made (079's dropped columns, while 078 is not live).
    """
    own = own_changes(num)
    adds = {k: v for k, v in own.items() if v} or own
    good = [f"{k} {'present' if v else 'gone'}" for k, v in adds.items() if (k.lower() in have) == v]
    missing = [f"{k} {'present' if v else 'gone'}" for k, v in adds.items() if (k.lower() in have) != v]
    if not adds:
        return "unknown", good, missing
    return ("applied" if not missing else "not" if not good else "partly"), good, missing


# ── reading live ────────────────────────────────────────────────────────────

def live_schema(cfg: dict, db: str) -> set[str]:
    """Every table, view, column, index, constraint and trigger on a live DB, as lower-case keys."""
    sql = (
        "SELECT CONCAT(IF(table_type='VIEW','view:','table:'), table_name) FROM information_schema.tables WHERE table_schema=DATABASE() "
        "UNION ALL SELECT CONCAT('column:', table_name, '.', column_name) FROM information_schema.columns WHERE table_schema=DATABASE() "
        "UNION ALL SELECT DISTINCT CONCAT('index:', table_name, '.', index_name) FROM information_schema.statistics WHERE table_schema=DATABASE() "
        "UNION ALL SELECT CONCAT('constraint:', table_name, '.', constraint_name) FROM information_schema.table_constraints WHERE table_schema=DATABASE() "
        "UNION ALL SELECT CONCAT('trigger:', trigger_name) FROM information_schema.triggers WHERE trigger_schema=DATABASE()"
    )
    p = ssh(cfg, mysql_prefix(cfg) + f"$MYSQL -N -B {q(db)} -e {q(sql)}\n")
    return {line.strip().lower() for line in p.stdout.splitlines() if line.strip()}


def compare(num: str, have: set[str]) -> tuple[list[str], list[str]]:
    """(matching, not matching) descriptions of num's facts against a live schema."""
    good, missing = [], []
    for key, should in expected_after(num).items():
        present = key.lower() in have
        text = f"{key} {'present' if should else 'gone'}"
        (good if present == should else missing).append(text)
    return good, missing


# ── docs/DB_MIGRATIONS.md ───────────────────────────────────────────────────

def _doc_sections() -> tuple[list[str], int, int, int]:
    with open(DOC, encoding="utf-8", newline="") as fh:
        lines = fh.read().replace("\r\n", "\n").split("\n")
    pend = next((i for i, l in enumerate(lines) if l.startswith("## Pending")), -1)
    applied = next((i for i, l in enumerate(lines) if l.startswith("## Applied to live")), -1)
    after = next((i for i, l in enumerate(lines) if i > applied and l.startswith("## ")), len(lines))
    if pend < 0 or applied < 0:
        raise DeployError("docs/DB_MIGRATIONS.md: cannot find the Pending / Applied to live sections")
    return lines, pend, applied, after


def applied_in_doc() -> set[str]:
    """Migration numbers the doc lists as live (the Applied log, plus the presumed-live 001-040)."""
    lines, _, applied, after = _doc_sections()
    nums = set()
    for l in lines[applied:after]:
        nums |= set(re.findall(r"`(\d{3})_\w+\.sql`", l))
    nums |= {f"{i:03d}" for i in range(1, 41)}
    return nums


def superseded_in_doc() -> set[str]:
    """Migration numbers whose Pending row says SUPERSEDED: never to be run."""
    lines, pend, applied, _ = _doc_sections()
    nums = set()
    for l in lines[pend:applied]:
        m = re.match(r"\| `(\d{3})_\w+\.sql` \|", l)
        if m and "SUPERSEDED" in l:
            nums.add(m.group(1))
    return nums


def mark_in_doc(fname: str, note: str) -> None:
    lines, pend, applied, after = _doc_sections()
    row = next((i for i in range(pend, applied) if lines[i].startswith(f"| `{fname}`")), None)
    if row is not None:
        del lines[row]
        applied -= 1; after -= 1
    last = max(i for i in range(applied, after) if lines[i].startswith("| "))
    lines.insert(last + 1, f"| {dt.date.today().isoformat()} | `{fname}` | {note} |")
    with open(DOC, encoding="utf-8", newline="") as fh:
        eol = "\r\n" if "\r\n" in fh.read() else "\n"
    with open(DOC, "w", encoding="utf-8", newline="") as fh:
        fh.write(eol.join(lines))


# ── commands ────────────────────────────────────────────────────────────────

def cmd_check(args) -> int:
    num, fname = resolve(args.migration)
    facts, notes = effects(fname)
    say(f"{fname}")
    for k, v in expected_after(num).items():
        say(f"  expects {k} {'present' if v else 'gone'}")
    for n in notes:
        say(f"  note    {n}")
    if not facts:
        warn("nothing here the tool can check on the schema")
    if args.local_only:
        return 0
    cfg = load_config()
    for db in cfg["databases"]:
        good, missing = compare(num, live_schema(cfg, db))
        say(f"\n{db}: {len(good)} of {len(good) + len(missing)} match")
        for m in missing:
            bad(m)
    return 0


def cmd_status(_args) -> int:
    cfg = load_config()
    files = migration_files()
    logged = applied_in_doc()
    gone = superseded_in_doc() - logged
    pending = [n for n in sorted(files) if n not in logged and n not in _MASTER_ONLY and n not in gone]
    say(f"{len(files)} migrations; {len(files) - len(pending) - len(gone & set(files))} in the Applied log "
        f"(or presumed live); {len(gone & set(files))} superseded (never run); {len(pending)} pending")
    for n in sorted(gone & set(files)):
        say(f"  superseded, skipped: {files[n]}")
    for db in cfg["databases"]:
        have = live_schema(cfg, db)
        say(f"\n{db}")
        for n in pending:
            state, good, missing = judge(n, have)
            total = len(good) + len(missing)
            verdict = {
                "unknown": "cannot tell from the schema (data only, or rebuilds what an earlier one made)",
                "applied": f"LOOKS APPLIED ({total}/{total} of its own changes) - confirm, then `mark`",
                "not": f"not applied (0/{total} of its own changes)",
                "partly": f"PARTLY ({len(good)}/{total}) - stop and look",
            }[state]
            say(f"  {files[n]:<55} {verdict}")
    say("\nOnly what a migration changes compared with the ones before it counts, and what it adds "
        "decides first. A later migration that undoes an earlier one can still make it look partial.")
    return 0


def cmd_backup(args) -> int:
    cfg = load_config()
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = cfg["server_backup_dir"]
    made = []
    for db in cfg["databases"]:
        path = f"{d}/{db}-{stamp}{'-' + args.label if args.label else ''}.sql.gz"
        say(f"Dumping {db} to {path} (a large DB takes several minutes)")
        p = ssh(cfg, mysql_prefix(cfg) + f"""
mkdir -p {q(d)}; chmod 700 {q(d)}
OUT={q(path)}
$MYSQLDUMP --single-transaction --quick --routines --triggers {q(db)} | gzip -6 > "$OUT.part"
gzip -t "$OUT.part"
zcat "$OUT.part" | tail -c 300 | grep "Dump completed" >/dev/null || {{ echo "dump did not finish"; exit 3; }}
mv "$OUT.part" "$OUT"; chmod 600 "$OUT"
stat -c %s "$OUT"
""", timeout=7200)
        size = int(p.stdout.strip().splitlines()[-1])
        ok(f"{path}: {size / 1048576:.0f} MB, gzip intact, dump finished")
        made.append(path)
        keep = int(cfg["server_backup_keep"])
        p = ssh(cfg, f"ls -1t {q(d)}/{q(db)}-*.sql.gz 2>/dev/null | tail -n +{keep + 1}\n", check=False)
        old = [l for l in p.stdout.splitlines() if l.strip()]
        if old:
            ssh(cfg, "".join(f"rm -f {q(o)}\n" for o in old))
            say(f"  removed {len(old)} older dump(s) of {db}; the newest {keep} stay")
    record("migrate.backup", "done", files=made)
    say("\nBackup: " + " ".join(made))
    return 0


def cmd_apply(args) -> int:
    cfg = load_config()
    num, fname = resolve(args.migration)
    rel = f"api/migrations/{fname}"
    app = cfg["app_path"]
    files = migration_files()

    say(f"Apply {fname}")
    if num in _MASTER_ONLY:
        raise DeployError(f"{fname} is for the master DB, not a tenant DB; run it by hand")
    logged = applied_in_doc()
    if num in logged:
        raise DeployError(f"{fname} is already in the Applied log of docs/DB_MIGRATIONS.md")
    gone = superseded_in_doc() - logged
    if num in gone:
        raise DeployError(f"{fname} is marked SUPERSEDED in docs/DB_MIGRATIONS.md: it must not be run")
    earlier = [files[n] for n in sorted(files)
               if n < num and n not in logged and n not in _MASTER_ONLY and n not in gone]
    if earlier and not args.out_of_order:
        raise DeployError("earlier migrations are still pending: " + ", ".join(earlier)
                          + "\n  Apply those first, or pass --out-of-order if the order is deliberate.")

    # 1. backup is fresh and real
    if not args.backup:
        raise DeployError("--backup <file> is required: run `python deploy/migrate.py backup` first")
    p = ssh(cfg, f"f={q(args.backup)}; test -s \"$f\" && find \"$f\" -mmin -360 | grep -q . && gzip -t \"$f\" && echo fresh\n", check=False)
    if "fresh" not in p.stdout:
        raise DeployError(f"backup {args.backup} is missing, empty, damaged, or older than 6 hours")
    ok(f"backup {args.backup} is under 6 hours old and intact")

    # 2. server file == this PC's file
    local_blob = git("hash-object", rel)
    p = ssh(cfg, f"cd {q(app)}; test -f {q(rel)} && git hash-object {q(rel)}\n", check=False)
    server_blob = p.stdout.strip()
    if not server_blob:
        raise DeployError(f"the server has no {rel} yet: deploy the code first (release.py pull)")
    if server_blob != local_blob:
        raise DeployError(f"the server's {rel} differs from this PC's; refusing to run it")
    ok("the server's file is identical to this PC's")

    facts, notes = effects(fname)
    results = {}
    for db in cfg["databases"]:
        # 3. live does not already have any of it
        good, missing = compare(num, live_schema(cfg, db))
        # Something it removes being absent already is normal (e.g. 079 drops what an
        # unapplied 078 would add); only things it creates count as "already there".
        good = [g for g in good if g.endswith(" present")]
        if facts and good and not args.allow_present:
            raise DeployError(
                f"{db} already has {len(good)} of {len(good) + len(missing)} of {fname}'s changes "
                f"({'all' if not missing else 'partly'}): {', '.join(good[:6])}\n"
                "  Do not run it again blindly. Look, then `mark` it (all) or fix it by hand (partly)."
            )
        ok(f"{db}: none of {fname}'s changes are there yet")

        # 4. run it; mysql stops at the first error
        say(f"Running {fname} on {db}")
        p = ssh(cfg, mysql_prefix(cfg) + f"cd {q(app)}\n$MYSQL --show-warnings {q(db)} < {q(rel)}\n", check=False, timeout=7200)
        output = (p.stdout + p.stderr).strip()
        if p.returncode != 0:
            record("migrate.apply", "failed", migration=fname, db=db, backup=args.backup, error=output[-2000:])
            raise DeployError(f"{fname} failed on {db}:\n{output}\n  Nothing more was run. The backup is {args.backup}.")
        if output:
            say(output)

        # 5. verify
        good, missing = compare(num, live_schema(cfg, db))
        for m in missing:
            bad(f"after running: {m}")
        verified = bool(facts) and not missing
        if facts and not missing:
            ok(f"{db}: all {len(good)} change(s) are on live")
        elif not facts:
            warn(f"{db}: ran without error; nothing the tool can check (needs your confirmation to mark)")
        results[db] = {"checked": len(good) + len(missing), "matching": len(good), "missing": missing}
        record("migrate.apply", "done" if not missing else "failed", migration=fname, db=db,
               backup=args.backup, verified=verified, checks=len(good) + len(missing), missing=missing,
               unchecked=notes, server_head=ssh(cfg, f"git -C {q(app)} rev-parse HEAD\n").stdout.strip())
        if missing:
            raise DeployError(f"{fname} ran but live does not match on {db}; stop and look. Backup: {args.backup}")

    for n in notes:
        warn(f"not checked by the tool: {n}")
    say(f"\nDone. Next: python deploy/migrate.py mark {num}")
    return 0


def cmd_mark(args) -> int:
    num, fname = resolve(args.migration)
    if num in applied_in_doc():
        raise DeployError(f"{fname} is already in the Applied log")
    cfg = load_config()
    facts, notes = effects(fname)
    applies = [e for e in ledger_entries() if e.get("action") == "migrate.apply" and e.get("migration") == fname]
    by_db = {db: next((e for e in reversed(applies) if e.get("db") == db), None) for db in cfg["databases"]}

    evidence = []
    for db in cfg["databases"]:
        e = by_db[db]
        if e and e.get("result") == "done" and (e.get("verified") or (not facts and args.user_confirmed)):
            evidence.append(f"{db}: run by the deploy tool {e['at'][:16]}, backup `{e['backup']}`")
            continue
        if not args.ran_by_hand:
            raise DeployError(f"no verified run of {fname} on {db} in the ledger. If it was run by hand, "
                              f'pass --ran-by-hand "<who/when>" and the tool will check live now.')
        good, missing = compare(num, live_schema(cfg, db))
        if missing:
            for m in missing:
                bad(m)
            raise DeployError(f"live {db} does not have all of {fname}'s changes; not marking")
        if not own_changes(num) and not args.user_confirmed:
            raise DeployError(f"live cannot show whether {fname} ran (data only, or it rebuilds what an earlier "
                              f"migration made); pass --user-confirmed once you have confirmed it")
        evidence.append(f"{db}: run by hand ({args.ran_by_hand}); checked {dt.date.today()}, {len(good)} change(s) present")

    note = "; ".join(evidence)
    if notes:
        note += ". Not checked by the tool: " + "; ".join(notes)
    if args.note:
        note += ". " + args.note
    mark_in_doc(fname, note.replace("|", "/"))
    record("migrate.mark", "done", migration=fname, evidence=evidence)
    ok(f"{fname} moved to 'Applied to live' in docs/DB_MIGRATIONS.md")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    c = sub.add_parser("check"); c.add_argument("migration"); c.add_argument("--local-only", action="store_true"); c.set_defaults(fn=cmd_check)
    b = sub.add_parser("backup"); b.add_argument("--label", default=""); b.set_defaults(fn=cmd_backup)
    a = sub.add_parser("apply")
    a.add_argument("migration"); a.add_argument("--backup")
    a.add_argument("--out-of-order", action="store_true")
    a.add_argument("--allow-present", action="store_true", help="run even if live has some changes (only for files written to be re-run)")
    a.set_defaults(fn=cmd_apply)
    m = sub.add_parser("mark")
    m.add_argument("migration"); m.add_argument("--ran-by-hand", default="")
    m.add_argument("--user-confirmed", action="store_true"); m.add_argument("--note", default="")
    m.set_defaults(fn=cmd_mark)
    args = ap.parse_args()
    if args.cmd == "backup" and args.label and not re.fullmatch(r"[\w-]{1,40}", args.label):
        raise DeployError("--label: letters, digits, - and _ only")
    return args.fn(args)


if __name__ == "__main__":
    main_wrapper(main)
