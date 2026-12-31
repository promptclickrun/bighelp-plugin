"""Native routes with real Hermes auth middleware and temporary local state."""
from __future__ import annotations
import telemetry_off  # noqa: F401  (no test run posts host telemetry)

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli.dashboard_auth.base import DashboardAuthProvider, Session, TokenPrincipal
from hermes_cli.dashboard_auth.middleware import gated_auth_middleware
from hermes_cli.dashboard_auth.registry import register_provider, unregister_global_provider
from loopdy_plugin import native_api, native_context
from loopdy_plugin import room_activity
from loopdy_plugin.store import BighelpStore
from hermes_process_state import single_profile_host
from test_loopdy_card_templates import _template


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/plugins/loopdy/native"


class FixtureProvider(DashboardAuthProvider):
    name = "native-fixture"
    display_name = "Synthetic native fixture"

    def __init__(self):
        self.alice = Session("alice", "not-returned@example.invalid", "Alice", "fixture-org",
                             self.name, int(time.time()) + 3600, "fixture-access-secret",
                             "fixture-refresh-secret")
        self.tokens = {"fixture-alice": self.alice,
                       "fixture-bob": replace(self.alice, user_id="bob", display_name="Bob")}

    def start_login(self, **kwargs):
        raise NotImplementedError

    def complete_login(self, **kwargs):
        raise NotImplementedError

    def verify_session(self, *, access_token):
        return self.tokens.get(access_token)

    def refresh_session(self, **kwargs):
        raise NotImplementedError

    def revoke_session(self, **kwargs):
        raise NotImplementedError


def _forget_journals():
    """Close the notification journals a test opened, so the next test opens its own."""
    from loopdy_plugin import managed_notifications
    for instance in list(managed_notifications._instances.values()):
        instance.close()
    managed_notifications._instances.clear()


