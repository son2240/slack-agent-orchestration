"""Config loading: malformed input is a ConfigError with a clear message, never a traceback."""
import tempfile
import unittest
from pathlib import Path

from agentorch import config

ROOT = Path(__file__).resolve().parents[1]
AGENTS = {"lead": {"display_name": "Lead", "channels": ["C1"]}}


def raw(**kw) -> dict:
    return {"humans": ["U0HUMAN0001"], "agents": AGENTS, **kw}


class Load(unittest.TestCase):
    def bad(self, doc, words):
        with self.assertRaises(config.ConfigError) as cm:
            config.from_dict(doc)
        self.assertIn(words, str(cm.exception))

    def test_example_config_loads(self):
        cfg = config.load(ROOT / "config.example.json")
        self.assertIn("lead", cfg.agents)
        self.assertTrue(cfg.agents["docs"].inbox_only)

    def test_humans_are_required(self):
        self.bad(raw(humans=[]), "humans is empty")  # used to mean "everyone in the workspace"
        self.bad({"agents": AGENTS}, "humans is empty")

    def test_lists_must_hold_strings(self):
        self.bad(raw(humans="U0HUMAN0001"), "humans must be a list")
        self.bad(raw(agents={"lead": {"channels": "C1"}}), "agents.lead.channels must be a list")

    def test_agents_must_be_objects_with_unique_names(self):
        self.bad(raw(agents={"lead": "Lead"}), "agents.lead must be an object")
        self.bad(raw(agents={"Lead": {}, "lead": {"display_name": "Other"}}), "duplicate agent name")
        self.bad(raw(agents={"lead": {"display_name": 7}}), "display_name must be a string")
        self.bad(raw(agents=["lead"]), "agents must map")

    def test_unreadable_files(self):
        d = Path(tempfile.mkdtemp(prefix="agentorch-config-"))
        with self.assertRaises(config.ConfigNotFound):
            config.load(d / "missing.json")
        (d / "broken.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(config.ConfigError) as cm:
            config.load(d / "broken.json")
        self.assertNotIsInstance(cm.exception, config.ConfigNotFound)


if __name__ == "__main__":
    unittest.main()
