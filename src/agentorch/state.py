"""Per-agent watcher state, one JSON file per agent.

Only an agent's own watcher writes its file. Posters and other watchers only read.
That split matters: the chain depth a poster attaches is derived from a file the
agent's model cannot choose (the watcher wrote it when it woke the agent).

    state_<agent>.json = {
      "cursors": {"<channel>": "<last seen ts>"},
      "wake": {"cause": "human"|"agent"|"urgent", "at": <epoch>, "from": "<agent or null>"},
      "wakes": [{"at", "from", "to", "urgent"}],     # agent-to-agent wakes this agent received
      "held":  [{"at", "ts", "channel", "from", "reason"}],
      "last_human_at": <epoch>,                       # when a human last posted (message time)
      "threads": {"<channel>:<parent ts>": "<last reply read>"},
      "gaps": {"<channel>": [["<after ts>", "<before ts>"], ...]},
      "notified": {"<notice key>": <epoch>},
      "alive_at": <epoch>                             # heartbeat, written every round
    }

A file that cannot be parsed, or parses with the wrong shape, raises Unreadable.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

KEEP_WAKES_SEC = 2 * 86400
KEEP_HELD = 200


class Unreadable(Exception):
    """A state file exists but cannot be parsed or has the wrong shape. Callers treat this fail-closed."""


def path_for(state_dir: Path, agent: str) -> Path:
    return Path(state_dir) / f"state_{agent}.json"


def empty() -> dict:
    return {"cursors": {}, "wake": None, "wakes": [], "held": [], "last_human_at": 0.0}


def _retry(fn, *args, **kwargs):
    """Windows refuses, for a moment, to open or replace a file another process has open."""
    for attempt in range(5):
        try:
            return fn(*args, **kwargs)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.02 * (attempt + 1))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def well_formed(d: dict) -> bool:
    """The shape the watcher, the gate and health rely on. A file that parses but has the wrong
    types must fail closed here, not crash whoever reads it (often another agent's watcher)."""
    try:
        maps = [d.get(k, {}) for k in ("cursors", "threads", "gaps", "notified")]
        lists = [d.get(k, []) for k in ("wakes", "held")]
        if not all(isinstance(x, dict) for x in maps) or not all(isinstance(x, list) for x in lists):
            return False
        wake = d.get("wake")
        if wake is not None and not (isinstance(wake, dict) and _num(wake.get("at"))):
            return False
        if any(d.get(k) is not None and not _num(d[k]) for k in ("last_human_at", "alive_at")):
            return False
        if not all(isinstance(e, dict) and _num(e.get("at")) for x in lists for e in x):
            return False
        cursors, threads, _, notified = maps
        for v in (*cursors.values(), *threads.values(), *notified.values()):
            float(v)
    except (TypeError, ValueError):
        return False
    return True


def read(state_dir: Path, agent: str) -> dict:
    p = path_for(state_dir, agent)
    try:
        d = json.loads(_retry(p.read_text, encoding="utf-8"))
    except FileNotFoundError:
        return empty()
    except (OSError, ValueError) as e:
        raise Unreadable(str(p)) from e
    if not isinstance(d, dict) or not well_formed(d):
        raise Unreadable(f"{p}: unexpected shape")
    return {**empty(), **d}


def write(state_dir: Path, agent: str, data: dict, now: float | None = None) -> None:
    """Atomic replace, pruning old wakes and held entries."""
    now = now or time.time()
    data = dict(data)
    data["wakes"] = [w for w in data.get("wakes") or [] if now - float(w.get("at", 0)) < KEEP_WAKES_SEC]
    data["held"] = (data.get("held") or [])[-KEEP_HELD:]
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=f".state_{agent}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        _retry(os.replace, tmp, path_for(state_dir, agent))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_all(state_dir: Path, agents) -> tuple[dict[str, dict], list[str]]:
    """({agent: state}, [unreadable agents])."""
    out, bad = {}, []
    for a in agents:
        try:
            out[a] = read(state_dir, a)
        except Unreadable:
            bad.append(a)
            out[a] = empty()
    return out, bad