class NativeAPITests(unittest.TestCase):
    def test_dashboard_mode_uses_hermes_token_middleware_without_inventing_a_user(self):
        from hermes_cli import web_server
        app = FastAPI()
        app.state.auth_required = False
        app.middleware("http")(web_server.auth_middleware)
        app.include_router(native_api.router, prefix="/api/plugins/loopdy")
        with patch.object(web_server, "_SESSION_TOKEN", "dashboard-fixture-token"), TestClient(app) as client:
            self.assertEqual(client.get(PREFIX + "/context").status_code, 401)
            self.assertEqual(client.get(PREFIX + "/context", headers={"X-Hermes-Session-Token": "wrong"}).status_code, 401)
            response = client.get(PREFIX + "/context", headers={"X-Hermes-Session-Token": "dashboard-fixture-token"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(response.json()["principal"])
            self.assertIn("native-voice-v1", response.json()["features"])
            self.assertNotIn("native-wiki-v1", response.json()["features"])
            self.assertNotIn("dashboard-fixture-token", response.text)

    def test_native_voice_status_uses_verified_hermes_identity(self):
        payload = {"agentId": "default", "sessionId": "stored-fixture", "provider": "codex_subscription"}
        path = PREFIX + "/voice/status"
        result = self.client.post(path, headers=self.headers(), json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["available"])
        self.assertEqual(self.client.post(path, json=payload).status_code, 401)
        headers = self.headers()
        self.provider.tokens.pop("fixture-alice")
        self.assertEqual(self.client.post(path, headers=headers, json=payload).status_code, 401)

    def setUp(self):
        single_profile_host(self)
        hub_patch = patch.object(room_activity, "_HUB", room_activity.RoomActivityHub())
        hub_patch.start()
        self.addCleanup(hub_patch.stop)
        temporary = tempfile.TemporaryDirectory(prefix="loopdy-native-api-", dir=Path(tempfile.gettempdir()).resolve())
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        (self.home / "profiles/research").mkdir(parents=True)
        # Hermes counts a named profile only when it has an identity file; an empty folder is a ghost.
        (self.home / "profiles/research/config.yaml").write_text("model: {}\n", encoding="utf-8")
        self.environment = patch.dict(os.environ, {"HERMES_HOME": str(self.home), "HOME": str(self.home)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.store = BighelpStore(self.home / "fixture.sqlite3")
        self.service_patch = patch("loopdy_plugin.adapter.get_service", return_value=SimpleNamespace(store=self.store))
        self.service_patch.start()
        self.addCleanup(self.service_patch.stop)
        self.provider = FixtureProvider()
        register_provider(self.provider)
        self.addCleanup(unregister_global_provider, self.provider.name, self.provider)
        app = FastAPI()
        app.state.auth_required = True
        app.middleware("http")(gated_auth_middleware)
        app.include_router(native_api.router, prefix="/api/plugins/loopdy")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.addCleanup(_forget_journals)

    def context(self, token="fixture-alice"):
        return self.client.get(PREFIX + "/context", headers={"Authorization": "Bearer " + token})

    def headers(self, token="fixture-alice"):
        context = self.context(token)
        self.assertEqual(context.status_code, 200, context.text)
        return {"Authorization": "Bearer " + token, "If-Match": context.headers["etag"],
                "X-Loopdy-Request-ID": str(uuid.uuid4())}

    def post(self, operation, payload, headers=None):
        return self.client.post(PREFIX + "/cards/templates/" + operation,
                                headers=self.headers() if headers is None else headers, json=payload)

    def test_context_exact_safe_identity_cookie_and_no_unimplemented_features(self):
        result = self.context()
        value = result.json()
        self.assertEqual(set(value), {"schemaVersion", "pluginVersion", "runtimeId",
                                     "servingProfileId", "principal", "features"})
        self.assertEqual(value["principal"], {"provider": "native-fixture", "userId": "alice", "displayName": "Alice"})
        expected = ["native-context-v1", "serving-profile-v1", "native-card-templates-v1", "native-voice-v1"]
        from loopdy_plugin.native_project_git import supported
        if supported():
            expected.append("native-project-git-read-v1")
        from loopdy_plugin.agent_templates import available as templates_available
        from loopdy_plugin.workspace_artifacts import available as files_available
        if templates_available():
            expected.append("native-agent-templates-v1")
        if files_available():
            expected.extend(("native-workspace-files-v1", "native-workspace-recent-v1", "native-workspace-hermes-home-v1",
                             "native-workspace-files-agents-v1"))
        from loopdy_plugin.agent_board import available as board_available
        if board_available():
            expected.extend(("native-agent-board-v1", "native-agent-board-feedback-v1",
                             "native-agent-board-goal-categories-v1", "native-agent-board-answers-v1"))
        from loopdy_plugin.native_attachments import available as attachments_available
        if attachments_available():
            expected.extend(("native-agent-attachments-v1", "native-agent-media-v1"))
        if attachments_available() and board_available():
            expected.append("native-agent-board-files-v1")
        from loopdy_plugin.host_restart import available as restart_available
        if restart_available():
            expected.append("native-host-restart-v1")
        from loopdy_plugin.people import available as people_available
        if people_available():
            expected.append("native-people-v1")
            expected.append("native-card-objects-v1")
        expected.append("native-provider-usage-v1")
        from loopdy_plugin.usage_activity import available as activity_available
        if activity_available():
            expected.append("native-usage-activity-v1")
        from loopdy_plugin.provider_sign_in import available as sign_in_available
        if sign_in_available():
            expected.append("native-provider-sign-in-v1")
        from loopdy_plugin.workflow_api import available as workflows_available, triggers_available
        if workflows_available():
            expected.extend(("native-workflows-v1", "native-workflows-edit-v1", "native-workflows-parallel-v1",
                             "native-workflows-delivery-v1", "native-workflows-outcomes-v1"))
            if triggers_available():
                expected.append("native-workflows-trigger-v1")
            from loopdy_plugin.workflow_api import code_available
            if code_available():
                expected.append("native-workflows-code-v1")
        from loopdy_plugin.live_alerts import available as live_alerts_available
        if live_alerts_available():
            expected.append("native-live-alerts-v1")
        from loopdy_plugin.quiet_hours import available as quiet_available
        if quiet_available():
            expected.append("native-notification-quiet-hours-v1")
        from loopdy_plugin.composio import available as composio_available
        if composio_available():
            expected.append("native-composio-v1")
        from loopdy_plugin.agent_talk import available as agent_talk_available
        if agent_talk_available():
            expected.append("native-agent-talk-v1")
        from loopdy_plugin.chat_activity import available as chat_activity_available
        if chat_activity_available():
            expected.append("native-chat-activity-v1")
        from loopdy_plugin.agents_activity import available as agents_activity_available
        if agents_activity_available():
            expected.append("native-agents-activity-v1")
        from loopdy_plugin.team import available as team_available
        if team_available():
            expected.append("native-team-v1")
        from loopdy_plugin.my_templates import available as my_templates_available
        if my_templates_available():
            expected.append("native-my-templates-v1")
        from loopdy_plugin.plugin_links import available as plugin_links_available
        if plugin_links_available():
            expected.append("native-agent-plugin-links-v1")
        if people_available():
            expected.append("native-image-drafts-v1")
        expected.append("native-host-telemetry-v1")
        from loopdy_plugin.bot_chat import available as bot_chat_available
        if bot_chat_available():
            expected.append("native-bot-chat-v1")
        from loopdy_plugin.voice_catalog import available as voice_catalog_available
        if voice_catalog_available():
            expected.append("native-voice-catalog-v1")
        from loopdy_plugin.native_skills_import import available as skills_import_available
        if skills_import_available():
            expected.append("native-skills-import-v1")
        from loopdy_plugin.vault_link import available as vault_link_available
        if vault_link_available():
            expected.append("native-vault-link-v1")
        expected.extend(("native-voice-gemini-v1", "native-voice-context-v1"))
        from loopdy_plugin.native_uploads import available as uploads_available
        if uploads_available():
            expected.append("native-uploads-v1")
        from loopdy_plugin.marketplace import available as marketplace_available
        if marketplace_available():
            expected.append("native-marketplace-v1")
        from loopdy_plugin.core_files import available as core_files_available
        if core_files_available():
            expected.extend(("native-core-files-v1", "native-core-files-chat-v1"))
        from loopdy_plugin.app_state import available as app_state_available
        if app_state_available():
            expected.append("native-app-state-v1")
        if people_available():
            expected.extend(("native-html-apps-v1", "native-html-products-v1", "native-browser-previews-v1"))
        from loopdy_plugin.agents_background import available as background_available
        if background_available():
            expected.extend(("native-agents-background-v1", "native-agents-today-v1", "native-agents-today-detail-v1"))
        expected.append("native-computer-screen-v1")
        if uploads_available():
            expected.append("native-uploads-small-pieces-v1")
        if background_available():
            expected.append("native-agent-deliveries-v1")
        from loopdy_plugin.chat_live import available as chat_live_available
        if chat_live_available():
            expected.append("native-chat-live-v1")
        from loopdy_plugin.spaces import available as spaces_available
        if spaces_available():
            expected.append("native-spaces-v1")
        from loopdy_plugin.voice_history import available as voice_history_available
        if "native-voice-v1" in expected and voice_history_available():
            expected.append("native-voice-history-v1")
        expected.append("native-goal-categories-v1")
        # A healthy host can exceed the original app's 64-entry limit. Verify both
        # contracts and the common precondition without dropping any assertion.
        self.assertEqual(value["features"], expected[:64])
        full = self.client.get(PREFIX + "/context", headers={
            "Authorization": "Bearer fixture-alice", "X-Bighelp-Features": "all"})
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.json(), {**value, "features": expected})
        self.assertEqual(full.headers["etag"], result.headers["etag"])
        self.assertEqual(value["servingProfileId"], "default")
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertRegex(result.headers["etag"], r'^"sha256:[0-9a-f]{64}"$')
        self.assertEqual(result.headers["etag"], self.context().headers["etag"])
        for secret in ("fixture-access-secret", "fixture-refresh-secret", "not-returned@", "fixture-org", str(self.home)):
            self.assertNotIn(secret, result.text)
        self.client.cookies.set("hermes_session_at", "fixture-alice")
        cookie = self.client.get(PREFIX + "/context")
        self.assertEqual(cookie.status_code, 200, cookie.text)
        self.assertEqual(cookie.json(), value)
        for path in ("/wiki/roots", "/groups/send", "/phone-tools/poll"):
            self.assertEqual(self.client.post(PREFIX + path).status_code, 404)

    def test_requires_real_unexpired_session_and_rechecks_revocation(self):
        self.assertEqual(self.client.get(PREFIX + "/context").status_code, 401)
        self.assertEqual(self.context("invalid").status_code, 401)
        for invalid in (
            TokenPrincipal("service", "fixture", ()),
            SimpleNamespace(provider="native-fixture", user_id="pretend"),
            replace(self.provider.alice, expires_at=0),
            replace(self.provider.alice, expires_at=True),
            replace(self.provider.alice, user_id="a" * 513),
            replace(self.provider.alice, user_id="bad\nidentity"),
            replace(self.provider.alice, display_name="\ud800"),
        ):
            with self.subTest(identity_type=type(invalid).__name__):
                self.provider.tokens["invalid-object"] = invalid
                self.assertEqual(self.context("invalid-object").status_code, 401)
        headers = self.headers()
        self.provider.tokens.pop("fixture-alice")
        self.assertEqual(self.post("list", {"agentId": "default"}, headers).status_code, 401)

    def test_loopback_no_auth_gate_does_not_invent_person(self):
        self.client.app.state.auth_required = False
        result = self.client.get(PREFIX + "/context", headers={
            "Authorization": "Bearer fixture-alice",
            "X-Hermes-Session-Token": "legacy", "X-Actor-ID": "alice",
        })
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(result.json()["principal"])
        self.assertNotIn("alice", result.text)

    def test_process_profile_ignores_request_override_and_null_is_unproven(self):
        from hermes_constants import set_hermes_home_override, reset_hermes_home_override
        first = self.context()
        token = set_hermes_home_override(self.home / "profiles/research")
        try:
            self.assertEqual(self.context().json()["servingProfileId"], "default")
            self.assertEqual(self.context().headers["etag"], first.headers["etag"])
        finally:
            reset_hermes_home_override(token)
        with patch("hermes_constants.profile_name_for_home", return_value=None):
            context = self.context()
            self.assertIsNone(context.json()["servingProfileId"])
            self.assertNotIn("serving-profile-v1", context.json()["features"])
            self.assertNotEqual(first.headers["etag"], context.headers["etag"])
        with patch("hermes_constants.profile_name_for_home", return_value="../private"):
            self.assertEqual(self.context().status_code, 503)

    def test_the_first_context_records_the_serving_runtime_once(self):
        # A plugin update started with `hermes bighelp update` completes when the restarted server loads
        # the new bytes; the first app request in a process is that proof, on hosts with no push gateway.
        recorded = []

        class Manager:
            def record_runtime_loaded(self):
                recorded.append(True)

        with patch.object(native_api, "_runtime_recorded", False), \
                patch("loopdy_plugin.plugin_update.production_manager", return_value=Manager()) as factory:
            self.assertEqual(self.context().status_code, 200)
            self.assertEqual(self.context().status_code, 200)
        self.assertEqual(recorded, [True])
        self.assertEqual(factory.call_args.args[0], self.context().json()["servingProfileId"])

    def test_context_takes_no_body_or_selected_profile_query(self):
        for path in ("/context?profile=research", "/context?actor=alice"):
            self.assertEqual(self.client.get(PREFIX + path, headers=self.headers()).status_code, 422)
        self.assertEqual(self.client.request("GET", PREFIX + "/context", headers=self.headers(),
                                            content=b"x" * 200_000).status_code, 422)

    def test_quiet_hours_are_kept_with_this_devices_notification_grant(self):
        from loopdy_plugin.managed_notifications import ManagedNotifications
        from loopdy_plugin.quiet_hours import available
        if not available():
            self.skipTest("Quiet Hours need a POSIX host with time zones")
        grant_id = str(uuid.uuid4())
        service = ManagedNotifications(self.home / "managed-fixture", transport=lambda *args: {})
        self.addCleanup(service.close)
        now = int(service.clock())
        grant = dict(grantId=grant_id, hostKeyId=service.key_id, hostPublicKey=service.public_key,
                     authorizationEpoch=1, profile="default", eventTypes=["session.completed"],
                     createdAt=now - 10, expiresAt=now + 3600, revision=1, provider="buzzkit",
                     subscriberScope="account", state="active")
        service.transport = lambda *args: {"version": 1, "grant": grant}
        service.enroll(grant_id, str(uuid.uuid4()))
        lookup = patch("loopdy_plugin.managed_notifications.get_managed_notifications", return_value=service)
        lookup.start()
        self.addCleanup(lookup.stop)
        night = {"grantId": grant_id, "enabled": True, "startMinute": 1320, "endMinute": 420,
                 "timeZone": "America/Los_Angeles"}

        def put(payload, headers=None):
            return self.client.post(PREFIX + "/notifications/quiet-hours",
                                    headers=self.headers() if headers is None else headers, json=payload)

        saved = put(night)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["quietHours"], {key: night[key] for key in night if key != "grantId"})
        self.assertEqual(saved.json()["grantId"], grant_id)
        self.assertIsInstance(saved.json()["quietNow"], bool)
        self.assertEqual(saved.headers["cache-control"], "no-store")
        self.assertEqual(service.quiet_hours(grant_id)["quietHours"]["timeZone"], "America/Los_Angeles")
        for bad in (night | {"startMinute": 1440}, night | {"endMinute": "07:00"}, night | {"enabled": 1},
                    night | {"grantId": "not-a-grant"}, night | {"timeZone": "x" * 65}, night | {"extra": True},
                    {key: night[key] for key in night if key != "timeZone"}):
            with self.subTest(bad=bad):
                self.assertEqual(put(bad).status_code, 422)
        refused = put(night | {"timeZone": "Nowhere/Land"})
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]),
                         (422, "quiet_hours_time_zone_invalid"))
        unknown = put(night | {"grantId": str(uuid.uuid4())})
        self.assertEqual((unknown.status_code, unknown.json()["error"]["code"]),
                         (404, "notification_enrollment_inactive"))
        headers = self.headers()
        headers["If-Match"] = '"stale"'
        self.assertEqual(put(night, headers).status_code, 412)
        headers = self.headers()
        headers.pop("X-Loopdy-Request-ID")
        self.assertEqual(put(night, headers).status_code, 422)

    # The notification journal: what the app is told when it can't be opened, and which one a request opens.

    LIVE_ALERTS = "native-live-alerts-v1"
    QUIET_HOURS = "native-notification-quiet-hours-v1"

    def journal_directory(self, home=None):
        return Path(home or self.home) / "plugin-data" / "loopdy" / "managed-notifications"

    def journal_instances(self):
        _forget_journals()

    def healthy_journal(self):
        from loopdy_plugin.managed_notifications import ManagedNotifications
        ManagedNotifications(self.journal_directory(), transport=lambda *args: {}).close()
        self.journal_instances()

    def break_journal(self, how):
        directory = self.journal_directory()
        if how == "journal_mode":
            os.chmod(directory / "journal.sqlite3", 0o644)
        elif how == "symlinked_folder":
            moved = self.home / "moved-journal"
            directory.rename(moved)
            directory.symlink_to(moved, target_is_directory=True)
        elif how == "oversized_key":
            (directory / "host-key.pem").write_bytes(b"x" * 5_000)
        self.journal_instances()

    def capture_telemetry(self):
        from loopdy_plugin import host_telemetry
        stream = host_telemetry._new_stream()
        for manager in (patch.dict(sys.modules, {host_telemetry._SHARED_STREAM: stream}),
                        patch.object(host_telemetry, "_ensure_sender", lambda stream: None),
                        patch.dict(os.environ)):
            manager.start()
            self.addCleanup(manager.stop)
        for name in ("DO_NOT_TRACK", "BIGHELP_TELEMETRY", "LOOPDY_TELEMETRY"):
            os.environ.pop(name, None)
        return lambda: [(event["name"], event["p"]) for event in stream.events]

    def listen(self, headers=None):
        grant = {"grantId": str(uuid.uuid4()), "recipientKeyId": "A" * 43}
        return self.client.post(PREFIX + "/alerts/listen", headers=self.headers() if headers is None else headers,
                                json={"listenerId": str(uuid.uuid4()), "grants": [grant], "waitSeconds": 0})

    def test_a_healthy_journal_lists_instant_alerts_and_quiet_hours_as_before(self):
        from loopdy_plugin.live_alerts import available as live_alerts_available
        from loopdy_plugin.quiet_hours import available as quiet_available
        if not (live_alerts_available() and quiet_available()):
            self.skipTest("notifications need a POSIX host")
        self.healthy_journal()
        sent = self.capture_telemetry()
        value = self.context().json()
        self.assertIn(self.LIVE_ALERTS, value["features"])
        self.assertIn(self.QUIET_HOURS, value["features"])
        self.assertNotIn("unavailable", value)
        self.assertEqual(self.context().headers["etag"], self.context().headers["etag"])
        refused = self.listen()
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (404, "live_alerts_not_enrolled"))
        self.assertEqual(sent(), [])

    def test_a_journal_that_cannot_open_is_not_advertised_and_the_cause_is_reported(self):
        from loopdy_plugin.live_alerts import available as live_alerts_available
        if not live_alerts_available():
            self.skipTest("notifications need a POSIX host")
        cases = (("journal_mode", "notification_private_storage_required"),
                 ("symlinked_folder", "notification_private_storage_required"),
                 ("oversized_key", "notification_identity_invalid"))
        for how, code in cases:
            with self.subTest(how=how):
                shutil.rmtree(self.home / "plugin-data", ignore_errors=True)
                self.healthy_journal()
                self.break_journal(how)
                sent = self.capture_telemetry()
                first = self.context()
                value = first.json()
                self.assertNotIn(self.LIVE_ALERTS, value["features"])
                self.assertNotIn(self.QUIET_HOURS, value["features"])
                self.assertEqual(value["unavailable"], {self.LIVE_ALERTS: code, self.QUIET_HOURS: code})
                self.assertEqual(self.context().headers["etag"], first.headers["etag"],
                                 "a skipped capability must not change the context on every request")
                self.assertIn(("error", {"code": code, "stage": "native_route"}), sent())
                with self.assertLogs("hermes.plugins.bighelp", level="WARNING") as logs, \
                        patch.object(native_context, "_startup_advertisement_logged", False):
                    native_context.log_native_feature_startup()
                text = "\n".join(logs.output)
                self.assertIn(self.LIVE_ALERTS, text)
                self.assertIn(code, text)
                self.assertNotIn(str(self.home), text)
                self.assertNotIn(str(self.home), json.dumps(sent()))
                self.assertNotIn(str(self.home), first.text)

    def test_a_journal_that_breaks_after_the_context_still_answers_the_same_and_says_why(self):
        from loopdy_plugin.live_alerts import available as live_alerts_available
        if not live_alerts_available():
            self.skipTest("notifications need a POSIX host")
        for how, code in (("journal_mode", "notification_private_storage_required"),
                          ("symlinked_folder", "notification_private_storage_required"),
                          ("oversized_key", "notification_identity_invalid")):
            with self.subTest(how=how):
                shutil.rmtree(self.home / "plugin-data", ignore_errors=True)
                self.healthy_journal()
                self.break_journal(how)
                sent = self.capture_telemetry()
                # The app's context was made while the journal worked; the request meets the broken one.
                with patch.object(native_context, "_journal_problem", return_value=None):
                    with self.assertLogs("loopdy_plugin.native_api", level="WARNING") as logs:
                        refused = self.listen()
                self.assertEqual((refused.status_code, refused.json()["error"]["code"]),
                                 (503, "live_alerts_unavailable"))
                self.assertIn("Bighelp live alerts unavailable: " + code, "\n".join(logs.output))
                self.assertNotIn(str(self.home), "\n".join(logs.output))
                events = sent()
                self.assertIn(("error", {"code": code, "stage": "native_route"}), events)
                self.assertIn(("error", {"code": "live_alerts_unavailable", "stage": "native_route"}), events)
                self.assertNotIn(str(self.home), json.dumps(events))
                self.assertNotIn(str(self.home), refused.text)

    def test_a_profile_scoped_request_opens_that_profiles_journal_as_before(self):
        from loopdy_plugin.live_alerts import available as live_alerts_available
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        if not live_alerts_available():
            self.skipTest("notifications need a POSIX host")
        profile_home = self.home / "profiles" / "research"
        app = FastAPI()
        app.state.auth_required = True

        @app.middleware("http")
        async def scoped_to_a_profile(request, call_next):
            token = set_hermes_home_override(profile_home)
            try:
                return await call_next(request)
            finally:
                reset_hermes_home_override(token)

        app.middleware("http")(gated_auth_middleware)
        app.include_router(native_api.router, prefix="/api/plugins/loopdy")
        with TestClient(app) as scoped:
            headers = self.headers()
            self.assertIn(self.LIVE_ALERTS, scoped.get(PREFIX + "/context", headers=headers).json()["features"])
            grant = {"grantId": str(uuid.uuid4()), "recipientKeyId": "A" * 43}
            answered = scoped.post(PREFIX + "/alerts/listen", headers=self.headers(), json={
                "listenerId": str(uuid.uuid4()), "grants": [grant], "waitSeconds": 0})
        self.assertEqual((answered.status_code, answered.json()["error"]["code"]), (404, "live_alerts_not_enrolled"))
        self.assertTrue(self.journal_directory(profile_home).exists(), "the profile's own journal was opened")
        self.journal_instances()

    def test_a_briefly_unreadable_journal_keeps_the_capabilities_and_the_context_unchanged(self):
        import sqlite3
        from loopdy_plugin.live_alerts import available as live_alerts_available
        from loopdy_plugin.quiet_hours import available as quiet_available
        if not (live_alerts_available() and quiet_available()):
            self.skipTest("notifications need a POSIX host")
        self.healthy_journal()
        sent = self.capture_telemetry()
        healthy = self.context()
        self.journal_instances()
        with patch("loopdy_plugin.managed_notifications.ManagedNotifications",
                   side_effect=sqlite3.OperationalError("database is locked")):
            busy = self.context()
        self.assertIn(self.LIVE_ALERTS, busy.json()["features"])
        self.assertIn(self.QUIET_HOURS, busy.json()["features"])
        self.assertNotIn("unavailable", busy.json())
        self.assertEqual(busy.headers["etag"], healthy.headers["etag"])
        self.assertEqual(sent(), [])

    def test_the_app_reads_and_sets_the_hosts_telemetry_switch(self):
        from loopdy_plugin import host_telemetry
        stream = host_telemetry._new_stream()
        modules = patch.dict(sys.modules, {host_telemetry._SHARED_STREAM: stream})
        modules.start()
        self.addCleanup(modules.stop)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("DO_NOT_TRACK", "BIGHELP_TELEMETRY", "LOOPDY_TELEMETRY"):
            os.environ.pop(name, None)
        path = PREFIX + "/telemetry"

        def state(headers=None):
            return self.client.get(path, headers=self.headers() if headers is None else headers)

        def put(payload, headers=None):
            return self.client.put(path, headers=self.headers() if headers is None else headers, json=payload)

        def shown(enabled, app, locked):
            return {"version": 1, "enabled": enabled, "appEnabled": app, "lockedOff": locked}

        headers = self.headers()
        first = state(headers)
        self.assertEqual((first.status_code, first.json()), (200, shown(True, True, False)))
        self.assertEqual(first.headers["cache-control"], "no-store")
        self.assertEqual(first.headers["x-loopdy-request-id"], headers["X-Loopdy-Request-ID"])
        self.assertEqual(first.headers["etag"], headers["If-Match"])
        off = put({"enabled": False}, headers=self.headers())
        self.assertEqual((off.status_code, off.json()), (200, shown(False, False, False)))
        self.assertEqual(off.headers["cache-control"], "no-store")
        self.assertEqual(state().json(), shown(False, False, False))
        self.assertEqual(put({"enabled": False}).json(), shown(False, False, False), "off twice is fine")
        self.assertEqual(put({"enabled": True}).json(), shown(True, True, False))
        # The app's switch does not beat the host owner's.
        with patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            self.assertEqual(put({"enabled": True}).json(), shown(False, True, True))
            self.assertEqual(state().json(), shown(False, True, True))
        with patch.dict(os.environ, {"BIGHELP_TELEMETRY": "0"}):
            self.assertEqual(state().json(), shown(False, True, True))
        host_telemetry.set_cli_enabled(False)
        self.assertEqual(state().json(), shown(False, True, False))
        host_telemetry.set_cli_enabled(True)
        # Off through the route drops what is waiting.
        host_telemetry.tool_completed(tool="terminal", duration_ms=1, outcome="ok")
        self.assertEqual(len(stream.events), 1)
        self.assertEqual(put({"enabled": False}).json()["enabled"], False)
        self.assertEqual(len(stream.events), 0)

    def test_the_telemetry_route_follows_the_native_rules(self):
        from loopdy_plugin import host_telemetry
        modules = patch.dict(sys.modules, {host_telemetry._SHARED_STREAM: host_telemetry._new_stream()})
        modules.start()
        self.addCleanup(modules.stop)
        path = PREFIX + "/telemetry"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.put(path, json={"enabled": False}).status_code, 401)
        for method in ("get", "put"):
            call = getattr(self.client, method)
            kwargs = {"json": {"enabled": True}} if method == "put" else {}
            headers = self.headers()
            headers.pop("If-Match")
            self.assertEqual(call(path, headers=headers, **kwargs).status_code, 428)
            headers = self.headers()
            headers["If-Match"] = '"stale"'
            self.assertEqual(call(path, headers=headers, **kwargs).status_code, 412)
            for bad_id in ("not-a-uuid", str(uuid.uuid4()).upper()):
                headers = self.headers()
                headers["X-Loopdy-Request-ID"] = bad_id
                self.assertEqual(call(path, headers=headers, **kwargs).status_code, 422)
            headers = self.headers()
            refused = call(path + "?profile=x", headers=headers, **kwargs)
            self.assertEqual(refused.status_code, 422)
            self.assertEqual(refused.headers["x-loopdy-request-id"], headers["X-Loopdy-Request-ID"])
            self.assertEqual(refused.headers["cache-control"], "no-store")
        for body in ({}, {"enabled": "false"}, {"enabled": 0}, {"enabled": None}, {"enabled": False, "extra": 1},
                     {"enabled": [False]}, [], "false"):
            with self.subTest(body=body):
                refused = self.client.put(path, headers=self.headers(), json=body)
                self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (422, "invalid_request"))
        for content, kind in ((b"{not json", "application/json"), (b'{"enabled": false}', "text/plain"),
                              (b'{"enabled": false, "enabled": true}', "application/json"),
                              (b'{"enabled": NaN}', "application/json")):
            headers = {**self.headers(), "Content-Type": kind}
            self.assertEqual(self.client.put(path, headers=headers, content=content).status_code, 422)
        self.assertEqual(self.client.request("GET", path, headers=self.headers(), content=b"{}").status_code, 422)
        self.assertEqual(host_telemetry.status()["appEnabled"], True, "no bad request changed it")
        self.assertEqual(self.client.post(path, headers=self.headers(), json={"enabled": False}).status_code, 405)

    def test_the_telemetry_route_needs_the_capability(self):
        from loopdy_plugin import host_telemetry
        with patch.object(host_telemetry, "available", return_value=False):
            self.assertNotIn("native-host-telemetry-v1", self.context().json()["features"])
            refused = self.client.get(PREFIX + "/telemetry", headers=self.headers())
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (503, "host_telemetry_unavailable"))
        self.assertIn("native-host-telemetry-v1", self.context().json()["features"])

    def test_a_failure_on_the_hosts_side_is_reported_by_its_code_and_nothing_else(self):
        from loopdy_plugin import host_telemetry
        stream = host_telemetry._new_stream()
        modules = patch.dict(sys.modules, {host_telemetry._SHARED_STREAM: stream})
        modules.start()
        self.addCleanup(modules.stop)
        sender = patch.object(host_telemetry, "_ensure_sender", lambda stream: None)
        sender.start()
        self.addCleanup(sender.stop)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("DO_NOT_TRACK", "BIGHELP_TELEMETRY", "LOOPDY_TELEMETRY"):
            os.environ.pop(name, None)
        native_api._report_error(422, "invalid_request")
        native_api._report_error(412, "context_changed")
        self.assertEqual(len(stream.events), 0, "the app's own mistakes are not the host's errors")
        native_api._report_error(503, "device_tools_unavailable")
        with patch.object(host_telemetry, "status", side_effect=RuntimeError("alice@example.com /Users/alice")):
            failed = self.client.get(PREFIX + "/telemetry", headers=self.headers())
        self.assertEqual((failed.status_code, failed.json()["error"]["code"]), (503, "native_service_unavailable"))
        sent = [(event["name"], event["p"]) for event in stream.events]
        self.assertEqual(sent, [("error", {"code": "device_tools_unavailable", "stage": "native_route"}),
                                ("error", {"code": "native_service_unavailable", "stage": "native_route"})])
        self.assertNotIn("alice", json.dumps(sent))

    def test_people_speaking_records_who_writes_in_a_chat(self):
        from loopdy_plugin.people import available, store_for_profile
        if not available():
            self.skipTest("Hermes profile helpers unavailable")
        person = "11111111-1111-4111-8111-111111111111"

        def speaking(payload, headers=None):
            return self.client.post(PREFIX + "/people/speaking",
                                    headers=self.headers() if headers is None else headers, json=payload)

        noted = speaking({"agentId": "default", "sessionId": "20260930_101500_abc123",
                          "personId": person, "name": " Juno\nMira "})
        self.assertEqual(noted.status_code, 200, noted.text)
        self.assertEqual(noted.json(), {"agentId": "default", "sessionId": "20260930_101500_abc123",
                                        "name": "Juno Mira"})
        self.assertEqual(store_for_profile("default").brief_owner("20260930_101500_abc123"), (True, "Juno Mira"))
        for bad in ({"agentId": "default", "sessionId": "../x", "personId": person},
                    {"agentId": "default", "sessionId": "s1", "personId": "not-a-uuid"},
                    {"agentId": "default", "sessionId": "s1", "personId": person, "name": "x" * 401},
                    {"agentId": "default", "sessionId": "s1", "personId": person, "extra": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(speaking(bad).status_code, 422)
        self.assertEqual(speaking({"agentId": "missing", "sessionId": "s1", "personId": person}).status_code, 404)
        headers = self.headers()
        headers["If-Match"] = '"stale"'
        self.assertEqual(speaking({"agentId": "default", "sessionId": "s1", "personId": person},
                                  headers).status_code, 412)

    def test_people_speaking_records_what_the_chats_app_draws(self):
        from loopdy_plugin.people import available, store_for_profile
        if not available():
            self.skipTest("Hermes profile helpers unavailable")
        person = "11111111-1111-4111-8111-111111111111"
        chat = "20261022_101500_abc123"

        def speaking(**fields):
            return self.client.post(PREFIX + "/people/speaking", headers=self.headers(),
                                    json={"agentId": "default", "sessionId": chat, "personId": person, **fields})

        store = store_for_profile("default")
        # An older app sends no list: the note still works and the chat draws basic components only.
        older = speaking(name="Sam")
        self.assertEqual(older.status_code, 200, older.text)
        self.assertEqual(older.json(), {"agentId": "default", "sessionId": chat, "name": "Sam"})
        self.assertEqual(store.renders(chat), frozenset())
        # A current app lists what it draws; the latest note wins.
        newer = speaking(renders=["contact", "place", "music"])
        self.assertEqual(newer.status_code, 200, newer.text)
        self.assertEqual(newer.json()["renders"], ["contact", "music", "place"])
        self.assertEqual(store.renders(chat), frozenset({"contact", "place", "music"}))
        self.assertEqual(speaking(renders=["place"]).status_code, 200)
        self.assertEqual(store.renders(chat), frozenset({"place"}))
        # A newer app's unknown names are ignored, not an error.
        future = speaking(renders=["place", "event"])
        self.assertEqual(future.status_code, 200, future.text)
        self.assertEqual(future.json()["renders"], ["place"])
        self.assertEqual(speaking(renders=[]).status_code, 200)
        self.assertEqual(store.renders(chat), frozenset())
        for bad in ([f"name{number}" for number in range(17)], ["Place"], ["x" * 40], [1], "place", [None]):
            with self.subTest(bad=bad):
                self.assertEqual(speaking(renders=bad).status_code, 422)

    def test_failed_older_speaker_note_leaves_a_readable_comparison(self):
        from loopdy_plugin import html_apps, people

        chat = "20261022_101500_abc123"
        body = {"agentId": "default", "sessionId": chat, "personId": "11111111-1111-4111-8111-111111111111",
                "renders": ["contact", "place", "music", "contact_draft", "event_draft",
                            "space_draft", "html_app", "html_app_products"]}
        path = PREFIX + "/people/speaking"
        self.assertEqual(self.client.post(path, headers=self.headers(), json=body).status_code, 200)
        body["renders"].pop()
        headers = self.headers()
        headers["If-Match"] = '"stale"'
        self.assertEqual(self.client.post(path, headers=headers, json=body).status_code, 412)
        store = people.store_for_profile("default")
        self.assertIn("html_app_products", store.renders(chat))
        reply = "- [Bag](https://shop.example/products/bag) — £39"
        with patch.object(people, "current_store", lambda: store):
            result = html_apps.shopping_reply(platform="bighelp", session_id=chat, turn_id="older",
                                              response_text=reply)
        self.assertTrue(result.startswith(reply))
        card = json.loads(result.split("```loopdy-card\n")[1].split("\n```")[0])
        root = card["elements"][card["root"]]
        self.assertEqual(root["type"], "text")
        self.assertEqual(root["props"], {"value": {"literal": "Bag — £39"}})

    def test_agents_share_the_default_agents_plugins(self):
        from loopdy_plugin.plugin_links import available
        if not available():
            self.skipTest("shared plugins unavailable")

        def share(payload, headers=None):
            return self.client.post(PREFIX + "/agents/plugins/share",
                                    headers=self.headers() if headers is None else headers, json=payload)

        done = share({"agentId": "default"})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json(), {"linked": [], "kept": []}, "The default agent has nothing to share")
        self.assertEqual(share({"agentId": "missing"}).status_code, 404)
        for bad in ({"agentId": "../x"}, {"agentId": "default", "extra": 1}, {}):
            with self.subTest(bad=bad):
                self.assertEqual(share(bad).status_code, 422)
        headers = self.headers()
        headers["If-Match"] = '"stale"'
        self.assertEqual(share({"agentId": "default"}, headers).status_code, 412)

    def test_agent_board_routes_list_update_media_and_logs(self):
        from loopdy_plugin.agent_board import store_for_profile
        png = self.home / "shot.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"fixture" * 10)
        store = store_for_profile("default")
        post = store.publish("feed", title="Evening AI news", body="Three stories.", icon="🗝️",
                             images=[str(png), "https://example.com/a.jpg"], links=["https://example.com/story"])
        store.publish("goal", title="Package watch", section="tracking", note="Out for delivery", item_id="pkg")
        store.publish("goal", title="Run a 10k", category="health", item_id="run")
        store.record_activity(session_id="s1", turn_id="t1", request="Check the porch", summary="Bag delivered.",
                              category="seeing", tools=["vision_analyze"], outcome="done")
        store.record_approval(session_id="s1", description="HTTPS connection to example.com",
                              command="curl https://example.com", choice="always")

        def board(operation, payload):
            return self.client.post(PREFIX + "/board/" + operation, headers=self.headers(), json=payload)

        listed = board("list", {"agentId": "default", "kinds": ["feed"]})
        self.assertEqual(listed.status_code, 200, listed.text)
        items = listed.json()["items"]
        self.assertEqual([item["title"] for item in items], ["Evening AI news"])
        self.assertEqual(items[0]["images"], [{"index": 0, "mimeType": "image/png"}, {"url": "https://example.com/a.jpg"}])
        self.assertNotIn(str(self.home), listed.text)
        goals = {item["id"]: item for item in board("list", {"agentId": "default", "kinds": ["goal"]}).json()["items"]}
        self.assertEqual((goals["run"]["category"], goals["pkg"]["category"]), ("health", "other"))

        # The computer's own goal categories: the list comes with the board, and the app changes it.
        listed = board("list", {"agentId": "default", "kinds": ["goal"]}).json()
        self.assertEqual([row["id"] for row in listed["goalCategories"]],
                         ["health", "relationships", "finance", "career", "interests", "productivity", "other"])
        added = board("categories", {"agentId": "default", "action": "add", "name": "Home lab", "icon": "🖥️"})
        self.assertEqual(added.status_code, 200, added.text)
        self.assertIn({"id": "home-lab", "name": "Home lab", "icon": "🖥️"}, added.json()["goalCategories"])
        store.update_goal("pkg", category="Home lab")
        renamed = board("categories", {"agentId": "default", "action": "update", "id": "home-lab", "name": "Homelab"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        goals = {item["id"]: item for item in board("list", {"agentId": "default", "kinds": ["goal"]}).json()["items"]}
        self.assertEqual((goals["pkg"]["category"], goals["pkg"]["categoryName"], goals["pkg"]["categoryIcon"]),
                         ("home-lab", "Homelab", "🖥️"))
        taken = board("categories", {"agentId": "default", "action": "add", "name": "homelab"})
        self.assertEqual((taken.status_code, taken.json()["error"]["code"]), (409, "category_exists"))
        self.assertIn("Homelab", taken.json()["error"]["message"])
        self.assertEqual(board("categories", {"agentId": "default", "action": "delete", "id": "other"}).status_code, 409)
        self.assertEqual(board("categories", {"agentId": "default", "action": "delete", "id": "nope"}).status_code, 404)
        self.assertEqual(board("categories", {"agentId": "default", "action": "update", "id": "home-lab"}).status_code,
                         422)
        self.assertEqual(board("categories", {"agentId": "default", "action": "delete", "id": "home-lab"}).status_code,
                         200)
        goals = {item["id"]: item for item in board("list", {"agentId": "default", "kinds": ["goal"]}).json()["items"]}
        self.assertEqual(goals["pkg"]["category"], "other", "A removed category's goals show under other")

        liked = board("update", {"agentId": "default", "itemId": post["id"], "liked": True})
        self.assertTrue(liked.json()["item"]["liked"])
        done = board("update", {"agentId": "default", "itemId": "pkg", "status": "done"})
        self.assertEqual(done.json()["item"]["status"], "done")
        self.assertEqual(board("update", {"agentId": "default", "itemId": post["id"], "status": "done"}).status_code, 404)

        media = board("media", {"agentId": "default", "itemId": post["id"], "index": 0})
        self.assertEqual(media.json()["mimeType"], "image/png")
        self.assertEqual(board("media", {"agentId": "default", "itemId": post["id"], "index": 1}).status_code, 404)

        activity = board("activity", {"agentId": "default", "limit": 10}).json()["activity"]
        self.assertEqual((activity[0]["request"], activity[0]["summary"], activity[0]["category"]),
                         ("Check the porch", "Bag delivered.", "seeing"))
        approvals = board("approvals", {"agentId": "default"}).json()["approvals"]
        self.assertEqual((approvals[0]["description"], approvals[0]["choice"]),
                         ("HTTPS connection to example.com", "always"))
        (self.home / "SOUL.md").write_text("You are Gus.")
        (self.home / "memories").mkdir(exist_ok=True)
        (self.home / "memories" / "MEMORY.md").write_text("Dog food is Fromm.")
        identity = board("identity", {"agentId": "default"}).json()
        self.assertEqual((identity["soul"]["text"], identity["memory"]["text"], identity["user"]["text"]),
                         ("You are Gus.", "Dog food is Fromm.", ""))
        self.assertGreater(identity["soul"]["updatedAt"], 0)
        self.assertEqual(board("list", {"agentId": "missing-profile"}).status_code, 404)
        self.assertEqual(board("list", {"agentId": "default", "kinds": ["secret"]}).status_code, 422)

        # Thumbs with a reason, read state in bulk, undo, and idea → goal.
        rated = board("update", {"agentId": "default", "itemId": post["id"], "rating": "down",
                                 "reason": "Too frequent", "read": True}).json()["item"]
        self.assertEqual((rated["rating"], rated["reason"], rated["read"], rated["liked"]),
                         ("down", "Too frequent", True, False))
        self.assertEqual(board("update", {"agentId": "default", "itemId": post["id"], "rating": "meh"}).status_code, 422)
        self.assertEqual(board("update", {"agentId": "default", "itemId": post["id"],
                                          "reason": "x" * 121}).status_code, 422)
        read = board("read", {"agentId": "default", "itemIds": [post["id"], "pkg"], "read": False})
        self.assertEqual(read.json()["updated"], 2)
        self.assertEqual(board("read", {"agentId": "default", "itemIds": ["../x"]}).status_code, 422)
        hidden = board("update", {"agentId": "default", "itemId": "pkg", "dismissed": True}).json()["item"]
        self.assertTrue(hidden["dismissed"])
        self.assertFalse(board("update", {"agentId": "default", "itemId": "pkg", "dismissed": False}).json()["item"]["dismissed"])
        idea = store.publish("idea", title="Sleep by 11", icon="🌙")
        goal = board("promote", {"agentId": "default", "itemId": idea["id"]}).json()["item"]
        self.assertEqual((goal["kind"], goal["title"]), ("goal", "Sleep by 11"))
        self.assertEqual(board("promote", {"agentId": "default", "itemId": "pkg"}).status_code, 404)

        # Let's do it names the idea by id, apart from the chat message.
        twin = store.publish("idea", title="Plan a trip", item_id="trip-a")
        store.publish("idea", title="Plan a trip", item_id="trip-b")
        accepted = board("accept", {"agentId": "default", "itemId": twin["id"]})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual((accepted.json()["item"]["id"], accepted.json()["item"]["answer"]), ("trip-a", "yes"))
        self.assertEqual(accepted.headers["X-Loopdy-Request-ID"], accepted.request.headers["X-Loopdy-Request-ID"])
        self.assertEqual(accepted.headers["Cache-Control"], "no-store")
        self.assertEqual(board("accept", {"agentId": "default", "itemId": twin["id"]}).json()["item"]["answer"], "yes")
        self.assertEqual({item["id"]: item["answer"] for item in store.items(("idea",))
                          if item["id"].startswith("trip-")}, {"trip-a": "yes", "trip-b": "none"})
        self.assertEqual(board("accept", {"agentId": "default", "itemId": "pkg"}).status_code, 404)
        self.assertEqual(board("accept", {"agentId": "default", "itemId": "missing"}).status_code, 404)
        self.assertEqual(board("accept", {"agentId": "default", "itemId": "../x"}).status_code, 422)
        self.assertEqual(board("accept", {"agentId": "default", "itemId": "trip-a", "title": "x"}).status_code, 422)
        self.assertEqual(board("accept", {"agentId": "missing-profile", "itemId": "trip-a"}).status_code, 404)
        stale = self.headers()
        stale["If-Match"] = '"stale"'
        self.assertEqual(self.client.post(PREFIX + "/board/accept", headers=stale,
                                          json={"agentId": "default", "itemId": "trip-a"}).status_code, 412)

    def test_a_feed_posts_files_list_resolve_and_download_without_paths(self):
        import base64
        from loopdy_plugin import native_attachments
        from loopdy_plugin.agent_board import store_for_profile
        native_attachments._store = None
        self.addCleanup(setattr, native_attachments, "_store", None)
        (self.home / "Downloads").mkdir()
        pdf = self.home / "Downloads" / "Trip plan.pdf"
        pdf.write_bytes(b"%PDF-1.4\n" + b"q" * 4096)
        post = store_for_profile("default").publish("feed", title="Lisbon", files=[str(pdf)], item_id="lisbon")

        def call(path, payload):
            return self.client.post(PREFIX + path, headers=self.headers(), json=payload)

        listed = call("/board/list", {"agentId": "default", "kinds": ["feed"]})
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["items"][0]["files"],
                         [{"index": 0, "fileName": "Trip plan.pdf", "mimeType": "application/pdf", "byteCount": 4105,
                           "addedAt": post["updatedAt"]}])
        self.assertNotIn(str(self.home), listed.text)
        resolved = call("/attachments/board", {"agentId": "default", "itemId": post["id"], "index": 0})
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertNotIn(str(self.home), resolved.text)
        attachment = resolved.json()["attachment"]
        chunk = call("/attachments/fetch", {"agentId": "default", "attachmentId": attachment["id"], "offset": 0})
        self.assertEqual(chunk.status_code, 200, chunk.text)
        self.assertEqual(base64.b64decode(chunk.json()["data"]), pdf.read_bytes())
        self.assertIsNone(chunk.json()["nextOffset"])
        self.assertEqual(call("/attachments/board", {"agentId": "default", "itemId": post["id"],
                                                     "index": 1}).status_code, 404)
        self.assertEqual(call("/attachments/board", {"agentId": "default", "itemId": post["id"], "index": 0,
                                                     "path": str(pdf)}).status_code, 422)
        self.assertEqual(call("/attachments/board", {"agentId": "missing", "itemId": post["id"],
                                                     "index": 0}).status_code, 404)

    def test_template_headers_are_required_exact_and_echoed(self):
        headers = self.headers()
        response = self.post("list", {"agentId": "default"}, headers)
        self.assertEqual(response.json(), {"agentId": "default", "templates": []})
        self.assertEqual(response.headers["etag"], headers["If-Match"])
        self.assertEqual(response.headers["x-loopdy-request-id"], headers["X-Loopdy-Request-ID"])
        for changes, status in (({"If-Match": None}, 428), ({"If-Match": '"stale"'}, 412),
                                ({"X-Loopdy-Request-ID": None}, 422),
                                ({"X-Loopdy-Request-ID": "arbitrary"}, 422),
                                ({"Authorization": "Bearer fixture-bob"}, 412)):
            altered = {key: value for key, value in {**headers, **changes}.items() if value is not None}
            rejected = self.post("list", {"agentId": "default"}, altered)
            self.assertEqual(rejected.status_code, status)
            if status != 422:
                self.assertEqual(rejected.headers["x-loopdy-request-id"], headers["X-Loopdy-Request-ID"])
            self.assertNotIn("etag", rejected.headers)
        with patch.object(native_context, "RUNTIME_ID", uuid.uuid4().hex):
            self.assertEqual(self.post("list", {"agentId": "default"}, headers).status_code, 412)
        duplicate = list(headers.items()) + [("If-Match", headers["If-Match"])]
        self.assertEqual(self.post("list", {"agentId": "default"}, duplicate).status_code, 412)

    def test_templates_reuse_store_profiles_conflicts_and_repeat_outcomes(self):
        template = _template()
        body = {"agentId": "research", "template": template}
        installed = self.post("install", body)
        self.assertEqual(installed.status_code, 200, installed.text)
        self.assertTrue(installed.json()["changed"])
        self.assertEqual(self.store.get_card_template(profile="research", template_id=template["id"]), template)
        self.assertFalse(self.post("install", body).json()["changed"])
        self.assertEqual(self.post("list", {"agentId": "default"}).json()["templates"], [])
        listed = self.post("list", {"agentId": "research"}).json()["templates"]
        self.assertEqual(listed, [installed.json()["template"]])
        self.assertNotIn("document", listed[0])
        changed = {**template, "name": "Different immutable version"}
        self.assertEqual(self.post("install", {**body, "template": changed}).status_code, 409)
        remove = {"agentId": "research", "templateId": template["id"], "version": 2, "sha256": template["sha256"]}
        self.assertEqual(self.post("remove", remove).status_code, 409)
        remove["version"] = 1
        self.assertTrue(self.post("remove", remove).json()["changed"])
        self.assertFalse(self.post("remove", remove).json()["changed"])

    def test_unknown_profiles_and_fake_authority_or_bad_bundle_rejected(self):
        self.assertEqual(self.post("list", {"agentId": "missing"}).status_code, 404)
        for key in ("actor", "deviceId", "hostId", "authorizationEpoch", "profile", "command"):
            self.assertEqual(self.post("list", {"agentId": "default", key: "pretend"}).status_code, 422)
        for field, value in (("version", True), ("minimum_card_version", True),
                             ("sha256", "0" * 64), ("name", "x" * 121)):
            template = {**_template(), field: value}
            self.assertEqual(self.post("install", {"agentId": "default", "template": template}).status_code, 422)
        template = _template()
        template["document"]["data_sources"] = [{"url": "https://example.invalid/executable"}]
        self.assertEqual(self.post("install", {"agentId": "default", "template": template}).status_code, 422)
        self.assertEqual(self.store.list_card_templates(profile="default"), [])

    def test_malformed_nested_duplicate_and_oversize_bodies_are_bounded(self):
        path = PREFIX + "/cards/templates/list"
        for content, expected in (
            ('{"agentId":"default","agentId":"research"}', 422),
            ('{"agentId":NaN}', 422),
            ('{"agentId":"default","x":' + "[" * 40 + "0" + "]" * 40 + "}", 422),
            ("x" * (native_api.MAX_BODY_BYTES + 1), 413),
        ):
            response = self.client.post(path, headers={**self.headers(), "Content-Type": "application/json"},
                                        content=content)
            self.assertEqual(response.status_code, expected, response.text)
            self.assertLess(len(response.content), 512)
        self.assertEqual(self.client.post(path, headers=self.headers(), content="not-json").status_code, 422)

    def test_context_change_after_worker_prevents_stale_result_and_reconciles_mutation(self):
        original = native_api._templates
        def changes_identity(*args):
            result = original(*args)
            # Simulate an authority/runtime change while the event loop awaits I/O.
            native_context.RUNTIME_ID = "changed-runtime"
            return result
        before = native_context.RUNTIME_ID
        self.addCleanup(setattr, native_context, "RUNTIME_ID", before)
        with patch.object(native_api, "_templates", side_effect=changes_identity):
            response = self.post("install", {"agentId": "default", "template": _template()})
        self.assertEqual(response.status_code, 412)
        # A stale receipt is not proof that the underlying transaction rolled back.
        self.assertEqual(len(self.post("list", {"agentId": "default"}).json()["templates"]), 1)

    def test_catalog_rows_and_bytes_fail_without_truncation(self):
        template = _template()
        template["summary"] = "x" * 1000
        self.store.install_card_template(profile="default", template=template)
        with self.store._connect() as connection:
            encoded = connection.execute("SELECT template_json FROM card_templates").fetchone()[0]
            connection.executemany(
                "INSERT INTO card_templates(profile,template_id,version,name,summary,sha256,template_json,created_at,updated_at) "
                "VALUES('default',?,1,?,?,?,?,0,0)",
                [(f"fixture-{index}", template["name"], template["summary"], template["sha256"], encoded)
                 for index in range(499)],
            )
        response = self.post("list", {"agentId": "default"})
        self.assertEqual(response.status_code, 413)
        self.assertNotIn("templates", response.json())
        self.store.install_card_template(profile="default", template=_template(template_id="over-limit"))
        self.assertEqual(self.post("list", {"agentId": "default"}).json()["error"]["code"], "catalog_too_large")
        self.assertEqual(len(self.store.list_card_templates(profile="default")), 501)


class NativeStockServeTests(unittest.TestCase):
    def test_actual_stock_discovery_bearer_cookie_legacy_and_runtime_disable(self):
        script = r'''
import os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from hermes_cli.web_server import app
from hermes_cli.dashboard_auth.registry import register_provider
from test_native_api import FixtureProvider, PREFIX, _template
from loopdy_plugin import native_api
home = Path(os.environ["HERMES_HOME"])
candidate = Path(os.environ["CANDIDATE_ROOT"])
assert Path(sys.modules["hermes_cli.web_server"].__file__).resolve().parent.parent == Path(os.environ["EXPECTED_HERMES_SOURCE"])
assert Path(native_api.__file__).resolve() == candidate / "loopdy_plugin/native_api.py"
assert Path(sys.modules["hermes_dashboard_plugin_loopdy"].__file__).resolve() == candidate / "dashboard/plugin_api.py"
provider = FixtureProvider()
register_provider(provider)
app.state.auth_required = True
client = TestClient(app, base_url="http://localhost")
assert client.get(PREFIX + "/context").status_code == 401
assert client.get(PREFIX + "/context", headers={"Authorization":"Bearer bogus"}).status_code == 401
headers = {"Authorization":"Bearer fixture-alice"}
context = client.get(PREFIX + "/context", headers=headers)
assert context.status_code == 200, (context.status_code, context.text)
assert context.json()["principal"]["userId"] == client.get("/api/auth/me", headers=headers).json()["user_id"]
headers.update({"If-Match":context.headers["etag"],"X-Loopdy-Request-ID":"123e4567-e89b-42d3-a456-426614174000"})
installed = client.post(PREFIX + "/cards/templates/install", headers=headers, json={"agentId":"default","template":_template()})
assert installed.status_code == 200 and installed.json()["changed"], (installed.status_code, installed.text)
assert installed.headers["etag"] == headers["If-Match"]
client.cookies.set("hermes_session_at", "fixture-alice")
assert client.get(PREFIX + "/context").status_code == 200
client.cookies.clear()
provider.tokens.pop("fixture-alice")
assert client.post(PREFIX + "/cards/templates/list", headers=headers, json={"agentId":"default"}).status_code == 401
provider.tokens["fixture-alice"] = provider.alice
(home / "config.yaml").write_text("plugins:\n  enabled: []\n  disabled: [loopdy]\n")
assert client.get(PREFIX + "/context", headers=headers).status_code == 404
(home / "config.yaml").write_text("plugins:\n  enabled: [loopdy]\n")
app.state.auth_required = False
legacy = {"X-Hermes-Session-Token":os.environ["HERMES_DASHBOARD_SESSION_TOKEN"]}
assert client.get("/api/plugins/loopdy/capabilities", headers=legacy).status_code == 200
assert client.get(PREFIX + "/context").status_code == 401
shared = client.get(PREFIX + "/context", headers=legacy)
assert shared.status_code == 200 and shared.json()["principal"] is None
assert "native-voice-v1" in shared.json()["features"]
print("native stock mount, verified bearer/cookie, revocation, disabled gate, legacy isolation passed")
'''
        with tempfile.TemporaryDirectory(prefix="loopdy-native-stock-", dir=Path(tempfile.gettempdir()).resolve()) as directory:
            home = Path(directory) / "hermes-home"
            (home / "plugins").mkdir(parents=True)
            (home / "plugins/loopdy").symlink_to(ROOT, target_is_directory=True)
            (home / "config.yaml").write_text("plugins:\n  enabled: [loopdy]\n")
            env = {key: os.environ[key] for key in ("PATH", "PYTHONPATH") if key in os.environ}
            env.update(HOME=directory, HERMES_HOME=str(home), TMPDIR=directory,
                       PYTHONDONTWRITEBYTECODE="1", CANDIDATE_ROOT=str(ROOT),
                       EXPECTED_HERMES_SOURCE=str(Path(sys.modules["hermes_cli"].__file__).resolve().parent.parent),
                       HERMES_DASHBOARD_SESSION_TOKEN=uuid.uuid4().hex)
            result = subprocess.run([sys.executable, "-B", "-c", script], env=env,
                                    cwd=directory, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("native stock mount", result.stdout)


if __name__ == "__main__":
    unittest.main()
