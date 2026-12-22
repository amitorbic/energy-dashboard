"""
Copies of the work that do not depend on GitHub or on this PC staying healthy.

  python deploy/backup.py code          # full git history as one file (git bundle) in each backup folder
  python deploy/backup.py wip           # unsaved and new files (not yet in git) as a zip
  python deploy/backup.py db            # copy the newest live DB dump from the server down to the backup folders
  python deploy/backup.py restore-test  # rebuild the code from the newest bundle and compare it with this PC
  python deploy/backup.py all           # code + wip + mirror push, for a nightly scheduled run

Nightly backup to the home server (home_backup in deploy/config.json; see
"Nightly backup" in docs/DEPLOY.md):
  python deploy/backup.py setup-home [--schedule --user-ok "<words>"]  # collector + keys on the home server
  python deploy/backup.py setup-vps --user-ok "<words>"   # nightly dump job + dump-only key on the VPS
  python deploy/backup.py setup-pc --user-ok "<words>"    # drop-only key + nightly task on this PC
  python deploy/backup.py send-wip      # send unsaved work to the home server now (the nightly task runs this)
  python deploy/backup.py run-home      # run the home server's nightly collector now
  python deploy/backup.py home-status   # what last night's backup did
  python deploy/backup.py vps-dump-now  # make tonight's VPS dump now

Backup folders: local_backup_dirs in deploy/config.json. Use at least one
that is not this PC's disk: a USB drive, or a folder synced to cloud storage
that keeps old versions of files.
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

from common import (
    ROOT, DeployError, git, load_config, main_wrapper, mysql_prefix, ok, q, record, run, say, ssh, warn,
)

KEEP = 14  # newest bundles / zips kept per folder


def _dirs(cfg: dict) -> list[str]:
    dirs = [d for d in cfg.get("local_backup_dirs", []) if d]
    if not dirs:
        raise DeployError("no local_backup_dirs in deploy/config.json; add a USB drive or synced folder")
    usable = []
    for d in dirs:
        try:
            os.makedirs(d, exist_ok=True)
            usable.append(d)
        except OSError as e:
            warn(f"{d}: {e}")
    if not usable:
        raise DeployError("none of the backup folders can be written to (is the drive plugged in?)")
    return usable


def _prune(folder: str, pattern: str) -> None:
    files = sorted(glob.glob(os.path.join(folder, pattern)), key=os.path.getmtime, reverse=True)
    for f in files[KEEP:]:
        os.remove(f)


def cmd_code(cfg: dict) -> list[str]:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    tmp = os.path.join(tempfile.gettempdir(), f"orbic-{stamp}.bundle")
    git("bundle", "create", tmp, "--all")
    run(["git", "bundle", "verify", tmp])
    made = []
    for d in _dirs(cfg):
        dest = os.path.join(d, os.path.basename(tmp))
        shutil.copy2(tmp, dest)
        made.append(dest)
        _prune(d, "orbic-*.bundle")
        ok(f"{dest} ({os.path.getsize(dest) // 1048576} MB, verified)")
    os.remove(tmp)
    record("backup.code", "done", files=made, head=git("rev-parse", "HEAD"))
    return made


def cmd_wip(cfg: dict) -> list[str]:
    files = [f for f in git("ls-files", "-m", "-o", "--exclude-standard", "-z").split("\0")
             if f and not f.startswith(".claude/worktrees/") and os.path.isfile(os.path.join(ROOT, f))]
    if not files:
        ok("no unsaved work to back up")
        return []
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    made = []
    for d in _dirs(cfg):
        dest = os.path.join(d, f"orbic-wip-{stamp}.zip")
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(os.path.join(ROOT, f), f)
        with zipfile.ZipFile(dest) as z:
            if z.testzip() is not None:
                raise DeployError(f"{dest} is damaged")
        made.append(dest)
        _prune(d, "orbic-wip-*.zip")
        ok(f"{dest}: {len(files)} file(s), {os.path.getsize(dest) // 1048576} MB")
    record("backup.wip", "done", files=made, count=len(files))
    return made


def cmd_db(cfg: dict) -> list[str]:
    cfg_s = load_config()
    made = []
    for db in cfg_s["databases"]:
        p = ssh(cfg_s, f"ls -1t {q(cfg_s['server_backup_dir'])}/{q(db)}-*.sql.gz 2>/dev/null | head -1\n", check=False)
        newest = p.stdout.strip()
        if not newest:
            raise DeployError(f"no dump of {db} on the server; run `python deploy/migrate.py backup` first")
        for d in _dirs(cfg):
            dest = os.path.join(d, os.path.basename(newest))
            say(f"Copying {newest} to {dest}")
            run(["scp", "-o", "BatchMode=yes", "-q", f"{cfg_s['ssh_target']}:{newest}", dest], timeout=14400)
            ok(f"{dest} ({os.path.getsize(dest) // 1048576} MB)")
            made.append(dest)
            _prune(d, f"{db}-*.sql.gz")
    record("backup.db", "done", files=made)
    return made


def cmd_restore_test(cfg: dict) -> int:
    for d in _dirs(cfg):
        bundles = sorted(glob.glob(os.path.join(d, "orbic-*.bundle")), key=os.path.getmtime)
        if not bundles:
            warn(f"{d}: no bundle"); continue
        newest = bundles[-1]
        tmp = tempfile.mkdtemp(prefix="orbic-restore-")
        try:
            run(["git", "clone", "-q", "--no-checkout", newest, tmp])
            got = run(["git", "-C", tmp, "rev-parse", f"refs/remotes/origin/{cfg['branch']}"]).stdout.strip()
            want = git("rev-parse", cfg["branch"])
            if got == want:
                ok(f"{newest}: restores to {got[:8]}, the same as this PC's {cfg['branch']}")
            else:
                warn(f"{newest}: restores to {got[:8]}; this PC's {cfg['branch']} is {want[:8]} (bundle is older)")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    record("backup.restore_test", "checked")
    return 0


# ── nightly backup to the home server ────────────────────────────────────────

HERE = os.path.dirname(os.path.abspath(__file__))
WIP_KEY = os.path.join(os.path.expanduser("~"), ".ssh", "orbic_wip")
TASK_NAME = "ORBIC nightly unsaved-work backup"
# GitHub's published ed25519 host key (docs.github.com, "GitHub's SSH key fingerprints")
GITHUB_HOST_KEY = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
VPS_DUMP_HOUR_UTC = "30 19"   # 19:30 UTC = 01:00 India
HOME_HOUR = "0 3"             # 03:00 home server time
PC_HOUR = "23:00"             # this PC; a missed run starts when the PC is next on


def _hb(cfg: dict) -> dict:
    hb = cfg.get("home_backup") or {}
    if not hb.get("ssh_target"):
        raise DeployError("no home_backup.ssh_target in deploy/config.json")
    return {"root": "/mnt/backup/orbic", **hb}


def _home_ssh(cfg: dict, script: str, *, key: str | None = None, check: bool = True,
              timeout: int = 600, raw_cmd: str = "bash -s", data: bytes | None = None):
    """Run a script (or, with a restricted key, one allowed word) on the home server."""
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    if key:
        args += ["-i", key, "-o", "IdentitiesOnly=yes"]
    args += [_hb(cfg)["ssh_target"], raw_cmd]
    body = data if data is not None else ("set -euo pipefail\n" + script.replace("\r\n", "\n")).encode()
    p = subprocess.run(args, input=body, capture_output=True, timeout=timeout)
    out, err = p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")
    if check and p.returncode != 0:
        raise DeployError(f"Home server step failed ({p.returncode}):\n{(err + out).strip()}")
    return p.returncode, out, err


def _template(path: str, subs: dict) -> str:
    with open(os.path.join(HERE, path), encoding="utf-8") as fh:
        text = fh.read().replace("\r\n", "\n")
    for k, v in subs.items():
        text = text.replace(f"@@{k}@@", v)
    if "@@" in text:
        raise DeployError(f"{path}: a placeholder was left unfilled")
    if "ORBIC_EOF" in text:
        raise DeployError(f"{path} contains the upload marker")
    return text


def _upload(dest: str, text: str, mode: str) -> str:
    return f"cat > {q(dest)}.new <<'ORBIC_EOF'\n{text}ORBIC_EOF\nchmod {mode} {q(dest)}.new; mv {q(dest)}.new {q(dest)}\n"


def _repo_ssh_url(cfg: dict) -> str:
    url = git("remote", "get-url", cfg.get("remote", "origin"))
    m = re.match(r"https://github\.com/([^/]+)/([^/]+?)(\.git)?$", url) or re.match(r"git@github\.com:([^/]+)/([^/]+?)(\.git)?$", url)
    if not m:
        raise DeployError(f"remote is not a GitHub repo: {url}")
    return f"git@github.com:{m.group(1)}/{m.group(2)}.git"


def _need_ok(args) -> str:
    if not (args.user_ok or "").strip():
        raise DeployError("this changes another machine's settings: pass --user-ok with the user's own words of approval")
    return args.user_ok.strip()


def cmd_setup_home(cfg: dict, args) -> int:
    hb = _hb(cfg)
    vps_host = run(["ssh-keygen", "-F", cfg["ssh_target"].split("@")[-1]], check=False).stdout
    vps_lines = [l for l in vps_host.splitlines() if l and not l.startswith("#")]
    if not vps_lines:
        raise DeployError("this PC has no saved host key for the VPS; connect once first")
    subs = {"VPS": cfg["ssh_target"], "REPO": _repo_ssh_url(cfg), "DB": cfg["databases"][0]}
    script = f"""
