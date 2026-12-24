"""Agent registry and limit settings.

The config is one JSON file (see config.example.json). It names every agent that
may post through the shared Slack bot, the channels each agent watches, the human
users whose messages count as human (required: nobody else can instruct an agent
or reset the chain depth), and the loop-prevention limits.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
CONFIG_ENV = "AGENTORCH_CONFIG"

DEFAULT_LIMITS = {
    "mode": "on",                     # off = wake everything, shadow = wake but log would-be holds, on = enforce
    "human_wake_ttl_sec": 3 * 3600,   # a human-triggered wake keeps an agent at depth 0 for this long
    "pingpong_sec": 600,              # A->B then B->A inside this window is treated as depth 1
    "user_absent_pause_sec": 3 * 3600,  # no human message for this long -> only urgent posts wake anyone
    "receiver_per_hour": 6,           # agent-to-agent wakes one agent may receive per hour
    "sender_per_hour": 3,             # agent-to-agent wakes one agent may cause per hour
    "sender_per_day": 15,
    "global_per_hour": 30,            # agent-to-agent wakes across the whole workspace
    "global_per_day": 120,
    "urgent_per_hour": 3,             # urgent posts to a coordinator bypass depth, but are capped separately
    "urgent_per_day": 10,
}
_INT_LIMITS = tuple(k for k in DEFAULT_LIMITS if k != "mode")

DEFAULT_WATCH = {
    "history_window": 30,         # newest N messages read per channel per round (also the thread-check window)
    "backfill_calls": 4,          # extra history calls per round to fill read gaps after a burst
    "liveness_sec": 180,          # a watcher silent for longer is considered offline
    "inbox_max_age_sec": 86400,   # routed posts older than this are held, not delivered
    "thread_keep_sec": 7 * 86400, # stop following a thread with no reply for this long
}


class ConfigError(ValueError):
    pass


class ConfigNotFound(ConfigError):
    pass


@dataclass(frozen=True)
class Agent:
    name: str
    display_name: str
    icon_emoji: str = ""
    session_id: str = ""              # optional: required value of AGENTORCH_SESSION_ID when posting as this agent
    channels: tuple[str, ...] = ()    # channel IDs this agent's watcher reads
    coordinator: bool = False         # coordinators accept [urgent] posts past the depth rule
    router: bool = False              # reads Slack for inbox-only agents and covers offline watchers
    inbox_only: bool = False          # never calls Slack: receives routed posts as files from a router


@dataclass(frozen=True)
class Config:
    agents: dict[str, Agent]
    humans: frozenset[str]
    limits: dict
    state_dir: Path
    kill_switch: Path
    token_env: str = "SLACK_BOT_TOKEN"
    watch: dict = field(default_factory=lambda: dict(DEFAULT_WATCH))
    extra: dict = field(default_factory=dict)

    @property
    def inbox_dir(self) -> Path:
        return self.state_dir / "inbox"

    def agent(self, name: str) -> Agent:
        try:
            return self.agents[name.lower()]
        except KeyError:
            raise ConfigError(f"unknown agent: {name}") from None

    def agent_by_display(self, display_name: str) -> Agent | None:
        for a in self.agents.values():
            if a.display_name == display_name:
                return a
        return None


def validate_limits(raw: dict | None) -> dict:
    """Merge user limits over defaults. A bad key falls back to its default (never to 'no limit')."""
    out = dict(DEFAULT_LIMITS)
    for k, v in (raw or {}).items():
        if k.startswith("_"):
            continue
        if k == "mode":
            if v in ("off", "shadow", "on"):
                out[k] = v
            continue
        if k in _INT_LIMITS and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
        elif k in ("global_per_hour", "global_per_day") and v is None:
            out[k] = math.inf
    return out


def config_path(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get(CONFIG_ENV) or "agentorch.json")


def load(path: str | os.PathLike | None = None) -> Config:
    path = config_path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigNotFound(f"config not found: {path} (copy config.example.json)") from None
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read config {path}: {e}") from None
    return from_dict(raw, base=path.parent)


def _strings(value, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"{where} must be a list of strings")
    return tuple(value)


def _text(a: dict, key: str, default: str, where: str) -> str:
    value = a.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{where}.{key} must be a string")
    return value


def from_dict(raw: dict, base: Path | None = None) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("config must be a JSON object")
    base = base or Path.cwd()
    entries = raw.get("agents") or {}
    if not isinstance(entries, dict):
        raise ConfigError("agents must map agent names to settings")
    agents = {}
    for name, a in entries.items():
        name = name.lower()
        if not NAME_RE.match(name):
            raise ConfigError(f"bad agent name: {name!r}")
        if name in agents:
            raise ConfigError(f"duplicate agent name: {name!r}")
        if not isinstance(a, dict):
            raise ConfigError(f"agents.{name} must be an object")
        where = f"agents.{name}"
        agents[name] = Agent(
            name=name,
            display_name=_text(a, "display_name", "", where) or name,
            icon_emoji=_text(a, "icon_emoji", "", where),
            session_id=_text(a, "session_id", "", where),
            channels=_strings(a.get("channels") or [], f"{where}.channels"),
            coordinator=bool(a.get("coordinator", False)),
            router=bool(a.get("router", False)),
            inbox_only=bool(a.get("inbox_only", False)),
        )
        if agents[name].inbox_only and agents[name].channels:
            raise ConfigError(f"inbox-only agent {name!r} must not list channels")
    if not agents:
        raise ConfigError("config has no agents")
    displays = [a.display_name for a in agents.values()]
    if len(set(displays)) != len(displays):
        raise ConfigError("display_name must be unique (it identifies the poster)")
    humans = _strings(raw.get("humans") or [], "humans")
    if not humans:  # fail closed: an empty list must not mean "everyone in the workspace"
        raise ConfigError("humans is empty: list the Slack user IDs (U...) whose messages may instruct agents")
    state_dir = Path(raw.get("state_dir") or ".agentorch")
    if not state_dir.is_absolute():
        state_dir = base / state_dir
    kill = state_dir / (raw.get("kill_switch_file") or "STOP")
    return Config(
        agents=agents,
        humans=frozenset(humans),
        limits=validate_limits(raw.get("limits")),
        state_dir=state_dir,
        kill_switch=kill,
        token_env=raw.get("token_env") or "SLACK_BOT_TOKEN",
        watch=_watch_settings(raw.get("watch")),
        extra={k: v for k, v in raw.items()
               if k not in ("agents", "humans", "limits", "state_dir", "kill_switch_file", "token_env", "watch")},
    )


def _watch_settings(raw: dict | None) -> dict:
    out = dict(DEFAULT_WATCH)
    for k, v in (raw or {}).items():
        if k in out and isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out[k] = v
    return out
