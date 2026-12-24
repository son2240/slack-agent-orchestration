"""Offline stand-ins: an in-memory Slack and a controllable clock."""
from __future__ import annotations

import tempfile
from pathlib import Path

from agentorch import config
from agentorch.slack import TRANSIENT_ERRORS, SlackError

HUMAN = "U0HUMAN0001"


class FakeSlack:
    """Top-level messages per channel, thread replies kept apart (like the real API).

    `page_max` imitates Slack returning fewer messages than `limit` while has_more is true."""

    def __init__(self, clock):
        self.clock = clock
        self.channels: dict[str, list[dict]] = {}
        self.threads: dict[tuple[str, str], list[dict]] = {}
        self.errors: dict[str, str] = {}
        self.calls: list[tuple] = []
        self.page_max: int | None = None
        self.auth_error: str | None = None
        self._seq = 0

    def bot_id(self):
        if self.auth_error:
            raise SlackError(f"auth.test: {self.auth_error}", self.auth_error, self.auth_error in TRANSIENT_ERRORS)
        return "B0BOT"  # the shared bot: every post() below carries it

    def _ts(self) -> str:
        self._seq += 1
        return f"{self.clock.now:.0f}.{self._seq:06d}"

    def _page(self, limit):
        return min(limit, self.page_max or limit)

    def history(self, channel, oldest=None, latest=None, limit=100):
        self.calls.append(("history", channel, oldest, latest))
        if channel in self.errors:
            code = self.errors[channel]
            raise SlackError(f"conversations.history: {code}", code, code in TRANSIENT_ERRORS)
        msgs = [m for m in self.channels.get(channel, [])
                if (oldest is None or float(m["ts"]) > float(oldest)) and (latest is None or float(m["ts"]) < float(latest))]
        page = msgs[-self._page(limit):] if msgs else []  # the newest ones, oldest first
        return [dict(m) for m in page], len(msgs) > len(page)

    def replies(self, channel, ts, oldest=None, limit=200):
        self.calls.append(("replies", channel, ts, oldest))
        parent = next(m for m in self.channels[channel] if m["ts"] == ts)
        rs = [m for m in self.threads.get((channel, ts), []) if oldest is None or float(m["ts"]) > float(oldest)]
        page = rs[:self._page(limit)]  # the oldest ones first, like conversations.replies
        return [dict(parent)] + [dict(m) for m in page], len(rs) > len(page)

    def _add(self, m):
        ch, parent = m["channel"], m.get("thread_ts")
        if parent:
            self.threads.setdefault((ch, parent), []).append(m)
            p = next(x for x in self.channels[ch] if x["ts"] == parent)
            p["latest_reply"], p["reply_count"] = m["ts"], p.get("reply_count", 0) + 1
        else:
            self.channels.setdefault(ch, []).append(m)

    def post(self, **payload):
        m = {"ts": self._ts(), "bot_id": "B0BOT", "subtype": "bot_message", **payload}
        self._add(m)
        return {"ok": True, "ts": m["ts"], "channel": payload["channel"]}

    def human(self, channel, text, user=HUMAN, thread_ts=None, files=None, broadcast=False):
        m = {"ts": self._ts(), "user": user, "text": text, "channel": channel}
        if thread_ts:
            m["thread_ts"] = thread_ts
        if files:
            m["files"], m["subtype"] = files, "file_share"
        if broadcast:  # "also send to channel": the reply is listed in the thread and in history
            m["subtype"] = "thread_broadcast"
        self._add(m)
        if broadcast:
            self.channels[channel].append(m)
        return m


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, sec):
        self.now += sec


def make_config(limits=None, watch=None, extra_agents=None, **agent_overrides) -> config.Config:
    tmp = Path(tempfile.mkdtemp(prefix="agentorch-test-"))
    agents = {
        "lead": {"display_name": "Lead", "channels": ["C1"], "coordinator": True},
        "impl": {"display_name": "Impl", "channels": ["C2", "C1"]},
        "rev": {"display_name": "Rev", "channels": ["C3", "C1"]},
        **(extra_agents or {}),
    }
    for k, v in agent_overrides.items():
        agents[k].update(v)
    return config.from_dict({"humans": [HUMAN], "agents": agents, "limits": {"mode": "on", **(limits or {})},
                             "watch": watch or {}, "state_dir": str(tmp)})