mountpoint -q /mnt/backup || {{ echo "/mnt/backup is not mounted" >&2; exit 3; }}
D="$HOME/orbic-backup"; mkdir -p "$D/keys"; chmod 700 "$D" "$D/keys"
mkdir -p {q(hb['root'])}; chmod 700 {q(hb['root'])}
[ -f "$D/keys/vps_dump" ]  || ssh-keygen -q -t ed25519 -N '' -C 'homeserver-orbic-vps-dump'  -f "$D/keys/vps_dump"
[ -f "$D/keys/github_ro" ] || ssh-keygen -q -t ed25519 -N '' -C 'homeserver-orbic-github-ro' -f "$D/keys/github_ro"
KH="$HOME/.ssh/known_hosts"; touch "$KH"; chmod 600 "$KH"
grep -qF {q(GITHUB_HOST_KEY.split()[2])} "$KH" || echo {q(GITHUB_HOST_KEY)} >> "$KH"
{''.join(f'grep -qF {q(l.split()[2])} "$KH" || echo {q(l)} >> "$KH"' + chr(10) for l in vps_lines)}
"""
    for name, mode in (("orbic-backup.sh", "700"), ("receive-wip.sh", "700")):
        text = _template(f"home/{name}", subs)
        script += f'cat > "$D/{name}.new" <<\'ORBIC_EOF\'\n{text}ORBIC_EOF\nchmod {mode} "$D/{name}.new"; mv "$D/{name}.new" "$D/{name}"\nbash -n "$D/{name}"\n'
    scheduled = False
    if args.schedule:
        words = _need_ok(args)
        script += f"""( crontab -l 2>/dev/null | grep -v 'orbic-backup/orbic-backup.sh' || true
  echo '{HOME_HOUR} * * * $HOME/orbic-backup/orbic-backup.sh >/dev/null 2>&1' ) | crontab -
