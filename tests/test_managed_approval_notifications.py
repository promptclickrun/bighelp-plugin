from __future__ import annotations
import telemetry_off  # noqa: F401  (no test run posts host telemetry)

from contextlib import closing
import hashlib
import json
import sqlite3
import unittest
import uuid

from typing import Any
from loopdy_plugin.managed_notifications import ManagedNotifications
if __package__:
    from . import test_managed_notifications as fixtures
else:
    import test_managed_notifications as fixtures


class ManagedApprovalNotificationTests(unittest.TestCase):
    service: ManagedNotifications
    grant: dict[str, Any]
    calls: list[tuple[str, str, bytes, dict[str, str]]]
    now: int
    phone_public: str
    setUp = fixtures.ManagedNotificationTests.setUp
    tearDown = fixtures.ManagedNotificationTests.tearDown
    get_session = fixtures.ManagedNotificationTests.get_session
    transport = fixtures.ManagedNotificationTests.transport

    def enroll_approval(self):
        self.grant_id = str(uuid.uuid4())
        self.grant = dict(self.grant, grantId=self.grant_id,
                          eventTypes=["session.completed", "session.failed", "approval.required"])
        self.service.enroll(self.grant_id, str(uuid.uuid4()))
        self.service.register_recipient(self.grant_id, self.phone_public)
        self.service.subscribe(self.grant_id, "default", "native-session", True)
        self.calls.clear()

    def approval(self, hook: str = "pre_approval_request", **changes: Any):
        payload = dict(profile="default", session_id="native-session", session_key="runtime-session",
                       turn_id="turn-a", tool_call_id="tool-a", surface="gateway",
                       command="PRIVATE command arguments", description="PRIVATE description")
        payload.update(changes)
        self.service.observe(hook, **payload)

    def pending(self):
        with closing(sqlite3.connect(self.service.db_path)) as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT raw FROM pending WHERE state='pending' AND grant_id=? AND path='/events'",
                (self.grant_id,))]

    def test_human_approval_queues_exact_grant_owned_request_content(self):
        self.enroll_approval()
        self.service.observe("pre_llm_call", profile="default", session_id="native-session",
                             turn_id="turn-a", platform="desktop")
        self.approval()
        self.approval()
        rows = self.pending()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["eventType"], "approval.required")
        self.assertTrue(rows[0]["eventId"].startswith(self.grant_id + ":"))
        detail = self.service.event(self.grant_id, rows[0]["eventId"])["event"]
        self.assertEqual(detail["turnId"], "turn-a")
        self.assertEqual(detail["sessionId"], "native-session")
        self.assertEqual(detail["content"]["text"], "PRIVATE description")
        self.assertNotIn("requestId", detail, "The observer did not supply a native request ID")

    def test_legacy_turn_with_a_session_id_is_opaque_only_on_the_wire(self):
        self.enroll_approval()
        turn = "turn.native-session.123"
        self.approval(turn_id=turn)
        event, = self.pending()
        self.assertNotIn("native-session", json.dumps(event))
        self.assertEqual(event["turnId"], "turn." + hashlib.sha256(turn.encode()).hexdigest())
        detail = self.service.event(self.grant_id, event["eventId"])["event"]
        self.assertEqual((detail["turnId"], detail["sessionId"]), (turn, "native-session"))
        self.approval("post_approval_response", turn_id=turn, choice="deny")
        self.assertEqual(self.pending(), [])

    def test_a_sealed_alert_queued_before_the_upgrade_also_hides_the_session_on_retry(self):
        self.enroll_approval()
        turn = "turn.native-session.123"
        self.approval(turn_id=turn)
        event, = self.pending()
        event["turnId"] = turn
        with sqlite3.connect(self.service.db_path) as db:
            db.execute("UPDATE pending SET raw=? WHERE intent_id=?", (json.dumps(event).encode(), event["eventId"]))
        self.now += 4
        self.fail_send = True
        self.service.drain_pending()
        self.now += 4
        self.fail_send = False
        self.service.drain_pending()
        first, retry = self.event_calls()
        self.assertEqual(first[2], retry[2])
        self.assertFalse(b"native-session" in first[2])
        self.assertEqual(json.loads(first[2])["sealed"], event["sealed"])

    def test_bad_retry_detail_fails_only_that_alert_and_keeps_the_phone_enrolled(self):
        self.enroll_approval()
        for index, change in enumerate((None, "{", "[]", "{}", {"turnId": []}, {"sessionId": "wrong-session"},
                                        {"turnId": "different"}, {"eventType": "session.completed"})):
            with self.subTest(change=change):
                self.approval(turn_id=f"bad-{index}")
                event, = self.pending()
                intent = event["eventId"]
                with closing(sqlite3.connect(self.service.db_path)) as db, db:
                    if change is None:
                        db.execute("DELETE FROM events WHERE event_id=?", (intent,))
                    else:
                        if isinstance(change, dict):
                            local = json.loads(db.execute("SELECT detail_json FROM events WHERE event_id=?",
                                                          (intent,)).fetchone()[0])
                            change = json.dumps({**local, **change})
                        db.execute("UPDATE events SET detail_json=? WHERE event_id=?", (change, intent))
                self.now += 1
                good = f"good-{index}"
                self.approval(turn_id=good)
                self.calls.clear()
                self.now += 4
                self.service.drain_pending()
                self.assertEqual([json.loads(call[2])["turnId"] for call in self.event_calls()], [good])
                with closing(sqlite3.connect(self.service.db_path)) as db:
                    self.assertEqual(db.execute("SELECT state FROM pending WHERE intent_id=?",
                                                (intent,)).fetchone(), ("failed",))
                    self.assertEqual(db.execute("SELECT state FROM approval_attention WHERE event_id=?",
                                                (intent,)).fetchone(), ("retired",))

    def test_a_mismatched_or_malformed_queued_envelope_never_leaves_the_host(self):
        self.enroll_approval()
        self.approval(turn_id="valid")
        for index, change in enumerate(({"turnId": "turn.native-session.unrelated"}, {"eventId": "wrong"},
                                        {"eventType": "session.completed"}, {"sealed": None}, b"[", b"[]")):
            self.approval(turn_id=f"bad-{index}")
            with closing(sqlite3.connect(self.service.db_path)) as db, db:
                intent, raw = db.execute("SELECT event_id,raw FROM approval_attention JOIN pending "
                                         "ON event_id=intent_id WHERE turn_id=?", (f"bad-{index}",)).fetchone()
                raw = change if isinstance(change, bytes) else json.dumps({**json.loads(raw), **change}).encode()
                db.execute("UPDATE pending SET raw=? WHERE intent_id=?", (raw, intent))
        self.now += 4
        self.service.drain_pending()
        self.assertEqual([json.loads(call[2])["turnId"] for call in self.event_calls()], ["valid"])
        with closing(sqlite3.connect(self.service.db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pending WHERE state='failed'").fetchone()[0], 6)

    def test_approval_waits_for_its_owner_instead_of_sending_on_queue(self):
        self.enroll_approval()
        sent = []
        self.service._send_on_queue = lambda work: (sent.append(True), work())
        self.approval()
        self.assertEqual(sent, [])
        self.assertEqual(len(self.pending()), 1)

    def test_old_completion_only_grant_does_not_authorize_approval(self):
        self.approval()
        self.assertEqual(self.pending(), [])

    def test_smart_coalesced_or_unowned_approval_never_queues(self):
        self.enroll_approval()
        for change in ({"surface": "smart"}, {"coalesced": True}, {"profile": "other"}, {"session_id": ""}, {"tool_call_id": ""},
                       {"turn_id": ""}, {"surface": "cli"}):
            with self.subTest(change=change):
                self.approval(**dict[str, Any](change))
                self.assertEqual(self.pending(), [])

    def test_approval_is_not_offered_to_a_grant_without_that_session(self):
        self.enroll_approval()
        self.approval(session_id="unopened")
        self.assertEqual(self.pending(), [])
        with sqlite3.connect(self.service.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE grant_id=?",
                                        (self.grant_id,)).fetchone()[0], 0)

    def test_ineligible_approval_does_not_change_the_live_card(self):
        self.enroll_approval()
        for index, change in enumerate(({"platform": "subagent"}, {"profile_name": "other"}, {"coalesced": True},
                                        {"surface": "cli"}, {"tool_call_id": ""})):
            with self.subTest(change=change):
                turn = f"turn-{index}"
                self.service.observe("pre_llm_call", profile="default", session_id="native-session",
                                     turn_id=turn, platform="desktop")
                self.approval(turn_id=turn, **change)
                snapshot = self.service.work_snapshot(self.grant_id, "default", "native-session")["work"]
                self.assertEqual(snapshot["phase"], "thinking")

    def test_response_retires_unsent_tool_scoped_attention(self):
        self.enroll_approval()
        self.approval()
        self.assertEqual(len(self.pending()), 1)
        self.approval("post_approval_response", choice="notify_failed")
        self.assertEqual(self.pending(), [])
        self.now += 10
        self.service.drain_pending()
        self.assertFalse(any(path.endswith("/events") for _, path, _, _ in self.calls))

    def test_revocation_refuses_queued_approval(self):
        self.enroll_approval()
        self.approval()
        self.service.remove(self.grant_id)
        self.now += 10
        self.service.drain_pending()
        self.assertFalse(any(path.endswith("/events") for _, path, _, _ in self.calls))

    def event_calls(self):
        return [call for call in self.calls if call[1].endswith("/events")]

    def test_grace_then_frozen_retry_preserves_exact_ciphertext(self):
        self.enroll_approval()
        self.approval()
        self.service.drain_pending()
        self.assertEqual(self.event_calls(), [])
        self.now += 3
        self.fail_send = True
        self.service.drain_pending()
        self.assertEqual(len(self.event_calls()), 1)
        first = self.event_calls()[0]
        self.now += 3
        self.fail_send = False
        self.service.drain_pending()
        second = self.event_calls()[1]
        self.assertEqual(first[2], second[2])
        self.assertNotEqual(first[3]["x-loopdy-nonce"], second[3]["x-loopdy-nonce"])
        self.assertEqual(self.pending(), [])

    def test_response_before_pre_and_late_pre_cannot_resurrect(self):
        self.enroll_approval()
        self.approval("post_approval_response", choice="deny")
        self.approval()
        self.assertEqual(self.pending(), [])
        self.approval(tool_call_id="tool-b")
        self.assertEqual(len(self.pending()), 1)
        self.service.observe("on_session_end", profile="default", session_id="native-session",
                             turn_id="turn-a", interrupted=True)
        self.approval(tool_call_id="tool-c")
        self.assertEqual(self.pending(), [])

    def test_tool_end_retires_only_its_exact_attention(self):
        self.enroll_approval()
        self.approval()
        self.approval(tool_call_id="tool-b")
        self.service.observe("post_tool_call", profile="default", session_id="native-session",
                             turn_id="turn-a", tool_call_id="tool-a")
        self.approval()
        self.assertEqual(len(self.pending()), 1)
        self.now += 4
        self.service.drain_pending()
        self.assertEqual(len(self.event_calls()), 1)

    def test_new_process_drops_stale_attention_without_sending(self):
        self.enroll_approval()
        self.approval()
        self.service.close()
        self.service = ManagedNotifications(self.service.directory, transport=self.transport,
            clock=lambda: self.now, session_opener=lambda profile, read, read_only: read(self))
        self.now += 4
        self.service.drain_pending()
        self.assertEqual(self.event_calls(), [])
        self.approval()
        self.assertEqual(self.pending(), [])

    def test_api_reader_does_not_retire_live_producer_attention(self):
        self.enroll_approval()
        self.approval()
        reader = ManagedNotifications(self.service.directory, transport=self.transport,
            clock=lambda: self.now, session_opener=lambda profile, read, read_only: read(self))
        try:
            self.assertEqual(len(self.pending()), 1)
            self.now += 4
            self.service.drain_pending()
            self.assertEqual(len(self.event_calls()), 1)
        finally:
            reader.close()

    def test_expired_attention_is_never_sent(self):
        self.enroll_approval()
        self.approval()
        self.now += 61
        self.service.drain_pending()
        self.assertEqual(self.event_calls(), [])
        self.assertEqual(self.pending(), [])

    def test_response_during_final_session_check_prevents_transport(self):
        self.enroll_approval()
        self.approval()
        def opener(profile, read, read_only):
            self.approval("post_approval_response", choice="once")
            return read(self)
        self.service.session_opener = opener
        self.now += 4
        self.service.drain_pending()
        self.assertEqual(self.event_calls(), [])
        self.assertEqual(self.pending(), [])

    def test_inflight_error_cannot_resurrect_answered_approval(self):
        from loopdy_plugin.managed_notifications import ManagedNotificationError
        self.enroll_approval()
        self.approval()
        def transport(method, path, raw, headers):
            self.calls.append((method, path, raw, headers))
            self.approval("post_approval_response", choice="deny")
            raise ManagedNotificationError("synthetic_timeout", 503)
        self.service.transport = transport
        self.now += 4
        self.service.drain_pending()
        self.assertEqual(self.pending(), [])
        self.now += 20
        self.service.drain_pending()
        self.assertEqual(len(self.event_calls()), 1)

    def test_unsubscribe_fences_delayed_attention(self):
        self.enroll_approval()
        self.approval()
        self.service.subscribe(self.grant_id, "default", "native-session", False)
        self.now += 4
        self.service.drain_pending()
        self.assertEqual(self.event_calls(), [])


if __name__ == "__main__":
    unittest.main()
