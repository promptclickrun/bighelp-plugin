"""Teamwork across computers: the peer gateways a brief may name."""
import telemetry_off  # noqa: F401  (no test run posts host telemetry)

import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from loopdy_plugin import team

FAMILY = {"name": "family", "note": "the family computer", "agents": ["eva", "sage"]}
JUNO = {"id": "default", "name": "Juno", "role": "", "about": ""}
NOVA = {"id": "nova", "name": "Nova", "role": "", "about": ""}


def _root(body: str) -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp())
    (root / "config.yaml").write_text(body)
    return root


class PeerRosterTests(unittest.TestCase):
    def test_reads_peers_and_their_agents(self):
        root = _root("bot_peers:\n"
                     "  family:\n"
                     "    url: http://192.0.2.5:8650\n"
                     "    note: the family computer\n"
                     "    agents: [eva, sage, SAGE, 7, 'bad id!']\n")
        self.assertEqual(team.peers(root),
                         [{"name": "family", "note": "the family computer", "agents": ["eva", "sage"]}])

    def test_skips_entries_without_a_url_and_bad_names(self):
        root = _root("bot_peers:\n"
                     "  nope:\n"
                     "    note: no url\n"
                     "  'Bad Name!':\n"
                     "    url: http://192.0.2.6:1\n")
        self.assertEqual(team.peers(root), [])

    def test_one_badly_written_entry_never_hides_the_others(self):
        root = _root("bot_peers:\n"
                     "  cabin:\n    url: http://192.0.2.7:1\n    agents: 7\n"
                     "  desk:\n    url: http://192.0.2.8:1\n    agents: eva\n"
                     "  family:\n    url: http://192.0.2.5:8650\n    agents: [sage]\n")
        self.assertEqual([(peer["name"], peer["agents"]) for peer in team.peers(root)],
                         [("cabin", []), ("desk", ["eva"]), ("family", ["sage"])])

    def test_a_name_hermes_would_not_find_is_left_out(self):
        """`hermes peer dm family` looks the name up as saved, so a hand-written `Family` never answers."""
        self.assertEqual(team.peers(_root("bot_peers:\n  Family:\n    url: http://192.0.2.5:8650\n")), [])

    def test_reads_peers_on_hermes_without_a_config_backend(self):
        root = _root("bot_peers:\n  family:\n    url: http://192.0.2.5:8650\n    agents: [eva]\n")
        with patch.dict(sys.modules, {"hermes_cli.config_backend": None}):
            self.assertEqual(team.peers(root), [{"name": "family", "note": "", "agents": ["eva"]}])

    def test_the_default_agent_holds_the_links_that_other_agents_lack(self):
        """Why the brief's command says `-p default`: `hermes peer` reads the active agent's own config."""
        if not team.available():
            self.skipTest("this Hermes has no profile/config helpers")
        from hermes_cli.config import load_config
        home = _root("bot_peers:\n  family:\n    url: http://192.0.2.5:8650\n")
        (home / "profiles" / "nova").mkdir(parents=True)
        (home / "profiles" / "nova" / "config.yaml").write_text("model:\n  default: fixture-model\n")
        with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
            scope = team._hermes().write_scope
            with scope("default"):
                self.assertIn("family", load_config().get("bot_peers") or {})
            with scope("nova"):
                self.assertNotIn("family", load_config().get("bot_peers") or {})

    def test_no_config_means_no_peers(self):
        self.assertEqual(team.peers(pathlib.Path(tempfile.mkdtemp())), [])

    def test_brief_names_other_computers_and_how_to_reach_them(self):
        text = team.brief("nova", [JUNO, NOVA], [FAMILY])
        self.assertIn("- family — the family computer: eva, sage", text)
        self.assertIn('hermes -p default peer dm <computer>/<agent> "Message from Nova (@nova): <message>"', text)
        self.assertNotIn(" hermes peer dm", text, "Fails from every agent but the default one")
        self.assertIn("hermes -p <id> chat -Q -q", text, "Teammates here are still asked the usual way")

    def test_a_peer_with_no_named_agents_still_counts(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""}]
        text = team.brief("default", agents, [{"name": "family", "note": "", "agents": []}])
        self.assertIn("- family: its main agent", text)

    def test_brief_without_peers_says_nothing_about_other_computers(self):
        text = team.brief("default", [JUNO, NOVA], [])
        self.assertIn("## Your team", text)
        self.assertNotIn("other computer", text.lower())
        self.assertNotIn("another computer", text)
        self.assertNotIn("peer", text)

    def test_an_agent_alone_here_is_told_only_about_other_computers(self):
        text = team.brief("default", [JUNO], [FAMILY])
        self.assertIn("these agents on other computers are your teammates", text)
        self.assertNotIn("on this computer", text)
        self.assertNotIn("chat -Q -q", text, "Nobody here to ask")
        self.assertEqual(team.brief("default", [JUNO], []), "")

    def test_signature_changes_when_a_peer_is_added(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""}]
        self.assertNotEqual(team._signature(agents, []),
                            team._signature(agents, [{"name": "family", "note": "", "agents": []}]))


if __name__ == "__main__":
    unittest.main()