crontab -l | grep -c orbic-backup.sh
"""
        scheduled = True
    script += 'echo "PUB vps_dump  $(cat "$D/keys/vps_dump.pub")"; echo "PUB github_ro $(cat "$D/keys/github_ro.pub")"\n'
    _, out, _ = _home_ssh(cfg, script)
    for line in out.splitlines():
        if line.startswith("PUB "):
            say(line[4:])
    ok("collector and receiver installed in ~/orbic-backup on the home server" + ("; nightly run scheduled at 03:00" if scheduled else " (not scheduled)"))
    record("backup.setup_home", "done", target=hb["ssh_target"], scheduled=scheduled,
           **({"user_ok": args.user_ok} if scheduled else {}))
    return 0


def _home_pub(cfg: dict, name: str) -> str:
    _, out, _ = _home_ssh(cfg, f'cat "$HOME/orbic-backup/keys/{name}.pub"\n')
    pub = out.strip()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ [\w.-]+", pub):
        raise DeployError(f"unexpected public key from the home server: {pub[:40]}")
    return pub


def cmd_setup_vps(cfg: dict, args) -> int:
    words = _need_ok(args)
    pub = _home_pub(cfg, "vps_dump")
    db = cfg["databases"][0]
    dump = _template("server/vps-nightly-dump.sh", {"DB": db, "MYSQL_PREFIX": mysql_prefix(cfg).strip("\n")})
    send = _template("server/vps-send-dump.sh", {"DB": db})
    line = f'restrict,command="/usr/local/sbin/orbic-send-dump" {pub}'
    tag = pub.split()[-1]
    cron = (f"SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
            f"{VPS_DUMP_HOUR_UTC} * * * root /usr/local/sbin/orbic-nightly-dump >/dev/null 2>&1\n")
    script = (_upload("/usr/local/sbin/orbic-nightly-dump", dump, "700")
              + _upload("/usr/local/sbin/orbic-send-dump", send, "755")
              + "bash -n /usr/local/sbin/orbic-nightly-dump; bash -n /usr/local/sbin/orbic-send-dump\n"
              + f"""AK=/root/.ssh/authorized_keys; cp -p "$AK" "$AK.before-orbic-backup.$(date +%Y%m%d%H%M%S)"
{{ grep -vF {q(tag)} "$AK" || true; echo {q(line)}; }} > "$AK.new"; chmod 600 "$AK.new"; mv "$AK.new" "$AK"
grep -c {q(tag)} "$AK"
"""
              + _upload("/etc/cron.d/orbic-nightly-dump", cron, "644"))
    ssh(cfg, script)
    ok("VPS: nightly dump at 19:30 UTC (01:00 India), keeps one dump; home server key can only fetch it")
    record("backup.setup_vps", "done", key=tag, user_ok=words,
           files=["/usr/local/sbin/orbic-nightly-dump", "/usr/local/sbin/orbic-send-dump", "/etc/cron.d/orbic-nightly-dump", "/root/.ssh/authorized_keys (one restricted line)"])
    return 0


def cmd_setup_pc(cfg: dict, args) -> int:
    words = _need_ok(args)
    if not os.path.exists(WIP_KEY):
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pc-orbic-wip-drop", "-f", WIP_KEY])
    with open(WIP_KEY + ".pub", encoding="utf-8") as fh:
        pub = fh.read().strip()
    line = f'restrict,command="/home/{_hb(cfg)["ssh_target"].split("@")[0]}/orbic-backup/receive-wip.sh" {pub}'
    _home_ssh(cfg, f"""AK="$HOME/.ssh/authorized_keys"; cp -p "$AK" "$AK.before-orbic-wip.$(date +%Y%m%d%H%M%S)"
{{ grep -vF 'pc-orbic-wip-drop' "$AK" || true; echo {q(line)}; }} > "$AK.new"; chmod 600 "$AK.new"; mv "$AK.new" "$AK"
""")
    py = os.path.join(os.path.dirname(os.sys.executable), "python.exe")
    ps = f"""
