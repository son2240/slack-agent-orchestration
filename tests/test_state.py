"""State files: a damaged file fails closed for every reader instead of crashing it."""
import json
import os
import unittest
from unittest import mock

from agentorch import health, post, state, watch

from fakes import Clock, FakeSlack, make_config

DAMAGED = [
    {"wakes": None},
    {"wakes": [{"at": "yesterday"}]},
    {"wakes": ["not a dict"]},
    {"held": {}},
    {"wake": "agent"},
    {"wake": {"cause": "human", "at": "now"}},
    {"last_human_at": "soon"},
    {"last_human_at": True},
    {"alive_at": [1]},
    {"cursors": []},
    {"cursors": {"C1": "not-a-ts"}},
    {"threads": {"C1:1800000000.000001": None}},
    {"notified": {"read:C1": "later"}},
]


class DamagedState(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.slack = FakeSlack(self.clock)
        self.cfg = make_config()
        for a in self.cfg.agents:
            watch.scan(self.cfg, self.slack, a, self.clock())

    def damage(self, agent, doc):
        state.path_for(self.cfg.state_dir, agent).write_text(json.dumps(doc), encoding="utf-8")

    def tick(self):
        self.clock.sleep(1)
        return self.clock()

    def test_wrong_shapes_are_unreadable(self):
        for doc in DAMAGED:
            self.damage("rev", doc)
            with self.assertRaises(state.Unreadable, msg=doc):
                state.read(self.cfg.state_dir, "rev")

    def test_what_the_watcher_writes_reads_back(self):
        self.slack.human("C2", "-> [impl] go")
        watch.scan(self.cfg, self.slack, "impl", self.tick())
        self.assertTrue(state.well_formed(state.read(self.cfg.state_dir, "impl")))

    def test_another_agents_damaged_state_holds_normal_posts(self):
        self.slack.human("C2", "-> [impl] go")
        watch.scan(self.cfg, self.slack, "impl", self.tick())
        post.post(self.cfg, self.slack, "impl", "C1", "-> [lead] please check", now=self.tick())  # depth 0
        self.damage("rev", {"last_human_at": "soon", "wakes": None})
        ev = watch.scan(self.cfg, self.slack, "lead", self.tick())  # this used to raise ValueError
        self.assertEqual([(e["kind"], e["reason"]) for e in ev], [("held", "state_unreadable")])

    def test_own_damaged_state_posts_at_depth_1(self):
        self.damage("impl", {"wake": "human"})  # this used to raise AttributeError
        _, depth = post.build_payload(self.cfg, "impl", "C1", "-> [lead] x", now=self.tick())
        self.assertEqual(depth, 1)

    def test_own_damaged_state_stops_the_watcher(self):
        self.damage("impl", {"cursors": []})
        with self.assertRaises(state.Unreadable):
            watch.scan(self.cfg, self.slack, "impl", self.tick())

    def test_health_reports_damage(self):
        self.damage("rev", {"held": [{"at": "x"}]})
        rows = {r["agent"]: r for r in health.report(self.cfg, self.tick())}
        self.assertEqual((rows["rev"]["state_ok"], rows["impl"]["state_ok"]), (False, True))


class WindowsSharing(unittest.TestCase):
    def test_replace_is_retried_while_another_process_has_the_file_open(self):
        cfg, real, calls = make_config(), os.replace, []

        def busy_twice(src, dst):
            calls.append(dst)
            if len(calls) < 3:
                raise PermissionError(13, "The process cannot access the file")
            real(src, dst)

        with mock.patch("os.replace", busy_twice), mock.patch("time.sleep"):
            state.write(cfg.state_dir, "impl", {**state.empty(), "last_human_at": 5.0})
        self.assertEqual((len(calls), state.read(cfg.state_dir, "impl")["last_human_at"]), (3, 5.0))


if __name__ == "__main__":
    unittest.main()
