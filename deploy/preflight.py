"""
Auditor checks before anything goes live. Read-only: changes nothing.

  python deploy/preflight.py                 # compare HEAD with what the server runs
  python deploy/preflight.py --base <sha>    # compare with a given version (no server needed)
  python deploy/preflight.py --tests         # also run the API tests

Checks the changes going live (base..HEAD) for: unsaved work, keys and
passwords, secret files, the old company name, edited old migrations,
migrations missing from docs/DB_MIGRATIONS.md, Python that does not
compile, TypeScript errors, and very large files.

Exit code 0 = every check passed (warnings allowed), 1 = at least one FAIL.
"""

from __future__ import annotations

import argparse
import os
import re

from common import (
    MIGRATIONS_DIR, ROOT, DeployError, bad, git, load_config, main_wrapper, ok, q,
    record, run, say, ssh, warn,
)

# Built from parts so this file does not trip its own check.
_OLD_NAME = re.compile("ameri" + r"\s*" + "power", re.IGNORECASE)

_SECRET_PATTERNS = [
    ("API key (sk-...)", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |)PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{40,})")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Cartesia/other key", re.compile(r"\bsk_car_[A-Za-z0-9]{16,}")),
]
_MAYBE_SECRET = re.compile(
    r"""(?i)\b(password|passwd|secret|api_?key|token)\b\s*[:=]\s*["']([^"'\s{}<>$]{8,})["']"""
)
_SECRET_FILES = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|id_rsa|id_ed25519|[^/]+\.pem|[^/]+\.key|[^/]+\.p12|[^/]+\.bundle)$",
    re.IGNORECASE,
)
_SAFE_ENV_NAMES = re.compile(r"\.env\.(example|sample|template)$", re.IGNORECASE)
_BIG_FILE = 5 * 1024 * 1024


class Report:
    def __init__(self) -> None:
        self.fails: list[str] = []
        self.warns: list[str] = []

    def passed(self, msg: str) -> None:
        ok(msg)

    def fail(self, msg: str) -> None:
        bad(msg); self.fails.append(msg)

    def warning(self, msg: str) -> None:
        warn(msg); self.warns.append(msg)


def live_sha(cfg: dict) -> str:
    p = ssh(cfg, f"git -C {q(cfg['app_path'])} rev-parse HEAD\n")
    return p.stdout.strip()


def added_lines(base: str) -> dict[str, list[tuple[int, str]]]:
    """{path: [(line_no, text)]} for every line added in base..HEAD."""
    return parse_added(git("diff", "--unified=0", "--no-color", "--no-ext-diff", f"{base}..HEAD"))


def parse_added(out: str) -> dict[str, list[tuple[int, str]]]:
    files: dict[str, list[tuple[int, str]]] = {}
    path, line_no = None, 0
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            line_no = int(m.group(1)) if m else 0
        elif path and line.startswith("+"):
            files.setdefault(path, []).append((line_no, line[1:]))
            line_no += 1
    return files


def check_worktree(rep: Report, cfg: dict) -> None:
    say("\nSaved work")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != cfg["branch"]:
        rep.fail(f"on branch {branch}, the server deploys {cfg['branch']}")
    else:
        rep.passed(f"on {branch}")
    dirty = [l for l in git("status", "--porcelain").splitlines() if not l.endswith(".claude/")]
    if dirty:
        rep.warning(f"{len(dirty)} changed file(s) not saved to git: they will NOT go live")
    else:
        rep.passed("no unsaved changes")
    run(["git", "fetch", "--quiet", cfg["remote"]], check=False)
    remote_ref = f"{cfg['remote']}/{cfg['branch']}"
    ahead = git("rev-list", "--count", f"{remote_ref}..HEAD", check=False) or "?"
    behind = git("rev-list", "--count", f"HEAD..{remote_ref}", check=False) or "?"
    if behind not in ("0", "?"):
        rep.fail(f"GitHub has {behind} commit(s) this PC does not: get them first")
    elif ahead not in ("0", "?"):
        rep.warning(f"{ahead} commit(s) not pushed to GitHub yet (release.py push sends them)")
    else:
        rep.passed("this PC and GitHub match")


def check_changes(rep: Report, base: str, added: dict) -> list[str]:
    say(f"\nChanges going live ({base[:8]}..HEAD)")
    changed = [l for l in git("diff", "--name-status", f"{base}..HEAD").splitlines() if l]
    if not changed:
        rep.warning("nothing new to deploy")
    else:
        rep.passed(f"{len(changed)} file(s) changed")
    paths = [l.split("\t")[-1] for l in changed if not l.startswith("D")]

    say("\nKeys, passwords and secret files")
    hits = 0
    for path in paths:
        if _SECRET_FILES.search(path) and not _SAFE_ENV_NAMES.search(path):
            rep.fail(f"secret-looking file going live: {path}"); hits += 1
        if path.endswith(".sql") and not path.startswith("api/migrations/") and path != "api/scripts/check_missing_keys.sql":
            rep.fail(f"database dump going live: {path}"); hits += 1
    for path, lines in added.items():
        for no, text in lines:
            for label, pat in _SECRET_PATTERNS:
                if pat.search(text):
                    rep.fail(f"{label} in {path}:{no}"); hits += 1
            m = _MAYBE_SECRET.search(text)
            if m and not re.search(r"(?i)(example|test|dummy|changeme|placeholder|x{4,})", m.group(2)):
                rep.warning(f"possible hard-coded {m.group(1)} in {path}:{no}")
    if not hits:
        rep.passed("no keys or secret files in the new lines")

    say("\nOld company name")
    named = [(p, no) for p, lines in added.items() for no, t in lines if _OLD_NAME.search(t)]
    for p, no in named[:20]:
        rep.fail(f"old company name added in {p}:{no}")
    if len(named) > 20:
        rep.fail(f"... and {len(named) - 20} more")
    if not named:
        rep.passed("not in any new line")

    say("\nLarge files")
    big = [p for p in paths if os.path.isfile(os.path.join(ROOT, p)) and os.path.getsize(os.path.join(ROOT, p)) > _BIG_FILE]
    for p in big:
        rep.warning(f"{p} is {os.path.getsize(os.path.join(ROOT, p)) // (1024 * 1024)} MB")
    if not big:
        rep.passed("none over 5 MB")
    return paths


