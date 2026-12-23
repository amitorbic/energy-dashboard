"""
Shared helpers for the deploy tools.

Every deploy tool is plain Python with no outside packages and no AI API:
it uses the `git` and `ssh` programs already on this PC, and `mysql`,
`mysqldump`, `npm` and `pm2` on the server.

Settings live in deploy/config.json (not committed; copy
deploy/config.example.json). Every action that changes something is written
to deploy/ledger.jsonl. Each line carries the hash of the line before it, so
a removed or altered line shows up in `python deploy/ledger.py verify`.
"""

from __future__ import annotations

import datetime as _dt
import getpass
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY_DIR = os.path.join(ROOT, "deploy")
CONFIG_PATH = os.path.join(DEPLOY_DIR, "config.json")
LEDGER_PATH = os.path.join(DEPLOY_DIR, "ledger.jsonl")
MIGRATIONS_DIR = os.path.join(ROOT, "api", "migrations")

DEFAULTS = {
    "ssh_target": "",                 # e.g. root@203.0.113.10
    "app_path": "/var/www/energyapp",
    "branch": "master",
    "remote": "origin",
    "databases": ["energyapp"],       # every live DB a migration must reach
    "db_auth": "env_file",            # env_file: DB_USER/DB_PASSWORD from <app_path>/api/.env; socket: mysql as the ssh user
    "pm2_apps": ["energyapp-api", "energyapp-frontend"],
    "health_url": "http://127.0.0.1:8002/health",
    "server_backup_dir": "/root/deploy-backups",
    "server_backup_keep": 5,          # newest DB dumps kept on the server
    "local_backup_dirs": [],          # e.g. ["D:/orbic-backups"]: a USB drive or synced folder
    "mirror_remote": "",              # a second git host, e.g. "mirror"
}


# ── output ──────────────────────────────────────────────────────────────────

class DeployError(Exception):
    """A check failed or a step could not finish. The tool stops here."""


# Server output (e.g. the Next.js route tree: ├ └) can hold characters a
# Windows console's code page (cp1252) cannot show. Print a "?" for those
# instead of stopping the tool with UnicodeEncodeError.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass


def say(msg: str = "") -> None:
    print(msg, flush=True)


def ok(msg: str) -> None:
    say(f"  PASS  {msg}")


def warn(msg: str) -> None:
    say(f"  WARN  {msg}")


def bad(msg: str) -> None:
    say(f"  FAIL  {msg}")


def main_wrapper(fn) -> None:
    try:
        code = fn()
    except DeployError as e:
        say(f"\nSTOPPED: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        say("\nSTOPPED: interrupted")
        sys.exit(130)
    sys.exit(code or 0)


# ── config ──────────────────────────────────────────────────────────────────

def load_config(need_server: bool = True) -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    if need_server and not cfg["ssh_target"]:
        raise DeployError(
            "No server set. Copy deploy/config.example.json to deploy/config.json "
            "and fill in ssh_target (for example root@<server-ip>)."
        )
    return cfg


# ── local commands ──────────────────────────────────────────────────────────

def run(args: list[str], *, cwd: str = ROOT, check: bool = True,
        input_text: str | None = None, timeout: int | None = 600) -> subprocess.CompletedProcess:
    exe = shutil.which(args[0])  # Windows: npx -> npx.cmd
    if not exe:
        raise DeployError(f"`{args[0]}` is not installed or not on PATH")
    p = subprocess.run(
        [exe, *args[1:]], cwd=cwd, input=input_text.encode("utf-8") if input_text is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    p.stdout = p.stdout.decode("utf-8", "replace")  # type: ignore[assignment]
    p.stderr = p.stderr.decode("utf-8", "replace")  # type: ignore[assignment]
    if check and p.returncode != 0:
        raise DeployError(
            f"`{' '.join(args)}` failed ({p.returncode}):\n{(p.stderr or p.stdout).strip()}"
        )
    return p


def git(*args: str, check: bool = True) -> str:
    return run(["git", *args], check=check).stdout.strip()


# ── server commands ─────────────────────────────────────────────────────────

def ssh(cfg: dict, script: str, *, check: bool = True, timeout: int = 1800) -> subprocess.CompletedProcess:
    """
    Run a bash script on the server. The script goes over stdin, so nothing
    in it shows on the server's process list. BatchMode: never waits on a
    password prompt; a missing key fails at once.
    """
    body = "set -euo pipefail\n" + script.replace("\r\n", "\n")
    p = run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
         cfg["ssh_target"], "bash -s"],
        input_text=body, check=False, timeout=timeout,
    )
    if check and p.returncode != 0:
        raise DeployError(f"Server step failed ({p.returncode}):\n{(p.stderr + p.stdout).strip()}")
    return p


