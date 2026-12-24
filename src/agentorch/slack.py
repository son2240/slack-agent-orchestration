"""Minimal Slack Web API client (stdlib only).

The bot token is read from an environment variable and never logged or written.
Bot scopes used: chat:write, chat:write.customize (per-agent name/icon),
channels:history (and groups:history for private channels). auth.test needs none.

Every failure is raised as SlackError, never as a raw urllib or socket exception.
`SlackError.transient` says whether waiting can help (network trouble, rate limits,
errors on Slack's side) or whether a human has to fix something (not_in_channel,
missing_scope, invalid_auth, ...).
"""
from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://slack.com/api/"
GET_METHODS = {"conversations.history", "conversations.replies", "auth.test"}
TRANSIENT_ERRORS = frozenset({"ratelimited", "internal_error", "fatal_error", "request_timeout",
                              "service_unavailable"})


class SlackError(RuntimeError):
    def __init__(self, message: str, code: str = "unknown_error", transient: bool = False):
        super().__init__(message)
        self.code = code
        self.transient = transient


def _retry_after(headers) -> float:
    try:
        return max(0.0, float(headers.get("Retry-After") or 1))
    except (AttributeError, TypeError, ValueError):
        return 1.0


class SlackClient:
    def __init__(self, token: str, timeout: float = 15.0):
        if not token or not token.startswith("xoxb-"):
            raise SlackError("a bot token (xoxb-...) is required", "no_token")
        self._token = token
        self._bot_id: str | None = None
        self.timeout = timeout

    @classmethod
    def from_env(cls, var: str = "SLACK_BOT_TOKEN") -> "SlackClient":
        return cls(os.environ.get(var, ""))

    def __repr__(self) -> str:  # keep the token out of tracebacks and logs
        return "SlackClient(token=***)"

    def call(self, method: str, **params) -> dict:
        headers = {"Authorization": f"Bearer {self._token}"}
        if method in GET_METHODS:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            req = urllib.request.Request(f"{API}{method}?{q}", headers=headers)
        else:
            body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(API + method, data=body, headers=headers)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                wait = _retry_after(e.headers)
                e.close()  # it holds the response and its connection
                if e.code == 429 and attempt < 2:
                    time.sleep(wait)
                    continue
                raise SlackError(f"{method}: HTTP {e.code}", f"http_{e.code}", e.code == 429 or e.code >= 500) from None
            except (OSError, http.client.HTTPException, ValueError) as e:
                # URLError, timeouts, resets, cut-off or non-JSON bodies. The message names the
                # exception type only: no URL, no headers, nothing that could carry the token.
                raise SlackError(f"{method}: network error ({type(e).__name__})", "network", True) from None
        if not isinstance(data, dict):
            raise SlackError(f"{method}: unexpected response", "bad_response", True)
        if not data.get("ok"):
            code = str(data.get("error") or "unknown_error")
            raise SlackError(f"{method}: {code}", code, code in TRANSIENT_ERRORS)
        return data

    def bot_id(self) -> str:
        """The bot id behind this token (auth.test, asked once). Every agent post carries it."""
        if not self._bot_id:
            bot = self.call("auth.test").get("bot_id")
            if not isinstance(bot, str) or not bot:
                raise SlackError("auth.test: no bot_id (is this a bot token?)", "no_bot_id")
            self._bot_id = bot
        return self._bot_id

    def history(self, channel: str, oldest: str | None = None, latest: str | None = None,
                limit: int = 100) -> tuple[list[dict], bool]:
        """(the newest `limit` top-level messages in (oldest, latest), oldest first; has_more).

        Slack may return fewer than `limit` messages even when more exist, so only
        `has_more` says whether a span is complete, never the page size."""
        data = self.call("conversations.history", channel=channel, oldest=oldest, latest=latest, limit=limit,
                         inclusive="false", include_all_metadata="true")
        return _oldest_first(data), bool(data.get("has_more"))

    def replies(self, channel: str, ts: str, oldest: str | None = None,
                limit: int = 200) -> tuple[list[dict], bool]:
        """(the first `limit` thread messages newer than `oldest`, parent included, oldest first; has_more)."""
        data = self.call("conversations.replies", channel=channel, ts=ts, oldest=oldest, limit=limit,
                         include_all_metadata="true")
        return _oldest_first(data), bool(data.get("has_more"))

    def post(self, **payload) -> dict:
        return self.call("chat.postMessage", **payload)


def _oldest_first(data: dict) -> list[dict]:
    return sorted(data.get("messages") or [], key=lambda m: float(m.get("ts", 0)))