$a = New-ScheduledTaskAction -Execute '{py}' -Argument '"{os.path.join(HERE, 'backup.py')}" send-wip' -WorkingDirectory '{ROOT}'
$t = New-ScheduledTaskTrigger -Daily -At {PC_HOUR}
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $s -Force | Out-Null
(Get-ScheduledTask -TaskName '{TASK_NAME}').State
"""
    p = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps])
    ok(f"this PC: '{TASK_NAME}' daily at {PC_HOUR}, runs late if the PC was off ({p.stdout.strip()})")
    record("backup.setup_pc", "done", task=TASK_NAME, key="pc-orbic-wip-drop", user_ok=words)
    return 0


def cmd_send_wip(cfg: dict) -> int:
    files = [f for f in git("ls-files", "-m", "-o", "--exclude-standard", "-z").split("\0")
             if f and not f.startswith(".claude/worktrees/") and os.path.isfile(os.path.join(ROOT, f))]
    if not files:
        ok("no unsaved work to send"); record("backup.send_wip", "checked", count=0); return 0
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("HEAD.txt", git("rev-parse", "HEAD") + "\n")
        for f in files:
            z.write(os.path.join(ROOT, f), f)
    data = buf.getvalue()
    try:
        rc, out, err = _home_ssh(cfg, "", key=WIP_KEY, raw_cmd="put-wip", data=data, check=False, timeout=1800)
    except subprocess.TimeoutExpired:
        rc, out, err = 124, "", "timed out"
    if rc != 0:
        record("backup.send_wip", "failed", count=len(files), error=(err or out).strip()[:200])
        raise DeployError(f"home server refused or unreachable: {(err or out).strip()[:300]}")
    ok(f"{len(files)} file(s), {len(data) // 1024} KB: {out.strip()}")
    record("backup.send_wip", "done", count=len(files), bytes=len(data), stored=out.strip())
    return 0


def cmd_home_status(cfg: dict) -> int:
    key = WIP_KEY if os.path.exists(WIP_KEY) else None
    rc, out, err = _home_ssh(cfg, "", key=key, raw_cmd="status", data=b"", check=False) if key else \
        _home_ssh(cfg, f'cat {q(_hb(cfg)["root"])}/status.txt 2>/dev/null || echo "no nightly run yet"\n', check=False)
    say(out.strip() or err.strip())
    return 0 if "RESULT OK" in out else 1


def cmd_vps_dump_now(cfg: dict) -> int:
    say("Running the VPS nightly dump now, at low priority (about 10-20 minutes)...")
    p = ssh(cfg, "/usr/local/sbin/orbic-nightly-dump || true\ncat /root/deploy-backups/nightly/last-run.txt\n", timeout=7200)
    say(p.stdout.strip())
    good = " ok " in p.stdout
    record("backup.vps_dump_now", "done" if good else "failed", result_line=p.stdout.strip()[-200:])
    return 0 if good else 1


def cmd_run_home(cfg: dict) -> int:
    say("Running the home server's nightly collector now (the database download can take several minutes)...")
    rc, out, err = _home_ssh(cfg, '"$HOME/orbic-backup/orbic-backup.sh"; cat ' + q(_hb(cfg)["root"]) + "/status.txt\n",
                             check=False, timeout=7200)
    say(out.strip()[-3000:] or err.strip())
    record("backup.run_home", "done" if "RESULT OK" in out else "failed")
    return 0 if "RESULT OK" in out else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["code", "wip", "db", "restore-test", "all", "setup-home", "setup-vps",
                                     "setup-pc", "send-wip", "run-home", "home-status", "vps-dump-now"])
    ap.add_argument("--schedule", action="store_true", help="setup-home: also add the 03:00 nightly run")
    ap.add_argument("--user-ok", help="the user's own words approving a change to another machine")
    args = ap.parse_args()
    home_cmds = {"setup-home": lambda c: cmd_setup_home(c, args), "setup-vps": lambda c: cmd_setup_vps(c, args),
                 "setup-pc": lambda c: cmd_setup_pc(c, args), "send-wip": cmd_send_wip,
                 "run-home": cmd_run_home, "home-status": cmd_home_status, "vps-dump-now": cmd_vps_dump_now}
    if args.what in home_cmds:
        return home_cmds[args.what](load_config(need_server=args.what in ("setup-home", "setup-vps", "vps-dump-now")))
    cfg = load_config(need_server=False)
    if args.what == "code":
        cmd_code(cfg)
    elif args.what == "wip":
        cmd_wip(cfg)
    elif args.what == "db":
        cmd_db(cfg)
    elif args.what == "restore-test":
        return cmd_restore_test(cfg)
    else:
        cmd_code(cfg)
        cmd_wip(cfg)
        if cfg.get("mirror_remote"):
            p = run(["git", "push", "--quiet", cfg["mirror_remote"], "--all"], check=False)
            (ok if p.returncode == 0 else warn)(f"mirror {cfg['mirror_remote']}: {'up to date' if p.returncode == 0 else p.stderr.strip()[:200]}")
        else:
            warn("no mirror_remote set: GitHub is the only online copy")
    return 0


if __name__ == "__main__":
    main_wrapper(main)