def q(value: str) -> str:
    return shlex.quote(str(value))


def mysql_prefix(cfg: dict) -> str:
    """
    Bash lines that define `MYSQL` and `MYSQLDUMP` on the server. With
    env_file, the password goes into a temporary 600-mode option file that is
    deleted on exit, never onto a command line.
    """
    if cfg["db_auth"] == "socket":
        return 'MYSQL="mysql"; MYSQLDUMP="mysqldump"\n'
    env = f"{cfg['app_path']}/api/.env"
    return f"""
ENVF={q(env)}
getv() {{ {{ grep -E "^$1=" "$ENVF" || true; }} | tail -1 | cut -d= -f2- | sed -e 's/^["'\\'']//' -e 's/["'\\'']$//'; }}
DBU=$(getv DB_USER); DBH=$(getv DB_HOST); DBH=${{DBH:-localhost}}
# The live .env keeps the password URL-encoded (%xx); the app decodes it the same way.
DBP=$(getv DB_PASSWORD | python3 -c 'import sys, urllib.parse; sys.stdout.write(urllib.parse.unquote(sys.stdin.read().rstrip("\\n")))')
CNF=$(mktemp); chmod 600 "$CNF"; trap 'rm -f "$CNF"' EXIT
BS='\\'; DQ='"'; DBP=${{DBP//"$BS"/"$BS$BS"}}; DBP=${{DBP//"$DQ"/"$BS$DQ"}}
printf '[client]\\nuser=%s\\npassword="%s"\\nhost=%s\\n' "$DBU" "$DBP" "$DBH" > "$CNF"
MYSQL="mysql --defaults-extra-file=$CNF"; MYSQLDUMP="mysqldump --defaults-extra-file=$CNF"
"""


def server_query(cfg: dict, db: str, sql: str) -> list[list[str]]:
    """Run one read-only query on a live DB; rows as lists of strings."""
    p = ssh(cfg, mysql_prefix(cfg) + f'$MYSQL -N -B {q(db)} -e {q(sql)}\n')
    return [line.split("\t") for line in p.stdout.splitlines() if line.strip()]


# ── ledger ──────────────────────────────────────────────────────────────────

def _line_hash(prev: str, entry: dict) -> str:
    body = json.dumps(entry, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256((prev + body).encode("utf-8")).hexdigest()


def ledger_tail_hash() -> str:
    if not os.path.exists(LEDGER_PATH):
        return "0" * 64
    last = ""
    with open(LEDGER_PATH, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                last = line
    return json.loads(last)["hash"] if last else "0" * 64


def record(action: str, result: str, **details) -> dict:
    """Append one entry to the ledger. result: done | failed | refused | checked."""
    entry = {
        "at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "by": getpass.getuser(),
        "action": action,
        "result": result,
        **details,
    }
    prev = ledger_tail_hash()
    entry = {**entry, "prev": prev}
    entry["hash"] = _line_hash(prev, {k: v for k, v in entry.items() if k != "hash"})
    with open(LEDGER_PATH, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def ledger_entries() -> list[dict]:
    if not os.path.exists(LEDGER_PATH):
        return []
    with open(LEDGER_PATH, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
