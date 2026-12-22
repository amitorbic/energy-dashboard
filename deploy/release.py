"""
Code: save, push, put on the server, build, restart, check, roll back.

  python deploy/release.py status                  # this PC, GitHub and the server side by side
  python deploy/release.py save -m "msg" FILE...   # commit these files after a key/name scan
  python deploy/release.py save -m "msg" --tracked # commit every change to already-tracked files
  python deploy/release.py push                    # send master to GitHub
  python deploy/release.py pull                    # server takes GitHub's master (fast-forward only)
  python deploy/release.py build                   # npm ci + npm run build on the server
  python deploy/release.py restart                 # pm2 restart, then health check
  python deploy/release.py health                  # health check only
  python deploy/release.py rollback --to <sha>     # server back to an earlier version, rebuild, restart

Nothing here runs `git push --force`, `git reset` on this PC, or deletes a branch.
The only `reset --hard` is `rollback`, on the server, to a version the ledger
recorded as live before, after checking the server has no edits of its own.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time

from common import (
    DeployError, bad, git, ledger_entries, load_config, main_wrapper, ok, q,
    record, run, say, ssh, warn,
)
from preflight import parse_added, _OLD_NAME, _SECRET_FILES, _SAFE_ENV_NAMES, _SECRET_PATTERNS


def server_head(cfg: dict) -> str:
    return ssh(cfg, f"git -C {q(cfg['app_path'])} rev-parse HEAD\n").stdout.strip()


def server_edits(cfg: dict) -> list[str]:
    p = ssh(cfg, f"git -C {q(cfg['app_path'])} status --porcelain --untracked-files=no\n")
    return [l for l in p.stdout.splitlines() if l.strip()]


def pm2_state(cfg: dict) -> list[dict]:
    """name/status/restarts/uptime only: `pm2 jlist` also holds each app's environment, keys included."""
    p = ssh(cfg, """pm2 jlist 2>/dev/null | python3 -c '
import json, sys, time
for a in json.load(sys.stdin):
    e = a.get("pm2_env", {})
    print(json.dumps({"name": a.get("name"), "status": e.get("status"),
                      "restarts": e.get("restart_time"),
                      "up_s": int(time.time() - e.get("pm_uptime", 0) / 1000) if e.get("pm_uptime") else None}))
'
""")
    return [json.loads(l) for l in p.stdout.splitlines() if l.strip().startswith("{")]


# ── commands ────────────────────────────────────────────────────────────────

def cmd_status(_args) -> int:
    cfg = load_config()
    run(["git", "fetch", "--quiet", cfg["remote"]], check=False)
    head = git("rev-parse", "HEAD")
    remote = git("rev-parse", f"{cfg['remote']}/{cfg['branch']}")
    live = server_head(cfg)
    say(f"this PC  {head[:8]}  {git('log', '-1', '--format=%s', head)}")
    say(f"GitHub   {remote[:8]}  {git('log', '-1', '--format=%s', remote)}")
    say(f"server   {live[:8]}  {git('log', '-1', '--format=%s', live, check=False) or '(not on this PC)'}")
    if live != remote:
        n = git("rev-list", "--count", f"{live}..{remote}", check=False)
        say(f"\nGitHub is {n} commit(s) ahead of the server")
    dirty = [l for l in git("status", "--porcelain").splitlines()]
    say(f"unsaved files on this PC: {len(dirty)}")
    edits = server_edits(cfg)
    (warn if edits else ok)(f"server has {len(edits)} file(s) edited by hand")
    say("\npm2")
    for a in pm2_state(cfg):
        say(f"  {a['name']:<34} {a['status']:<10} restarts {a['restarts']}")
    return 0


def _scan_staged() -> list[str]:
    problems = []
    for path in git("diff", "--cached", "--name-only", "--diff-filter=AM").splitlines():
        if _SECRET_FILES.search(path) and not _SAFE_ENV_NAMES.search(path):
            problems.append(f"secret-looking file: {path}")
        if path.endswith(".sql") and not path.startswith("api/migrations/"):
            problems.append(f"database dump: {path}")
    staged = parse_added(git("diff", "--cached", "--unified=0", "--no-color", "--no-ext-diff"))
    for path, lines in staged.items():
        for no, text in lines:
            # Name the place only: the matched text may be a real key.
            for label, pat in _SECRET_PATTERNS:
                if pat.search(text):
                    problems.append(f"{label} in {path}:{no}")
            if _OLD_NAME.search(text):
                problems.append(f"old company name in {path}:{no}")
    return problems


