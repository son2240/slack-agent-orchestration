"""The Slack client: every failure is a SlackError, pages report has_more, the token never leaks."""
import http.client
import io
import json
import unittest
import urllib.error
from unittest import mock

from agentorch.slack import SlackClient, SlackError

TOKEN = "xoxb-0000-not-a-real-token"


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def body(data) -> Response:
    return Response(json.dumps(data).encode())


def http_error(code, retry_after=None) -> urllib.error.HTTPError:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return urllib.error.HTTPError("https://slack.com/api/x", code, "error", headers, io.BytesIO(b"{}"))


class Client(unittest.TestCase):
    def setUp(self):
        self.client = SlackClient(TOKEN)

    def fail(self, *responses) -> SlackError:
        with mock.patch("urllib.request.urlopen", side_effect=list(responses)), mock.patch("time.sleep"):
            with self.assertRaises(SlackError) as cm:
                self.client.history("C1")
        self.assertNotIn(TOKEN, str(cm.exception))
        return cm.exception

    def test_network_failures_are_transient_slack_errors(self):
        for exc in (urllib.error.URLError("name resolution failed"), TimeoutError("timed out"),
                    ConnectionResetError(), http.client.IncompleteRead(b"")):
            e = self.fail(exc)
            self.assertEqual((e.code, e.transient), ("network", True), exc)

    def test_non_json_response_is_a_slack_error(self):
        self.assertTrue(self.fail(Response(b"<html>proxy error</html>")).transient)

    def test_api_errors_say_whether_waiting_helps(self):
        e = self.fail(body({"ok": False, "error": "not_in_channel"}))
        self.assertEqual((e.code, e.transient), ("not_in_channel", False))
        self.assertTrue(self.fail(body({"ok": False, "error": "ratelimited"})).transient)
        self.assertTrue(self.fail(http_error(503)).transient)
        self.assertFalse(self.fail(http_error(403)).transient)

    def test_rate_limit_waits_for_retry_after(self):
        page = body({"ok": True, "messages": [], "has_more": False})
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(429, "2"), page]), \
                mock.patch("time.sleep") as sleep:
            self.assertEqual(self.client.history("C1"), ([], False))
        sleep.assert_called_once_with(2.0)

    def test_malformed_retry_after_falls_back_to_one_second(self):
        page = body({"ok": True, "messages": []})
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(429, "soon"), page]), \
                mock.patch("time.sleep") as sleep:
            self.client.history("C1")
        sleep.assert_called_once_with(1.0)

    def test_rate_limit_gives_up_after_three_tries(self):
        self.assertEqual(self.fail(http_error(429), http_error(429), http_error(429)).code, "http_429")

    def test_error_responses_are_closed(self):
        errors = [http_error(429), http_error(500)]
        self.fail(*errors)
        self.assertTrue(all(e.fp.closed for e in errors))

    def test_pages_are_oldest_first_with_has_more(self):
        page = body({"ok": True, "messages": [{"ts": "2.000002"}, {"ts": "1.000001"}], "has_more": True})
        with mock.patch("urllib.request.urlopen", return_value=page):
            msgs, more = self.client.history("C1", limit=2)
        self.assertEqual(([m["ts"] for m in msgs], more), (["1.000001", "2.000002"], True))

    def test_bot_id_is_asked_once(self):
        with mock.patch("urllib.request.urlopen", return_value=body({"ok": True, "bot_id": "B0BOT"})) as m:
            self.assertEqual((self.client.bot_id(), self.client.bot_id()), ("B0BOT", "B0BOT"))
        self.assertEqual(m.call_count, 1)

    def test_token_without_a_bot_is_refused(self):
        with mock.patch("urllib.request.urlopen", return_value=body({"ok": True, "user_id": "U1"})):
            with self.assertRaises(SlackError) as cm:
                self.client.bot_id()
        self.assertEqual(cm.exception.code, "no_bot_id")

    def test_token_is_required_and_hidden(self):
        with self.assertRaises(SlackError):
            SlackClient("xoxp-user-token")
        self.assertNotIn(TOKEN, repr(self.client))


if __name__ == "__main__":
    unittest.main()
