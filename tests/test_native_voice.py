"""Native media ownership and at-most-once boundaries; no real provider calls."""
import asyncio
from dataclasses import replace
import json
import unittest

from loopdy_plugin.live_voice_provider import LiveProviderError
from loopdy_plugin.native_context import NativeContext, NativeAPIError
from loopdy_plugin.native_voice import NativeVoiceHub, _Offer, _Transcript
from loopdy_plugin.voice_history import Snapshot
from pydantic import ValidationError

SDP = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"


class Provider:
    def __init__(self, **kwargs):
        self.event = kwargs["on_event"]
        self.creates = 0
        self.results = []
        self.quiet = []
        self.closed = False
        self.provider_event_types = {}
        self.schema_mismatches = 0

    async def create(self, sdp, **kwargs):
        self.creates += 1
        self.create_kwargs = kwargs
        await self.event({"kind": "started"})
        return SDP

    async def append_result(self, identifier, text, **kwargs):
        self.results.append((identifier, text))
        if kwargs.get("quiet"):
            self.quiet.append(identifier)

    async def close(self):
        self.closed = True


class NativeVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.providers = []
        def factory(**kwargs):
            provider = Provider(**kwargs)
            self.providers.append(provider)
            return provider
        self.briefs = []
        def brief(profile, *, delegation, language="English", agent_name="", person="", place="", time_zone=""):
            self.briefs.append((profile, delegation))
            self.languages = getattr(self, "languages", []) + [language]
            self.contexts = getattr(self, "contexts", []) + [(agent_name, person, place, time_zone)]
            return f"You are {profile}."
        self.mints = []
        async def mint(instructions, voice, *, key):
            self.mints.append((instructions, voice, key))
            return {"transport": "websocket", "url": "wss://gemini.example/ws", "token": "auth_tokens/one",
                    "model": "models/gemini-3.8-live", "expiresAt": 1_900_000_000}
        self.snapshot = Snapshot()
        self.read_chats = []
        def history(profile, session):
            self.read_chats.append((profile, session))
            return self.snapshot
        self.hub = NativeVoiceHub(provider_factory=factory, lease_seconds=30, brief=brief,
                                  gemini_mint=mint, gemini_key=lambda: "gemini-key", history=history)
        self.owner = NativeContext("fixture", "alice", None, "default", ("native-voice-v1",), "runtime")
        self.fields = {"agentId": "default", "sessionId": "stored", "voiceId": "voice_fixture",
                       "provider": "codex_subscription", "voice": "cove", "sdp": SDP}

    async def asyncTearDown(self):
        await self.hub.shutdown()

    async def offer(self):
        return await self.hub.offer(self.owner, self.fields)

    async def test_provider_is_reused_without_cloud_and_repeat_offer_never_allocates(self):
        self.assertEqual((await self.offer())["sdp"], SDP)
        with self.assertRaises(NativeAPIError):
            await self.offer()
        self.assertEqual(len(self.providers), 1)
        self.assertEqual(self.providers[0].creates, 1)
        page = self.hub.poll(self.owner, self.fields, after=0)
        self.assertEqual(page["events"][0]["event"]["kind"], "started")

    async def test_owner_profile_session_and_runtime_cannot_adopt_call(self):
        await self.offer()
        for owner, fields in [
            (replace(self.owner, user_id="bob"), self.fields),
            (replace(self.owner, runtime_id="replacement"), self.fields),
            (self.owner, dict(self.fields, agentId="other")),
            (self.owner, dict(self.fields, sessionId="other")),
        ]:
            with self.assertRaises(NativeAPIError):
                self.hub.poll(owner, fields, after=0)
            with self.assertRaises(NativeAPIError):
                await self.hub.close(owner, fields)

    async def test_close_winning_offer_race_consumes_id_without_allocating(self):
        await self.hub.close(self.owner, self.fields)
        with self.assertRaises(NativeAPIError):
            await self.offer()
        self.assertEqual(self.providers, [])

    async def test_nonfatal_error_does_not_hang_up_and_result_cannot_replay(self):
        await self.offer()
        provider = self.providers[0]
        await provider.event({"kind": "provider_error", "fatal": False, "code": "upstream_error"})
        self.assertFalse(provider.closed)
        await provider.event({"kind": "delegation", "id": "item-one", "text": "Check tomorrow's calendar"})
        fields = dict(self.fields, delegationId="item-one", text="Hermes returned three events.")
        await self.hub.result(self.owner, fields)
        with self.assertRaises(NativeAPIError):
            await self.hub.result(self.owner, fields)
        self.assertEqual(provider.results, [("item-one", "Hermes returned three events.")])
        with self.assertRaises(NativeAPIError):
            await self.hub.result(self.owner, dict(fields, delegationId="unseen"))

    async def test_poll_reports_payload_free_provider_diagnostics_and_turn_counters(self):
        await self.offer()
        provider = self.providers[0]
        provider.provider_event_types = {
            "session.started": 1,
            "delegation.created": 1,
            "private_text": "must not escape",
            "\ud800": 99,
        }
        provider.schema_mismatches = 2
        await provider.event({"kind": "delegation", "id": "item", "text": "Check calendar"})
        await self.hub.result(self.owner, dict(self.fields, delegationId="item", text="Two events."))

        diagnostics = self.hub.poll(self.owner, self.fields, after=0)["diagnostics"]
        self.assertEqual(set(diagnostics), {
            "providerEventTypes", "schemaMismatches", "admittedDelegations", "appendedResults",
        })
        self.assertEqual(diagnostics["providerEventTypes"], {
            "session.started": 1, "delegation.created": 1,
        })
        self.assertEqual(diagnostics["schemaMismatches"], 2)
        self.assertEqual(diagnostics["admittedDelegations"], 1)
        self.assertEqual(diagnostics["appendedResults"], 1)
        encoded = json.dumps(diagnostics)
        self.assertNotIn("Check calendar", encoded)
        self.assertNotIn("Two events", encoded)
        self.assertNotIn("must not escape", encoded)

    async def test_cancel_before_poll_removes_only_the_named_handoff(self):
        await self.offer()
        provider = self.providers[0]
        async def delegate(identifier, text):
            await provider.event({"kind": "delegation", "id": identifier, "text": text})
        await delegate("a", "Check calendar")
        await delegate("b", "Count cards")
        await delegate("c", "VOICE/CANCEL Count cards")
        await delegate("c", "VOICE/CANCEL Count cards")  # provider retry
        rows = self.hub.poll(self.owner, self.fields, after=0)["events"]
        self.assertEqual([r["event"]["id"] for r in rows if r["event"]["kind"] == "delegation"], ["a"])
        self.assertEqual([r["sequence"] for r in rows], list(range(1, len(rows) + 1)))
        self.assertEqual(provider.results, [("c", "I cancelled that lookup before it started.")])
        with self.assertRaises(NativeAPIError):
            await self.hub.result(self.owner, dict(self.fields, delegationId="b", text="stale"))
        await self.hub.result(self.owner, dict(self.fields, delegationId="a", text="Calendar answer"))
        self.assertEqual(provider.results[-1], ("a", "Calendar answer"))
        self.assertFalse(provider.closed)

    async def test_cancel_after_handoff_dismisses_only_its_late_result_and_keeps_listening(self):
        await self.offer()
        provider = self.providers[0]
        async def delegate(identifier, text):
            await provider.event({"kind": "delegation", "id": identifier, "text": text})
        await delegate("a", "Count cards")
        await delegate("b", "Check calendar")
        self.hub.poll(self.owner, self.fields, after=0)  # potentially in the app, even without a second poll
        await provider.event({"kind": "audio_cleared"})
        await delegate("c", "VOICE/CANCEL Count cards")
        self.assertIn("dismissed", provider.results[-1][1].lower())
        self.assertIn("may still", provider.results[-1][1])
        await self.hub.result(self.owner, dict(self.fields, delegationId="b", text="Calendar answer"))
        await self.hub.result(self.owner, dict(self.fields, delegationId="a", text="Card answer"))
        self.assertIn(("b", "Calendar answer"), provider.results)
        self.assertNotIn(("a", "Card answer"), provider.results)
        self.assertEqual(provider.quiet, ["a"])
        await delegate("next", "Check weather")
        rows = self.hub.poll(self.owner, self.fields, after=3)["events"]
        self.assertEqual(rows[-1]["event"]["id"], "next")
        self.assertFalse(provider.closed)

    async def test_dismiss_before_poll_leaves_the_lookup_available_to_the_app(self):
        await self.offer()
        provider = self.providers[0]
        await provider.event({"kind": "delegation", "id": "a", "text": "Count cards"})
        await provider.event({"kind": "delegation", "id": "d", "text": "VOICE/DISMISS Count cards"})
        page = self.hub.poll(self.owner, self.fields, after=0)
        self.assertEqual([r["event"]["id"] for r in page["events"] if r["event"]["kind"] == "delegation"], ["a"])
        await self.hub.result(self.owner, dict(self.fields, delegationId="a", text="Five cards"))
        self.assertNotIn(("a", "Five cards"), provider.results)
        self.assertEqual(provider.quiet, ["a"])

    async def test_ambiguous_or_unknown_control_never_enters_the_chat(self):
        await self.offer()
        provider = self.providers[0]
        for identifier, text in [("a", "Check cards"), ("b", "Check cards"), ("c", "VOICE/CANCEL Check cards"),
                                 ("d", "VOICE/DISMISS different request"), ("e", "VOICE/STOP")]:
            await provider.event({"kind": "delegation", "id": identifier, "text": text})
        page = self.hub.poll(self.owner, self.fields, after=0)
        self.assertEqual([r["event"]["id"] for r in page["events"] if r["event"]["kind"] == "delegation"], ["a", "b"])
        self.assertEqual([identifier for identifier, _ in provider.results], ["c", "d", "e"])
        self.assertFalse(provider.closed)

    async def test_followup_finishes_first_and_old_command_cannot_cancel_a_repeated_request(self):
        await self.offer()
        provider = self.providers[0]
        async def delegate(identifier, text):
            await provider.event({"kind": "delegation", "id": identifier, "text": text})
        await delegate("a", "Count cards")
        await delegate("b", "Check calendar")
        self.hub.poll(self.owner, self.fields, after=0)
        await delegate("s", "VOICE/STATUS Count cards")
        await self.hub.result(self.owner, dict(self.fields, delegationId="b", text="Calendar answer"))
        await self.hub.result(self.owner, dict(self.fields, delegationId="a", text="Card answer"))
        self.assertEqual(provider.results, [("s", "I haven't received the answer yet."),
                                            ("b", "Calendar answer"), ("a", "Card answer")])
        await delegate("b2", "Check calendar")
        await delegate("c", "VOICE/CANCEL Check calendar")
        rows = self.hub.poll(self.owner, self.fields, after=3)["events"]
        self.assertEqual([r["event"]["id"] for r in rows if r["event"]["kind"] == "delegation"], ["b2"])

    async def test_unavailable_control_ack_does_not_end_or_replay_work(self):
        await self.offer()
        provider = self.providers[0]
        await provider.event({"kind": "delegation", "id": "a", "text": "Count cards"})
        async def unavailable(*args):
            raise LiveProviderError("disconnected", stage="append")
        provider.append_result = unavailable
        event = {"kind": "delegation", "id": "c", "text": "VOICE/CANCEL Count cards"}
        await provider.event(event)
        await provider.event(event)
        page = self.hub.poll(self.owner, self.fields, after=0)
        self.assertFalse(page["closed"])
        self.assertEqual([r["event"]["kind"] for r in page["events"]],
                         ["started", "delegation_cancelled", "provider_error"])
        self.assertFalse(page["events"][-1]["event"]["fatal"])

    async def test_lost_append_receipt_is_not_retried(self):
        await self.offer()
        provider = self.providers[0]
        await provider.event({"kind": "delegation", "id": "item", "text": "Hello"})
        async def uncertain(*args, **kwargs):
            provider.results.append(args)
            raise OSError("lost receipt")
        provider.append_result = uncertain
        fields = dict(self.fields, delegationId="item", text="Verified reply")
        with self.assertRaises(OSError):
            await self.hub.result(self.owner, fields)
        with self.assertRaises(NativeAPIError):
            await self.hub.result(self.owner, fields)
        self.assertEqual(len(provider.results), 1)

    async def test_expired_media_does_not_submit_or_cancel_a_hermes_turn(self):
        self.hub.lease_seconds = 0.01
        await self.offer()
        await asyncio.sleep(0.03)
        self.assertTrue(self.providers[0].closed)
        self.assertTrue(self.hub.poll(self.owner, self.fields, after=0)["closed"])

    # Each call's voice model is the agent; Gemini calls are only a token.

    async def test_gpt_live_speaks_with_the_agents_own_brief(self):
        await self.hub.offer(self.owner, dict(self.fields, language="Spanish"))
        self.assertEqual(self.languages, ["Spanish"])
        self.assertEqual(self.briefs, [("default", "codex")])
        self.assertEqual(self.providers[0].create_kwargs["instructions"], "You are default.")
        self.assertEqual(self.providers[0].create_kwargs["voice"], "cove")

    async def test_the_phones_context_reaches_both_providers_briefs(self):
        context = {"agentName": "Juno", "personName": "Sam", "place": "Austin, Texas, United States",
                   "timeZone": "America/Chicago"}
        await self.hub.offer(self.owner, dict(self.fields, **context))
        await self.hub.close(self.owner, self.fields)
        await self.hub.offer(self.owner, dict(self.fields, provider="gemini", voice="Charon", sdp="",
                                              voiceId="voice_fixture_gemini", **context))
        self.assertEqual(self.contexts, [("Juno", "Sam", "Austin, Texas, United States", "America/Chicago")] * 2)
        self.assertEqual(self.briefs, [("default", "codex"), ("default", "tools")])

    async def test_an_offer_without_context_briefs_as_before(self):
        await self.offer()
        self.assertEqual(self.contexts, [("", "", "", "")])

    async def test_gemini_offer_is_a_locked_token_and_holds_nothing_here(self):
        fields = dict(self.fields, provider="gemini", voice="Charon", sdp="")
        value = await self.hub.offer(self.owner, fields)
        self.assertEqual(value, {"voiceId": "voice_fixture", "transport": "websocket", "url": "wss://gemini.example/ws",
                                 "token": "auth_tokens/one", "model": "models/gemini-3.8-live",
                                 "expiresAt": 1_900_000_000})
        self.assertEqual(self.briefs, [("default", "tools")])
        self.assertEqual(self.mints, [("You are default.", "Charon", "gemini-key")])
        self.assertEqual(self.providers, [])
        self.assertTrue(self.hub.poll(self.owner, fields, after=0)["closed"])
        with self.assertRaises(NativeAPIError):
            await self.hub.result(self.owner, dict(fields, delegationId="call", text="Done."))
        await self.hub.close(self.owner, fields)
        with self.assertRaises(NativeAPIError):
            await self.hub.offer(self.owner, fields)  # The voice ID is spent.
        await self.hub.offer(self.owner, dict(self.fields, voiceId="voice_next"))  # GPT-Live still starts.
        self.assertEqual(len(self.providers), 1)

    # Every call continues the chat it opens in.

    CHAT = (("user", "My locker code is 4417."), ("assistant", "Got it, 4417."))

    def chat(self, **extra):
        self.snapshot = Snapshot(tuple({"role": role, "text": text} for role, text in self.CHAT), **extra)

    async def test_gpt_live_starts_with_the_chats_messages_as_items_with_their_roles(self):
        self.chat(working="Sort my downloads.")
        await self.offer()
        kwargs = self.providers[0].create_kwargs
        self.assertEqual(self.read_chats, [("default", "stored")], "The chat the offer names, read before the call")
        self.assertEqual([(entry["role"], entry["text"]) for entry in kwargs["context"]], list(self.CHAT))
        self.assertIn("continues the chat", kwargs["instructions"])
        self.assertIn('<request>\nSort my downloads.\n</request>', kwargs["instructions"])

    async def test_gemini_gets_the_same_chat_in_its_locked_instruction(self):
        self.chat(summary="Prefers trains.")
        await self.hub.offer(self.owner, dict(self.fields, provider="gemini", voice="Charon", sdp=""))
        instructions = self.mints[0][0]
        self.assertIn("continues the chat", instructions)
        self.assertIn("Prefers trains.", instructions)
        self.assertIn('{"role": "user", "text": "My locker code is 4417."}', instructions)
        self.assertIn('{"role": "assistant", "text": "Got it, 4417."}', instructions)

    async def test_an_empty_chat_starts_as_before(self):
        await self.offer()
        self.assertEqual(self.providers[0].create_kwargs["instructions"], "You are default.")
        self.assertEqual(self.providers[0].create_kwargs["context"], [])

    async def test_the_oldest_messages_give_way_to_a_long_brief(self):
        self.hub.brief = lambda *args, **kwargs: "x" * 12_000
        self.snapshot = Snapshot(tuple({"role": "user", "text": f"{index} " + "y" * 700} for index in range(10)))
        await self.offer()
        kwargs = self.providers[0].create_kwargs
        from loopdy_plugin.live_voice_provider import _instructions
        self.assertLessEqual(len(_instructions(kwargs["instructions"], kwargs["context"]).encode()), 16_000)
        self.assertTrue(0 < len(kwargs["context"]) < 10)
        self.assertTrue(kwargs["context"][-1]["text"].startswith("9 "), "The newest stays")

    def test_a_transcript_names_finished_lines_with_their_roles(self):
        body = {"agentId": "default", "sessionId": "stored", "voiceId": "voice_fixture",
                "items": [{"id": "u1", "role": "user", "text": "Hi", "at": 1_794_000_000},
                          {"id": "a1", "role": "assistant", "text": "Hello", "interrupted": True, "extra": 1}]}
        items = _Transcript.model_validate(body).model_dump()["items"]
        self.assertEqual(items[0]["at"], 1_794_000_000.0)
        self.assertTrue(items[1]["interrupted"])
        for bad in ({"id": "u1", "role": "system", "text": "Hi"}, {"id": "u1", "role": "user", "text": ""},
                    {"id": "bad id", "role": "user", "text": "Hi"}):
            with self.assertRaises(ValidationError):
                _Transcript.model_validate(dict(body, items=[bad]))
        with self.assertRaises(ValidationError):
            _Transcript.model_validate(dict(body, items=[]))

    async def test_gemini_failure_reports_the_providers_fixed_reason(self):
        async def refused(*args, **kwargs):
            raise LiveProviderError("authentication_failed", stage="create", http_status=401)
        self.hub.gemini_mint = refused
        with self.assertRaises(NativeAPIError) as caught:
            await self.hub.offer(self.owner, dict(self.fields, provider="gemini", voice="Charon", sdp=""))
        self.assertEqual(caught.exception.code, "voice_provider_authentication_failed")