def cmd_save(args) -> int:
    cfg = load_config(need_server=False)
    if not args.files and not args.tracked:
        raise DeployError("name the files to save, or pass --tracked for every change to tracked files")
    if git("diff", "--cached", "--name-only"):
        raise DeployError("something is already staged; save it or unstage it first so this commit holds only what you name")
    if args.tracked:
        git("add", "-u")
    else:
        git("add", "--", *args.files)
    staged = git("diff", "--cached", "--name-only").splitlines()
    if not staged:
        raise DeployError("nothing to save")
    problems = _scan_staged()
    if problems:
        git("reset", "-q", "--", *staged)  # unstage only; the files themselves are untouched
        for p in problems:
            bad(p)
        record("release.save", "refused", files=staged, problems=problems)
        raise DeployError("not saved: fix the lines above (files were unstaged, not changed)")
    msg = args.message.strip()
    if args.coauthor:
        msg += f"\n\n{args.coauthor}"
    run(["git", "commit", "-q", "-F", "-"], input_text=msg)
    sha = git("rev-parse", "HEAD")
    record("release.save", "done", commit=sha, files=staged, branch=git("rev-parse", "--abbrev-ref", "HEAD"))
    ok(f"saved {len(staged)} file(s) as {sha[:8]}: {args.message.splitlines()[0]}")
    return 0


def cmd_push(_args) -> int:
    cfg = load_config(need_server=False)
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != cfg["branch"]:
        raise DeployError(f"on {branch}; the server deploys {cfg['branch']}")
    git("fetch", "--quiet", cfg["remote"])
    ref = f"{cfg['remote']}/{cfg['branch']}"
    if git("rev-list", "--count", f"HEAD..{ref}") != "0":
        raise DeployError(f"GitHub has commits this PC does not; nothing pushed. Run `git merge --ff-only {ref}` if they are yours")
    n = git("rev-list", "--count", f"{ref}..HEAD")
    if n == "0":
        ok("GitHub already has everything")
        return 0
    git("push", cfg["remote"], f"HEAD:refs/heads/{cfg['branch']}")
    record("release.push", "done", commit=git("rev-parse", "HEAD"), commits=int(n))
    ok(f"pushed {n} commit(s) to {ref}")
    if cfg.get("mirror_remote"):
        p = run(["git", "push", cfg["mirror_remote"], f"HEAD:refs/heads/{cfg['branch']}"], check=False)
        (ok if p.returncode == 0 else warn)(f"mirror {cfg['mirror_remote']}: {'pushed' if p.returncode == 0 else p.stderr.strip()[:200]}")
    return 0


def discard_server_edits(cfg: dict, paths: list[str]) -> None:
    """
    Undo hand edits to exactly these files on the server, only with the user's
    OK. The changes are first saved as a patch in the server backup folder, so
    nothing is lost. Every other hand edit still stops the pull.
    """
    edits = server_edits(cfg)
    unknown = [p for p in paths if not any(e.endswith(" " + p) for e in edits)]
    if unknown:
        raise DeployError("not edited on the server, nothing to undo: " + ", ".join(unknown))
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    patch = f"{cfg['server_backup_dir']}/server-edits-{stamp}.patch"
    files = " ".join(q(p) for p in paths)
    ssh(cfg, f"""cd {q(cfg['app_path'])}
mkdir -p {q(cfg['server_backup_dir'])}; chmod 700 {q(cfg['server_backup_dir'])}
git diff -- {files} > {q(patch)}
test -s {q(patch)}
git checkout -- {files}
""")
    record("release.discard_edits", "done", files=paths, saved_patch=patch)
    ok(f"undid the server's hand edits to {', '.join(paths)}; their changes are saved in {patch}")


def cmd_pull(args) -> int:
    cfg = load_config()
    app = cfg["app_path"]
    git("fetch", "--quiet", cfg["remote"])
    target = git("rev-parse", f"{cfg['remote']}/{cfg['branch']}")
    if git("rev-parse", "HEAD") != target:
        warn("this PC's HEAD is not what GitHub has; the server gets GitHub's version " + target[:8])
    if args.discard:
        discard_server_edits(cfg, args.discard)
    edits = server_edits(cfg)
    if edits:
        raise DeployError("the server has files edited by hand; not touching them:\n  " + "\n  ".join(edits)
                          + "\nTo undo one (only with the user's OK): release.py pull --discard <path>")
    before = server_head(cfg)
    if before == target:
        ok("the server already runs " + target[:8])
        return 0
    ssh(cfg, f"cd {q(app)}\ngit fetch --quiet {q(cfg['remote'])}\ngit merge --ff-only {q(cfg['remote'] + '/' + cfg['branch'])}\n")
    after = server_head(cfg)
    if after != target:
        record("release.pull", "failed", before=before, after=after, expected=target)
        raise DeployError(f"server is at {after[:8]}, expected {target[:8]}")
    changed = git("diff", "--name-only", f"{before}..{after}").splitlines()
    record("release.pull", "done", before=before, after=after, files=len(changed))
    ok(f"server moved {before[:8]} -> {after[:8]} ({len(changed)} file(s)); roll back with: release.py rollback --to {before[:8]}")
    if any(p.startswith("app/") for p in changed):
        say("  app/ changed: run `release.py build` before restart")
    reqs = [p for p in changed if p.endswith("requirements.txt") or p.endswith("package.json") and not p.startswith("app/")]
    for p in reqs:
        warn(f"{p} changed: new packages may need installing on the server by hand")
    return 0


