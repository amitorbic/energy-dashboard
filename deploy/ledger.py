"""
The deploy ledger: every deploy action, oldest first.

  python deploy/ledger.py show [--last 20]
  python deploy/ledger.py verify      # checks no line was removed or altered
"""

from __future__ import annotations

import argparse
import json

from common import _line_hash, bad, ledger_entries, main_wrapper, ok, say


def cmd_show(args) -> int:
    for e in ledger_entries()[-args.last:]:
        extra = {k: v for k, v in e.items() if k not in ("at", "by", "action", "result", "prev", "hash")}
        say(f"{e['at']}  {e['action']:<22} {e['result']:<8} {json.dumps(extra, ensure_ascii=False)}")
    return 0


def cmd_verify(_args) -> int:
    prev = "0" * 64
    entries = ledger_entries()
    for i, e in enumerate(entries, 1):
        body = {k: v for k, v in e.items() if k != "hash"}
        if e.get("prev") != prev or _line_hash(prev, body) != e.get("hash"):
            bad(f"line {i} ({e.get('at')} {e.get('action')}) was changed, or a line before it was removed")
            return 1
        prev = e["hash"]
    ok(f"{len(entries)} entries, chain intact")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show"); s.add_argument("--last", type=int, default=20); s.set_defaults(fn=cmd_show)
    sub.add_parser("verify").set_defaults(fn=cmd_verify)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    main_wrapper(main)