class OfferModelTests(unittest.TestCase):
    """The offer as the route parses it (`extra="forbid"`), so a misspelled field can't pass by."""
    BASE = {"agentId": "default", "sessionId": "stored", "voiceId": "voice_fixture", "provider": "gemini",
            "voice": "Charon"}

    def test_an_offer_takes_the_four_context_fields_or_none(self):
        offer = _Offer.model_validate({**self.BASE, "agentName": "Juno", "personName": "Sam",
                                       "place": "Austin, Texas, United States", "timeZone": "America/Chicago"})
        self.assertEqual((offer.agentName, offer.personName, offer.place, offer.timeZone),
                         ("Juno", "Sam", "Austin, Texas, United States", "America/Chicago"))
        plain = _Offer.model_validate(self.BASE)
        self.assertEqual((plain.agentName, plain.personName, plain.place, plain.timeZone), ("", "", "", ""))

    def test_a_misspelled_field_is_refused(self):
        with self.assertRaises(ValidationError):
            _Offer.model_validate({**self.BASE, "personname": "Sam"})

    def test_an_over_long_field_is_cut_instead_of_failing_the_call(self):
        # 30 family emoji: 30 characters in the app, 210 code points here.
        offer = _Offer.model_validate({**self.BASE, "personName": "\U0001F468\u200d\U0001F469\u200d\U0001F467"
                                       "\u200d\U0001F466" * 30, "place": "x" * 1_000, "timeZone": "y" * 100})
        self.assertEqual((len(offer.personName), len(offer.place), len(offer.timeZone)), (200, 300, 64))


