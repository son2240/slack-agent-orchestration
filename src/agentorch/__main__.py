"""Command line: python -m agentorch <post|watch|quiet|health|ledger> ...

Every command prints one JSON line (health prints a table unless --json).
Exit codes:
  0  ok (for watch and quiet: events, a timeout or a code update)
  1  the ledger refused the request (`error` names the rule)
  2  configuration, Slack, state or I/O error (also argparse usage errors)
  4  the identity check failed: this process is not the agent's registered session
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import config, health, ledger, post, quiet, state, watch
from .slack import SlackClient, SlackError


def _emit(obj) -> None:
    # ASCII JSON survives any console encoding and is lossless for Unicode
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _ledger_path(a) -> Path:
    """Next to the watcher state, so every agent finds the same file whatever its working directory."""
    if a.db:
        return Path(a.db)
    try:
        return config.load(a.config).state_dir / "ledger.sqlite3"
    except config.ConfigNotFound:
        return Path(".agentorch") / "ledger.sqlite3"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agentorch")
    ap.add_argument("--config", help="path to agentorch.json (default: $AGENTORCH_CONFIG or ./agentorch.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("post", help="post as an agent")
    p.add_argument("--as", dest="agent", required=True)
    p.add_argument("--channel", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--thread-ts")
    p.add_argument("--dry-run", action="store_true", help="print the payload instead of sending")

    for name in ("watch", "quiet"):
        w = sub.add_parser(name, help="wait for work, print one JSON line, exit")
        w.add_argument("--as", dest="agent", required=True)
        w.add_argument("--interval", type=float, default=20)
        w.add_argument("--timeout" if name == "watch" else "--budget", type=float,
                       default=3600 if name == "watch" else 6900)

    h = sub.add_parser("health", help="read-only status of every agent's watcher")
    h.add_argument("--json", action="store_true")

    lg = sub.add_parser("ledger", help="shared task ledger")
    lg.add_argument("--db", help="ledger file (default: <state_dir>/ledger.sqlite3 from the config, "
                                 "or .agentorch/ledger.sqlite3 when there is no config)")
    lsub = lg.add_subparsers(dest="op", required=True)
    lsub.add_parser("status")
    s = lsub.add_parser("show")
    s.add_argument("id")
    c = lsub.add_parser("create")
    for k in ("id", "title", "objective", "acceptance"):
        c.add_argument(f"--{k}", required=True)
    c.add_argument("--file", dest="files", action="append", required=True)
    c.add_argument("--assigned", choices=ledger.PROVIDERS, required=True)
    c.add_argument("--actor", required=True)
    for op in ("claim", "progress", "release", "submit", "review"):
        t = lsub.add_parser(op)
        t.add_argument("id")
        t.add_argument("--actor", required=True)
        t.add_argument("--revision", type=int, required=True)
        t.add_argument("--note", default="")
        if op == "submit":
            t.add_argument("--report", required=True)
        if op == "review":
            t.add_argument("--decision", choices=("approve", "changes"), required=True)

    a = ap.parse_args(argv)
    try:
        if a.cmd == "ledger":
            lgr = ledger.Ledger(_ledger_path(a))
            if a.op == "status":
                _emit(lgr.status())
            elif a.op == "show":
                _emit(lgr.show(a.id))
            elif a.op == "create":
                _emit(lgr.create(a.id, a.title, a.objective, a.acceptance, a.files, a.assigned, a.actor))
            else:
                _emit(lgr.transition(a.id, a.op, a.actor, a.revision, a.note,
                                     report=getattr(a, "report", None), decision=getattr(a, "decision", None)))
            return 0
        cfg = config.load(a.config)
        if a.cmd == "health":
            rows = health.report(cfg)
            if a.json:
                _emit(rows)
            else:
                print(health.table(rows))
            return 0
        if a.cmd == "post" and a.dry_run:
            payload, _ = post.build_payload(cfg, a.agent, a.channel, a.text, a.thread_ts)
            _emit({"dry_run": True, "payload": payload})
            return 0
        if a.cmd == "quiet":  # each round in a fresh subprocess: picks up code changes
            runner = quiet.subprocess_runner(a.agent, a.interval, a.config)
            out = quiet.run(cfg, None, a.agent, budget=a.budget, interval=a.interval, runner=runner)
            _emit(out)
            return 2 if out.get("type") == "error" else 0
        # inbox-only agents never call Slack and need no token
        client = None if a.cmd == "watch" and cfg.agent(a.agent).inbox_only else SlackClient.from_env(cfg.token_env)
        if a.cmd == "post":
            _emit(post.post(cfg, client, a.agent, a.channel, a.text, a.thread_ts))
        else:
            _emit(watch.run(cfg, client, a.agent, timeout=a.timeout, interval=a.interval))
        return 0
    except post.IdentityError as e:
        _emit({"ok": False, "error": "identity", "detail": str(e)})
        return 4
    except ledger.LedgerError as e:
        _emit({"ok": False, "error": e.code, "detail": str(e)})
        return 1
    except (config.ConfigError, SlackError, state.Unreadable, OSError, sqlite3.Error) as e:
        _emit({"ok": False, "error": type(e).__name__, "detail": str(e)})  # never a traceback
        return 2


if __name__ == "__main__":
    sys.exit(main())
