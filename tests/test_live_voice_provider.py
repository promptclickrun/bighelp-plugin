"""Primary subscription wire contract. Fixtures contain no credentials."""
import unittest
import asyncio
import json
import secrets
import httpx

from loopdy_plugin.live_voice_auth import LiveCredentials


class _Auth:
    async def resolve(self):
        return LiveCredentials(secrets.token_urlsafe(24), "fixture-account")


class _Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.incoming.put_nowait(json.dumps({"type":"session.started","session":{}}))
        self.sent = []
        self.closed = False
    async def recv(self):
        return await self.incoming.get()
    async def send(self, text):
        self.sent.append(json.loads(text))
    async def close(self, **_kwargs):
        self.closed = True


class LiveVoiceTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_event_diagnostics_keep_raw_types_without_frame_payloads(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider
        sdp = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        events = []
        async def handler(request):
            return httpx.Response(201, headers={"Location":"/v1/live/rtc_fixture"}, text=sdp)
        ws = _Socket()
        async def connect(url, **options):
            return ws
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = CodexLiveProvider(auth=_Auth(), http_client=client,
                                         websocket_connect=connect, on_event=events.append)
            try:
                await provider.create(sdp)
                await provider.wait_started()
                await ws.incoming.put(json.dumps({
                    "type": "unknown.provider.event", "private_text": "must not escape",
                }))
                await ws.incoming.put("not-json")
                for _ in range(100):
                    if provider.schema_mismatches >= 2:
                        break
                    await asyncio.sleep(0.001)
                self.assertEqual(provider.provider_event_types["session.started"], 1)
                self.assertEqual(provider.provider_event_types["unknown.provider.event"], 1)
                self.assertEqual(provider.schema_mismatches, 2)
                encoded = json.dumps(provider.provider_event_types)
                self.assertNotIn("must not escape", encoded)
            finally:
                await provider.close()

    async def test_real_http_serializer_attaches_sideband_once_before_returning_sdp(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider, CODEX_CALL_URL
        sdp = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        requests, sockets, events = [], [], []
        async def handle(request):
            requests.append(request)
            self.assertEqual(str(request.url), CODEX_CALL_URL)
            self.assertEqual(json.loads(request.content)["session"]["model"], "gpt-live-1-codex")
            self.assertEqual(request.headers["OpenAI-Alpha"], "quicksilver=v2")
            return httpx.Response(201, headers={"Location":"/v1/live/rtc_fixture"}, text=sdp)
        ws = _Socket()
        async def connect(url, **options):
            sockets.append(url)
            self.assertEqual(url,"wss://api.openai.com/v1/live/rtc_fixture")
            self.assertEqual(options["additional_headers"]["session-id"], requests[0].headers["session-id"])
            return ws
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            provider = CodexLiveProvider(auth=_Auth(), http_client=client, websocket_connect=connect, on_event=events.append)
            try:
                self.assertEqual(await provider.create(sdp), sdp)
                await provider.wait_started()
                await provider.append_result("delegation_a", "First result")
                await provider.append_result("delegation_b", "Second result")
                self.assertEqual([x["delegation_item_id"] for x in ws.sent], ["delegation_a", "delegation_b"])
                with self.assertRaises(Exception):
                    await provider.create(sdp)
                self.assertEqual(len(requests),1)
                self.assertEqual(len(sockets),1)
            finally:
                await provider.close()
            self.assertTrue(ws.closed)
            self.assertEqual(ws.sent[-1]["type"], "session.close")

    async def test_codex_accepts_a_followup_transcript_while_first_result_is_outstanding(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider

        sdp = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        ws, events = _Socket(), asyncio.Queue()

        async def offer(request):
            self.assertIs(json.loads(request.content)["session"]["delegation"]["ack_filler"], True)
            return httpx.Response(201, headers={"Location": "/v1/live/rtc_fixture"}, text=sdp)

        async def connect(*args, **kwargs):
            return ws

        async def next_event():
            return await asyncio.wait_for(events.get(), timeout=2)

        def say_and_delegate(identifier, question):
            # Wire fixtures exercise the reader, not speech recognition or playback.
            for frame in ({"type": "turn.done", "turn": {"role": "user", "transcript": question}},
                          {"type": "delegation.created", "item": {"type": "delegation", "target": "client",
                           "id": identifier, "content": [{"type": "input_text", "text": question}]}}):
                ws.incoming.put_nowait(json.dumps(frame))

        async with httpx.AsyncClient(transport=httpx.MockTransport(offer)) as client:
            provider = CodexLiveProvider(auth=_Auth(), http_client=client, websocket_connect=connect,
                                         on_event=events.put_nowait)
            try:
                await provider.create(sdp)
                self.assertEqual((await next_event())["kind"], "started")
                for identifier, question in (("cards", "How many cards?"), ("time", "When is my meeting?")):
                    say_and_delegate(identifier, question)
                    self.assertEqual(await next_event(), {"kind": "transcript_done", "role": "user", "text": question})
                    self.assertEqual(await next_event(), {"kind": "delegation", "id": identifier, "text": question})
                self.assertEqual(ws.sent, [])  # Both turns admitted before either lookup completes.
                await provider.append_result("time", "At nine.")
                await provider.append_result("cards", "Five cards.")
                self.assertEqual([(f["delegation_item_id"], f["channel"], f["content"][0]["text"]) for f in ws.sent],
                                 [("time", "speakable", "At nine."), ("cards", "speakable", "Five cards.")])
            finally:
                await provider.close()

    async def test_subscription_denial_never_falls_back_or_reposts(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider, LiveProviderError
        called=[]
        async def handler(request):
            called.append(str(request.url))
            return httpx.Response(403, text="untrusted provider body must not escape")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider=CodexLiveProvider(auth=_Auth(),http_client=client)
            with self.assertRaises(LiveProviderError) as error:
                await provider.create("v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n")
            self.assertEqual(error.exception.code,"access_denied")
            self.assertNotIn("untrusted",str(error.exception))
            self.assertEqual(len(called),1)


class LiveVoiceProviderTests(unittest.TestCase):
    def test_both_providers_wait_for_a_complete_request_before_delegating(self):
        # GPT-Live-1 has no turn-detection setting; its instructions are the only lever.
        from loopdy_plugin.live_voice_provider import DEFAULT_INSTRUCTIONS, PublicLiveProvider

        for instructions in (DEFAULT_INSTRUCTIONS, PublicLiveProvider.default_instructions):
            text = instructions.lower()
            for phrase in ("pause mid-thought", "sounds complete", "never delegate half a sentence",
                           "keep listening"):
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, text)
            self.assertLess(len(instructions.encode("utf-8")), 16384)

    def test_both_providers_hand_over_new_requests_while_earlier_work_runs(self):
        # The app runs every delegated request at once, beside earlier ones.
        from loopdy_plugin.live_voice_provider import DEFAULT_INSTRUCTIONS, PublicLiveProvider

        for instructions in (DEFAULT_INSTRUCTIONS, PublicLiveProvider.default_instructions):
            text = instructions.lower()
            for phrase in ("side by side", "without waiting for earlier work", "keep talking"):
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, text)

    def test_public_provider_acknowledges_then_delegates_in_the_same_response(self):
        from loopdy_plugin.live_voice_provider import PublicLiveProvider

        text = PublicLiveProvider.default_instructions.lower()
        for phrase in ("one short, natural line in your own words", "on it, checking now",
                       "then delegate in the same response", "never say you are checking without delegating",
                       "never imply the work is done"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)
        self.assertLess(len(text.encode("utf-8")), 16384)

    def test_subscription_requests_provider_ack_without_asking_the_model_to_repeat_it(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider, DEFAULT_INSTRUCTIONS, PublicLiveProvider

        payload = CodexLiveProvider(auth=_Auth())._create_payload(
            "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n", DEFAULT_INSTRUCTIONS, "cove", ())
        self.assertIs(payload["session"]["delegation"]["ack_filler"], True)
        self.assertNotIn("first say one short", DEFAULT_INSTRUCTIONS)
        public = PublicLiveProvider(mode="api_key", api_key="test-key")._create_payload(
            "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n", PublicLiveProvider.default_instructions, "marin", ())
        self.assertEqual(public["session"]["delegation"], {"type": "client"})

    def test_both_gpt_live_options_carry_the_chat_with_each_messages_role(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider, PublicLiveProvider

        chat = ({"role": "user", "text": "My locker code is 4417."}, {"role": "assistant", "text": "Got it."})
        sdp = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
        codex = CodexLiveProvider(auth=_Auth())._create_payload(sdp, "You are Nova.", "cove", chat)
        public = PublicLiveProvider(mode="api_key", api_key="test-key")._create_payload(sdp, "You are Nova.", "marin", chat)
        for payload in (codex, public):
            instructions = payload["session"]["instructions"]
            self.assertTrue(instructions.startswith("You are Nova."))
            self.assertIn('[{"role": "user", "text": "My locker code is 4417."}, '
                          '{"role": "assistant", "text": "Got it."}]', instructions)
        self.assertEqual(public["session"]["input"], [])

    def test_subscription_instructions_cover_delegation_and_continued_turns(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider, DEFAULT_INSTRUCTIONS

        provider = CodexLiveProvider(auth=_Auth())
        payload = provider._create_payload(
            "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n",
            DEFAULT_INSTRUCTIONS,
            "cove",
            (),
        )
        instructions = payload["session"]["instructions"].lower()
        for phrase in (
            "current information",
            "calendar",
            "reminders",
            "health questions",
            "delegate before answering",
            "do not guess",
            "keep listening for later utterances",
            "queued for the next free speaking moment",
            "does not end the call",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, instructions)
        for phrase in ("greetings", "small talk", "brief clarification", "repeating a verified result"):
            with self.subTest(non_delegated=phrase):
                self.assertIn(phrase, instructions)
        self.assertEqual(payload["session"]["delegation"], {"type": "client", "ack_filler": True})

    def test_subscription_delegation_preserves_opaque_identity_and_task(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider
        event = CodexLiveProvider.decode_event({
            "type": "delegation.created", "item": {
                "type": "delegation", "target": "client", "id": "delegation_fixture_a",
                "content": [{"type": "input_text", "text": "Inspect the project."}],
            },
        })
        self.assertEqual(event, {"kind": "delegation", "id": "delegation_fixture_a", "text": "Inspect the project."})
        self.assertIsNone(CodexLiveProvider.decode_event({
            "type": "session.delegation.created", "id": "public-api-shape-must-not-be-adopted",
        }))

    def test_audio_interruption_is_not_task_cancellation(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider
        self.assertEqual(CodexLiveProvider.decode_event({"type": "output_audio_buffer.cleared"}),
                         {"kind": "audio_cleared"})

    def test_results_use_speakable_quicksilver_channel(self):
        from loopdy_plugin.live_voice_provider import CodexLiveProvider
        frames = CodexLiveProvider.result_frames("delegation_fixture_a", "Finished: " + "🧑🏾\u200d💻" * 150)
        self.assertGreater(len(frames), 1)
        self.assertEqual("".join(x["content"][0]["text"] for x in frames), "Finished: " + "🧑🏾\u200d💻" * 150)
        for frame in frames:
            self.assertEqual(frame["type"], "delegation.context.append")
            self.assertEqual(frame["delegation_item_id"], "delegation_fixture_a")
            self.assertEqual(frame["channel"], "speakable")
            self.assertLessEqual(len(frame["content"][0]["text"].encode()), 500)