def check_migrations(rep: Report, base: str) -> None:
    say("\nMigrations")
    files = sorted(f for f in os.listdir(MIGRATIONS_DIR) if f.endswith(".sql"))
    nums: dict[str, list[str]] = {}
    for f in files:
        m = re.match(r"(\d{3})_", f)
        if not m:
            rep.fail(f"migration without a 3-digit number: {f}")
            continue
        nums.setdefault(m.group(1), []).append(f)
    dupes = {n: fs for n, fs in nums.items() if len(fs) > 1}
    # Duplicates that already went live long ago are history, not news.
    old = set(git("ls-tree", "--name-only", base, "api/migrations/").splitlines())
    new_dupes = {n: fs for n, fs in dupes.items() if any(f"api/migrations/{f}" not in old for f in fs)}
    for n, fs in new_dupes.items():
        rep.fail(f"number {n} used twice: {', '.join(fs)}")

    edited = [
        l.split("\t")[-1] for l in git("diff", "--name-status", f"{base}..HEAD", "--", "api/migrations/").splitlines()
        if l[:1] in ("M", "D", "R") and l.split("\t")[1] in old
    ]
    for p in edited:
        rep.fail(f"already-numbered migration was edited or removed: {p} (write a new numbered file instead)")

    with open(os.path.join(ROOT, "docs", "DB_MIGRATIONS.md"), encoding="utf-8") as fh:
        doc = fh.read()
    new = [l.split("\t")[-1] for l in git("diff", "--name-status", f"{base}..HEAD", "--", "api/migrations/").splitlines() if l.startswith("A")]
    for p in new:
        name = os.path.basename(p)
        if name not in doc:
            rep.fail(f"{name} is not listed in docs/DB_MIGRATIONS.md")
        else:
            rep.passed(f"new migration {name} is listed in docs/DB_MIGRATIONS.md")
    if not (new_dupes or edited) and not new:
        rep.passed("no new migrations, none edited")
    elif not (new_dupes or edited):
        rep.passed("no old migration edited, no number used twice")


def check_code(rep: Report, paths: list[str], run_tests: bool) -> None:
    say("\nCode")
    py = [p for p in paths if p.endswith(".py") and os.path.isfile(os.path.join(ROOT, p))]
    broken = 0
    for p in py:
        try:
            with open(os.path.join(ROOT, p), "rb") as fh:
                compile(fh.read(), p, "exec")
        except (SyntaxError, ValueError) as e:
            rep.fail(f"Python does not compile: {p}: {e}"); broken += 1
    if py and not broken:
        rep.passed(f"{len(py)} changed Python file(s) compile")

    if any(p.startswith("app/") for p in paths) and not os.path.isdir(os.path.join(ROOT, "app", "node_modules", "typescript")):
        rep.fail("TypeScript not checked: app/node_modules is missing (run npm ci in app/)")
    elif any(p.startswith("app/") for p in paths):
        r = run(["npx", "tsc", "--noEmit", "-p", "."], cwd=os.path.join(ROOT, "app"), check=False, timeout=900)
        if r.returncode != 0:
            errs = [l for l in r.stdout.splitlines() if "error TS" in l]
            rep.fail(f"TypeScript: {len(errs)} error(s); first: {errs[0] if errs else r.stdout.strip()[:200]}")
        else:
            rep.passed("TypeScript compiles (tsc)")

    if run_tests:
        r = run(["python", "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider", "tests"],
                cwd=os.path.join(ROOT, "api"), check=False, timeout=1800)
        tail = (r.stdout.strip().splitlines() or ["(no output)"])[-1]
        if r.returncode != 0:
            rep.fail(f"API tests: {tail}")
        else:
            rep.passed(f"API tests: {tail}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", help="version to compare with (default: what the server runs)")
    ap.add_argument("--tests", action="store_true", help="also run api/tests")
    args = ap.parse_args()

    cfg = load_config(need_server=not args.base)
    base = git("rev-parse", args.base) if args.base else live_sha(cfg)
    if not git("cat-file", "-t", base, check=False) == "commit":
        raise DeployError(f"version {base} is not on this PC; run `git fetch` first")

    rep = Report()
    say(f"Preflight: HEAD {git('rev-parse', '--short', 'HEAD')} vs live {base[:8]}")
    check_worktree(rep, cfg)
    added = added_lines(base)
    paths = check_changes(rep, base, added)
    check_migrations(rep, base)
    check_code(rep, paths, args.tests)

    verdict = "failed" if rep.fails else "checked"
    record("preflight", verdict, head=git("rev-parse", "HEAD"), base=base,
           fails=len(rep.fails), warnings=len(rep.warns))
    say(f"\n{'NOT READY' if rep.fails else 'READY'}: {len(rep.fails)} fail(s), {len(rep.warns)} warning(s)")
    return 1 if rep.fails else 0


if __name__ == "__main__":
    main_wrapper(main)
