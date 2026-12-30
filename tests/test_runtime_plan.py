"""Compatibility selection never weakens the default or admits arbitrary commands."""
import unittest
from unittest.mock import patch

from scripts import runtime_plan as plan


class RuntimePlanTests(unittest.TestCase):
    def test_voice_lookup_fix_keeps_provider_and_native_contracts(self):
        paths = ["docs/LIVE_VOICE.md", "loopdy_plugin/live_voice_provider.py", "loopdy_plugin/native_voice.py",
                 "loopdy_plugin/voice_brief.py", "tests/test_live_voice_provider.py", "tests/test_native_voice.py",
                 "tests/test_voice_brief.py"]
        proposed = plan.select([("M", path) for path in paths])
        self.assertLess(len(proposed), len(plan.ALL))
        self.assertTrue({"runtime_compatibility", "registration", "plugin_update_installation", "native_api",
                         "provider_sign_in", "native_voice", "host_telemetry"}.issubset(proposed))
        self.assertEqual(proposed, plan.select([("M", path) for path in reversed(paths)]))

    def test_mixed_leaves_union_and_shared_changes_expand_to_full(self):
        room = [("M", "loopdy_plugin/room_activity.py")]
        self.assertIn("adapter", plan.select(room))
        self.assertIn("room_activity", plan.select(room))
        self.assertIn("host_restart", plan.select(room + [("M", "loopdy_plugin/host_restart.py")]))
        for other in ["plugin.yaml", "release-files.txt", "tests/requirements.txt", "scripts/runtime_plan.py",
                      "loopdy_plugin/native_api.py", "loopdy_plugin/provider.py", "loopdy_plugin/new.py",
                      "tests/telemetry_off.py", ".github/workflows/runtime-compatibility.yml", "unknown"]:
            self.assertEqual(plan.select(room + [("M", other)]), plan.ALL)
        for status in ("R100", "D", "T", "U"):
            self.assertEqual(plan.select([(status, room[0][1])]), plan.ALL)
        self.assertEqual(plan.select([]), plan.ALL)
        self.assertEqual(plan.select([("M", "docs/README.md")]), plan.ALL)

    def test_no_empty_or_failed_green_run(self):
        for code, text in [(0, "Ran 0 tests in 0s"), (1, "Ran 1 test in 1s"), (0, ""),
                           (0, "Ran 3 tests in 0.3s\nOK (skipped=3)")]:
            with self.assertRaises(RuntimeError):
                plan.count_tests(code, text)
        self.assertEqual(plan.count_tests(0, "Ran 23 tests in 0.05s\n\nOK"), 23)


    def test_shadow_runs_every_contract_and_local_focus_only_runs_selected_suites(self):
        changes = [("M", "loopdy_plugin/native_voice.py")]
        with patch.object(plan, "diff", return_value=changes), patch.dict(plan.os.environ, HERMES_HOME="test"):
            for extra, expected in [(["--shadow"], plan.ALL), ([], plan.select(changes))]:
                with patch.object(plan.sys, "argv", ["runtime_plan", "--base", "HEAD^1", *extra]), \
                        patch.object(plan.subprocess, "run") as execute, patch.object(plan.sys, "stderr"), \
                        patch("builtins.print"):
                    execute.return_value.returncode = 0
                    execute.return_value.stderr = "Ran 1 test in 0.1s\nOK"
                    plan.main()
                    patterns = [call.args[0][-2] for call in execute.call_args_list]
                    self.assertEqual(patterns, [f"test_{name}.py" for name in expected])
                    self.assertEqual(len(plan.ALL), 10)