def cmd_build(_args) -> int:
    cfg = load_config()
    say("Building the frontend on the server (several minutes)")
    p = ssh(cfg, f"cd {q(cfg['app_path'])}/app\nnpm ci --no-audit --no-fund 2>&1 | tail -5\nnpm run build 2>&1 | tail -25\n",
            check=False, timeout=3600)
    say(p.stdout.strip())
    if p.returncode != 0:
        record("release.build", "failed", server_head=server_head(cfg), output=p.stdout[-1500:] + p.stderr[-500:])
        raise DeployError("build failed; the running app was not restarted and still serves the old build files")
    record("release.build", "done", server_head=server_head(cfg))
    ok("frontend built")
    return 0


def _health(cfg: dict) -> bool:
    good = True
    state = {a["name"]: a for a in pm2_state(cfg)}
    for name in cfg["pm2_apps"]:
        a = state.get(name)
        if not a or a["status"] != "online":
            bad(f"{name}: {a['status'] if a else 'not in pm2'}"); good = False
    if good:
        first = {n: state[n]["restarts"] for n in cfg["pm2_apps"]}
        time.sleep(15)
        state = {a["name"]: a for a in pm2_state(cfg)}
        for n in cfg["pm2_apps"]:
            if state[n]["status"] != "online" or state[n]["restarts"] != first[n]:
                bad(f"{n} is restarting by itself (crash loop)"); good = False
            else:
                ok(f"{n} online and steady")
    if cfg.get("health_url"):
        p = ssh(cfg, f"curl -s -m 10 -o /dev/null -w '%{{http_code}}' {q(cfg['health_url'])}\n", check=False)
        code = p.stdout.strip()
        if code == "200":
            ok(f"{cfg['health_url']} answers 200")
        else:
            bad(f"{cfg['health_url']} answers {code or 'nothing'}"); good = False
    if not good:
        p = ssh(cfg, f"pm2 logs {q(cfg['pm2_apps'][0])} --lines 30 --nostream --err 2>&1 | tail -30\n", check=False)
        say("\nLast error lines:\n" + p.stdout)
    return good


def cmd_restart(_args) -> int:
    cfg = load_config()
    ssh(cfg, "pm2 restart " + " ".join(q(a) for a in cfg["pm2_apps"]) + " >/dev/null\n")
    time.sleep(5)
    good = _health(cfg)
    record("release.restart", "done" if good else "failed", server_head=server_head(cfg), healthy=good)
    if not good:
        last = _last_good(server_head(cfg))
        raise DeployError("the app is not healthy after restart" + (f"; roll back with: release.py rollback --to {last[:8]}" if last else ""))
    return 0


def cmd_health(_args) -> int:
    cfg = load_config()
    good = _health(cfg)
    record("release.health", "checked", server_head=server_head(cfg), healthy=good)
    return 0 if good else 1


def _last_good(current: str) -> str:
    for e in reversed(ledger_entries()):
        if e.get("action") == "release.pull" and e.get("result") == "done" and e.get("after") == current:
            return e.get("before", "")
    return ""


def cmd_rollback(args) -> int:
    cfg = load_config()
    target = git("rev-parse", args.to)
    known = {e.get(k) for e in ledger_entries() if e.get("action") in ("release.pull", "release.rollback") for k in ("before", "after", "to")}
    if target not in known and not args.any_version:
        raise DeployError(f"{target[:8]} was never recorded as live in the ledger; pass --any-version if you are sure")
    edits = server_edits(cfg)
    if edits:
        raise DeployError("the server has files edited by hand; not touching them:\n  " + "\n  ".join(edits))
    before = server_head(cfg)
    ssh(cfg, f"cd {q(cfg['app_path'])}\ngit cat-file -e {q(target)}^{{commit}}\ngit reset --hard {q(target)}\n")
    record("release.rollback", "done", before=before, to=target)
    ok(f"server code {before[:8]} -> {target[:8]}. Database changes are NOT undone (restore the backup for that).")
    cmd_build(args)
    return cmd_restart(args)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("save")
    s.add_argument("-m", "--message", required=True); s.add_argument("files", nargs="*")
    s.add_argument("--tracked", action="store_true"); s.add_argument("--coauthor", default="")
    s.set_defaults(fn=cmd_save)
    sub.add_parser("push").set_defaults(fn=cmd_push)
    pl = sub.add_parser("pull")
    pl.add_argument("--discard", action="append", default=[], metavar="PATH",
                    help="undo the server's hand edit to this file first (saved as a patch); repeatable")
    pl.set_defaults(fn=cmd_pull)
    sub.add_parser("build").set_defaults(fn=cmd_build)
    sub.add_parser("restart").set_defaults(fn=cmd_restart)
    sub.add_parser("health").set_defaults(fn=cmd_health)
    r = sub.add_parser("rollback"); r.add_argument("--to", required=True); r.add_argument("--any-version", action="store_true")
    r.set_defaults(fn=cmd_rollback)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    main_wrapper(main)