class NativeVoiceProviderFailureTests(unittest.IsolatedAsyncioTestCase):
    """Setup failures carry the provider's fixed reason, never a generic outage."""

    async def asyncSetUp(self):
        self.providers = []
        self.failure = None
        outer = self

        class Failing(Provider):
            async def create(self, sdp, **kwargs):
                self.creates += 1
                if outer.failure == "hang":
                    await asyncio.sleep(1)
                raise outer.failure

        def factory(**kwargs):
            provider = Failing(**kwargs)
            self.providers.append(provider)
            return provider
        # Do not race cold profile and history reads against a fake provider's refusal.
        self.hub = NativeVoiceHub(provider_factory=factory, lease_seconds=30,
                                  brief=lambda profile, **kwargs: "Test call",
                                  history=lambda profile, session: Snapshot())
        self.owner = NativeContext("fixture", "alice", None, "default", ("native-voice-v1",), "runtime")
        self.fields = {"agentId": "default", "sessionId": "stored", "voiceId": "voice_fixture",
                       "provider": "codex_subscription", "voice": "cove", "sdp": SDP}

    async def asyncTearDown(self):
        await self.hub.shutdown()

    async def test_provider_refusal_reports_its_code_and_closes_the_call(self):
        self.failure = LiveProviderError("rate_limited", stage="create", allocation_state="rejected", http_status=429)
        with self.assertLogs("loopdy_plugin.native_voice", level="WARNING") as logs:
            with self.assertRaises(NativeAPIError) as caught:
                await self.hub.offer(self.owner, self.fields)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "voice_provider_rate_limited"))
        self.assertTrue(self.providers[0].closed)
        self.assertTrue(self.hub.calls["voice_fixture"].closed)
        self.assertIn("code=rate_limited stage=create http_status=429", logs.output[0])

    async def test_setup_timeout_is_named(self):
        self.hub.setup_seconds = 0.05
        self.failure = "hang"
        with self.assertRaises(NativeAPIError) as caught:
            await self.hub.offer(self.owner, self.fields)
        self.assertEqual(caught.exception.code, "voice_provider_setup_timeout")
        self.assertEqual(self.providers[0].creates, 1)
        self.assertTrue(self.providers[0].closed)

    async def test_invalid_offer_is_rejected_before_any_allocation(self):
        with self.assertRaises(NativeAPIError) as caught:
            await self.hub.offer(self.owner, dict(self.fields, sdp="v=0\r\nm=video 9 RTP/AVP 96\r\n"))
        self.assertEqual(caught.exception.code, "voice_provider_audio_only_required")
        self.assertEqual(self.providers, [])

    async def test_unexpected_code_shape_never_leaves_the_host(self):
        self.failure = LiveProviderError("Bearer sk-secret/leak", stage="create")
        with self.assertRaises(NativeAPIError) as caught:
            await self.hub.offer(self.owner, self.fields)
        self.assertEqual(caught.exception.code, "voice_provider_failed")
        self.assertNotIn("secret", caught.exception.message)
