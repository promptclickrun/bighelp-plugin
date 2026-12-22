"""Teamwork across computers: the peer gateways a brief may name."""
import pathlib
import tempfile
import unittest

from loopdy_plugin import team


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

    def test_no_config_means_no_peers(self):
        self.assertEqual(team.peers(pathlib.Path(tempfile.mkdtemp())), [])

    def test_brief_names_other_computers_and_how_to_reach_them(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""}]
        text = team.brief("default", agents,
                         [{"name": "family", "note": "the family computer", "agents": ["eva", "sage"]}])
        self.assertIn("OTHER computers", text)
        self.assertIn("- family — the family computer: eva, sage", text)
        self.assertIn("hermes peer dm <peer>/<agent>", text)

    def test_a_peer_with_no_named_agents_still_counts(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""}]
        text = team.brief("default", agents, [{"name": "family", "note": "", "agents": []}])
        self.assertIn("- family: its main agent", text)

    def test_brief_without_peers_keeps_its_old_words(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""},
                  {"id": "nova", "name": "Nova", "role": "", "about": ""}]
        text = team.brief("default", agents, [])
        self.assertNotIn("OTHER computers", text)
        self.assertIn("## Your team", text)

    def test_a_peer_alone_still_gets_a_brief(self):
        self.assertNotEqual(team.brief("default", [{"id": "default", "name": "Juno", "role": "", "about": ""}],
                                       [{"name": "family", "note": "", "agents": []}]), "")

    def test_signature_changes_when_a_peer_is_added(self):
        agents = [{"id": "default", "name": "Juno", "role": "", "about": ""}]
        self.assertNotEqual(team._signature(agents, []),
                            team._signature(agents, [{"name": "family", "note": "", "agents": []}]))


if __name__ == "__main__":
    unittest.main()
