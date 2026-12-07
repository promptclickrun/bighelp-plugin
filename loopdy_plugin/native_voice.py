"""Native authenticated media only. Hermes owns every delegated chat turn.

This bounded, disposable feed replaces Link's voice control channel. It does not
execute prompts, store transcripts, own jobs, or implement a second scheduler.
The native app submits work through ordinary Hermes prompt.submit and appends
the resulting answer here. Provider credentials never leave this process.

Every call's voice model is the agent itself: its brief comes from the agent's
name and SOUL.md (``voice_brief``). GPT-Live calls hold their sideband here; a
Gemini call is only a single-use token, and the phone holds the whole session.

A call continues the chat it opens in: every provider starts with that chat's
newest messages, its summary and the work still running (``voice_history``), and
the app saves what was said back into it (``transcript``) once each line ends.
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
import json
import logging
import os
import re
import time
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationInfo, field_validator

from . import gemini_live, voice_brief, voice_history
from .native_context import NativeAPIError, NativeContext, native_context
from .live_voice_provider import (
    MAX_PROVIDER_EVENT_NAME_BYTES, MAX_PROVIDER_EVENT_TYPES,
    LiveProviderError, _instructions as instructions_with_context, make_live_provider, validate_audio_sdp,
)

CAPABILITY = "native-voice-v1"
GEMINI_CAPABILITY = "native-voice-gemini-v1"
logger = logging.getLogger(__name__)
_FIXED_NAME = re.compile(r"[a-z_]{1,48}")
# GPT-Live refuses longer instructions, and Codex's carry the chat's messages too.
MAX_INSTRUCTIONS_BYTES = 16_000


def _reject(code="voice_unavailable", status=409):
    return NativeAPIError(status, code, "This native voice operation is unavailable. Reconnect explicitly when ready.")


def _profile_scope(agent_id: str):
    """The agent's own Hermes profile while voice reads its sign-in: its home and, on
    Hermes 0.21.4+, its credentials. Hosts serving several profiles refuse credential
    reads outside one, which read as "sign in again" (bighelp#14)."""
    try:
        from hermes_cli.web_server_profiles import _config_profile_scope
    except ImportError:
        return contextlib.nullcontext()
    return _config_profile_scope(agent_id)


def _provider_rejection(error: LiveProviderError) -> NativeAPIError:
    """Report the provider's fixed, payload-free reason (for example
    ``voice_provider_rate_limited``) instead of a generic outage, so the app and
    the host log can say what went wrong. Unknown shapes collapse to ``failed``."""
    code = error.code if isinstance(error.code, str) and _FIXED_NAME.fullmatch(error.code) else "failed"
    stage = error.stage if isinstance(error.stage, str) and _FIXED_NAME.fullmatch(error.stage) else "unknown"
    status = error.http_status if type(error.http_status) is int else None
    logger.warning("Bighelp native voice provider failed: code=%s stage=%s http_status=%s", code, stage, status)
    return NativeAPIError(409, "voice_provider_" + code, "The live voice provider could not complete this call.")


@dataclass
class _Call:
    owner: NativeContext
    profile: str
    session: str
    provider: object = None
    closed: bool = False
    sequence: int = 0
    events: list = field(default_factory=list)
    delegations: dict = field(default_factory=dict)
    appended: set = field(default_factory=set)
    codex_controls: bool = False
    polled_through: int = 0
    dismissed: set[str] = field(default_factory=set)
    admitted_delegations: int = 0
    appended_results: int = 0
    provider_event_types: dict[str, int] = field(default_factory=dict)
    schema_mismatches: int = 0
    lease: float = 0
    watch: asyncio.Task | None = None


class NativeVoiceHub:
    def __init__(self, *, provider_factory=make_live_provider, lease_seconds=60, setup_seconds=40,
                 brief=voice_brief.for_profile, gemini_mint=gemini_live.mint, gemini_key=gemini_live.api_key,
                 history=voice_history.snapshot):
        self.factory = provider_factory
        self.brief = brief
        self.history = history
        self.gemini_mint = gemini_mint
        self.gemini_key = gemini_key
        self.lease_seconds = lease_seconds
        self.setup_seconds = setup_seconds
        self.calls: dict[str, _Call] = {}

    def _claim(self, owner, fields):
        identifier = fields["voiceId"]
        if identifier in self.calls or len(self.calls) >= 1024:
            raise _reject("voice_id_consumed")
        call = _Call(owner, fields["agentId"], fields["sessionId"], lease=time.monotonic(),
                     codex_controls=fields.get("provider") == "codex_subscription")
        self.calls[identifier] = call  # Before any suspension/provider allocation.
        return call

    def _owned(self, owner, fields):
        call = self.calls.get(fields["voiceId"])
        if call is None or (call.owner, call.profile, call.session) != (owner, fields["agentId"], fields["sessionId"]):
            raise _reject("voice_owner_changed")
        return call

    async def offer(self, owner, fields):
        if fields["provider"] == "gemini":
            return await self._offer_gemini(owner, fields)
        try:
            validate_audio_sdp(fields["sdp"])
        except LiveProviderError as error:
            raise _provider_rejection(error) from None
        if sum(not call.closed for call in self.calls.values()) >= 4:
            raise _reject("voice_capacity", 503)
        if any(not call.closed and call.owner == owner for call in self.calls.values()):
            raise _reject("voice_already_active")
        call = self._claim(owner, fields)
        try:
            kwargs = {"mode": fields["provider"], "on_event": lambda event: self._event(call, event)}
            if fields["provider"] == "api_key":
                kwargs["api_key"] = lambda: os.environ.get("OPENAI_API_KEY", "")
            call.provider = self.factory(**kwargs)
            call.watch = asyncio.create_task(self._watch(call))
            try:
                async with asyncio.timeout(self.setup_seconds):
                    with _profile_scope(fields["agentId"]):
                        mode = "codex" if fields["provider"] == "codex_subscription" else "client"
                        instructions = self.brief(fields["agentId"], delegation=mode, **_brief_context(fields))
                    instructions, context = await self._continued(fields, instructions)
                    with _profile_scope(fields["agentId"]):
                        answer = await call.provider.create(
                            fields["sdp"], instructions=instructions, voice=fields["voice"], context=context)
            except TimeoutError:
                raise LiveProviderError("setup_timeout") from None
            if call.closed:
                raise _reject("voice_closed_during_setup")
            validate_audio_sdp(answer)
            if len(answer.encode("utf-8")) > 180_000:
                raise _reject("voice_answer_too_large")
            return {"voiceId": fields["voiceId"], "sdp": answer}
        except LiveProviderError as error:
            await self._close(call)
            raise _provider_rejection(error) from None
        except BaseException:
            await self._close(call)
            raise

    async def _offer_gemini(self, owner, fields):
        """A single-use Gemini token with this agent's brief, voice and tools locked in."""
        if any(not call.closed and call.owner == owner for call in self.calls.values()):
            raise _reject("voice_already_active")
        call = self._claim(owner, fields)
        call.closed = True  # The phone holds the session: nothing to poll, append to or close here.

        def brief_and_key():
            # Reading another profile's secrets can wait on its secret source: never on the event loop.
            with _profile_scope(fields["agentId"]):
                return (self.brief(fields["agentId"], delegation="tools", **_brief_context(fields)),
                        self.gemini_key())
        try:
            instructions, key = await asyncio.to_thread(brief_and_key)
            # Gemini's token locks its whole setup, so the chat rides in the system instruction.
            instructions = instructions_with_context(*await self._continued(fields, instructions))
            connect = await self.gemini_mint(instructions, fields["voice"], key=key)
        except LiveProviderError as error:
            raise _provider_rejection(error) from None
        return {"voiceId": fields["voiceId"], **connect}

    async def _continued(self, fields, instructions):
        """The brief and conversation items for a call that continues its chat: how to carry it on, then the
        chat's newest messages, as many as GPT-Live's instructions limit leaves room for. The snapshot is
        read before the voice model listens, so its first answer already knows the chat."""
        snapshot = await asyncio.to_thread(self.history, fields["agentId"], fields["sessionId"])
        instructions += voice_brief.continuation(messages=bool(snapshot.entries), summary=snapshot.summary,
                                                 working=snapshot.working)
        context = list(snapshot.entries)
        while context and len(instructions_with_context(instructions, context).encode("utf-8")) > MAX_INSTRUCTIONS_BYTES:
            context.pop(0)  # The oldest goes first.
        return instructions, context

    async def _event(self, call, event):
        if call.closed or not isinstance(event, dict):
            return
        self._refresh_diagnostics(call)
        kind = event.get("kind")
        if kind not in {"started", "sideband_attached", "transcript_delta", "transcript_done", "delegation",
                        "delegation_context_required", "provider_error", "transport_closed", "session_closed", "audio_cleared"}:
            return
        encoded = json.dumps(event, allow_nan=False).encode("utf-8")
        if len(encoded) > 32_768 or len(call.events) >= 128 or sum(len(row[2]) for row in call.events) + len(encoded) > 524_288:
            await self._close(call)
            return
        if kind in {"delegation", "delegation_context_required"}:
            identifier = event.get("id")
            if not isinstance(identifier, str) or not identifier or len(identifier.encode("utf-8")) > 180:
                await self._close(call)
                return
            previous = call.delegations.get(identifier)
            if previous is not None:
                if previous != event:
                    await self._close(call)
                return  # A provider retransmission never submits another turn.
            if len(call.delegations) >= 1024:
                await self._close(call)
                return
            call.delegations[identifier] = dict(event)
            text = event.get("text")
            if call.codex_controls and isinstance(text, str) and text.startswith("VOICE/"):
                # Consume the command before any await, including a lost acknowledgement.
                call.appended.add(identifier)
                reply = self._lookup_control(call, text)
                try:
                    await call.provider.append_result(identifier, reply)
                except LiveProviderError:
                    await self._event(call, {"kind": "provider_error", "fatal": False, "code": "voice_control_unconfirmed"})
                return
            call.admitted_delegations = min(call.admitted_delegations + 1, 2147483647)
        call.sequence += 1
        call.events.append((call.sequence, event, encoded))
        if kind in {"transport_closed", "session_closed"} or (kind == "provider_error" and event.get("fatal") is not False):
            await self._close(call)

    @staticmethod
    def _lookup_control(call: _Call, text: str) -> str:
        action, _, target = text.partition(" ")
        if action not in {"VOICE/CANCEL", "VOICE/DISMISS", "VOICE/STATUS"} or not target:
            return "I didn't change any lookup. Which lookup do you mean?"
        # Include finished requests: a late command must not attach to a later same-worded lookup.
        matches = [key for key, item in call.delegations.items() if item.get("text") == target]
        if len(matches) != 1 or matches[0] in call.appended:
            return "I couldn't identify one pending lookup with that request. Nothing changed."
        key = matches[0]
        if action == "VOICE/STATUS":
            return "I haven't received the answer yet."
        if action == "VOICE/DISMISS":
            call.dismissed.add(key)
            return "I won't read that answer on this call. The work can still finish in the chat."
        for index, (sequence, event, _) in enumerate(call.events):
            if sequence > call.polled_through and event.get("id") == key and event.get("kind") == "delegation":
                # Retain the sequence number across retries. The app never submits this event as work.
                replacement = {"kind": "delegation_cancelled", "id": key}
                call.events[index] = (sequence, replacement, json.dumps(replacement).encode())
                call.appended.add(key)
                return "I cancelled that lookup before it started."
        # Even a lost poll response could have reached the phone. A session interrupt is not scoped to this work.
        call.dismissed.add(key)
        return "I've dismissed that answer from this call. The lookup may still finish in the chat."

    def poll(self, owner, fields, *, after):
        call = self._owned(owner, fields)
        if after > call.sequence or (call.events and after < call.events[0][0] - 1):
            raise _reject("voice_feed_gap")
        call.events = [row for row in call.events if row[0] > after]
        call.lease = time.monotonic()
        self._refresh_diagnostics(call)
        rows = call.events[:4]  # At most 128 KiB plus the envelope.
        next_sequence = rows[-1][0] if rows else after
        call.polled_through = max(call.polled_through, next_sequence)
        return {"voiceId": fields["voiceId"], "closed": call.closed,
                "next": next_sequence,
                "events": [{"sequence": sequence, "event": event} for sequence, event, _ in rows],
                "diagnostics": self._diagnostics(call)}

    async def result(self, owner, fields):
        call = self._owned(owner, fields)
        identifier = fields["delegationId"]
        if call.closed or identifier not in call.delegations or identifier in call.appended:
            raise _reject("voice_result_unavailable")
        call.appended.add(identifier)  # A lost provider receipt never permits replay.
        try:
            dismissed = identifier in call.dismissed
            await call.provider.append_result(identifier, "Spoken answer dismissed." if dismissed else fields["text"],
                                              quiet=dismissed)
        except LiveProviderError as error:
            raise _provider_rejection(error) from None
        call.appended_results = min(call.appended_results + 1, 2147483647)
        self._refresh_diagnostics(call)
        return {"voiceId": fields["voiceId"], "appended": True}

    @staticmethod
    def _copy_event_types(value):
        if not isinstance(value, dict):
            return {}
        result = {}
        for name, count in value.items():
            if len(result) >= MAX_PROVIDER_EVENT_TYPES:
                break
            if not isinstance(name, str) or not name:
                continue
            try:
                name_bytes = len(name.encode("utf-8"))
            except UnicodeEncodeError:
                continue
            if (name_bytes > MAX_PROVIDER_EVENT_NAME_BYTES
                    or any(ord(character) < 32 or ord(character) == 127 for character in name)
                    or type(count) is not int or count < 0):
                continue
            result[name] = min(count, 2147483647)
        return dict(sorted(result.items()))

    def _refresh_diagnostics(self, call):
        provider = call.provider
        if provider is None:
            return
        call.provider_event_types = self._copy_event_types(
            getattr(provider, "provider_event_types", {}))
        mismatches = getattr(provider, "schema_mismatches", 0)
        if type(mismatches) is int and mismatches >= 0:
            call.schema_mismatches = min(mismatches, 2147483647)

    @staticmethod
    def _diagnostics(call):
        return {
            "providerEventTypes": dict(call.provider_event_types),
            "schemaMismatches": call.schema_mismatches,
            "admittedDelegations": call.admitted_delegations,
            "appendedResults": call.appended_results,
        }

    async def close(self, owner, fields):
        call = self._owned(owner, fields) if fields["voiceId"] in self.calls else self._claim(owner, fields)
        await self._close(call)
        return {"voiceId": fields["voiceId"], "closed": True}

    async def _close(self, call):
        if call.closed:
            return
        self._refresh_diagnostics(call)
        call.closed = True
        call.events.clear()
        call.delegations.clear()
        call.appended.clear()
        call.dismissed.clear()
        if call.watch and call.watch is not asyncio.current_task():
            call.watch.cancel()
        provider, call.provider = call.provider, None
        if provider:
            try:
                async with asyncio.timeout(5):
                    await provider.close()
            except Exception:
                pass  # Media is locally retired; never create a replacement.

    async def _watch(self, call):
        while not call.closed:
            await asyncio.sleep(self.lease_seconds)
            if time.monotonic() - call.lease >= self.lease_seconds:
                await self._close(call)

    async def shutdown(self):
        for call in self.calls.values():
            await self._close(call)


_HUB = NativeVoiceHub()


class _Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agentId: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    sessionId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,179}$")


_Provider = Literal["codex_subscription", "api_key", "gemini"]


class _Status(_Scope):
    provider: _Provider


class _Voice(_Scope):
    voiceId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,179}$")


class _Offer(_Voice):
    provider: _Provider
    voice: str = Field(min_length=1, max_length=32)
    # GPT-Live only: Gemini's media never passes through the host.
    sdp: str = Field(default="", max_length=180_000)
    # native-voice-context-v1: who is talking and where (`voice_brief` cleans and bounds each one).
    agentName: str = ""
    personName: str = ""
    place: str = ""
    timeZone: str = ""

    @field_validator("agentName", "personName", "place", "timeZone", mode="before")
    @classmethod
    def _shorten(cls, value: object, info: ValidationInfo) -> object:
        # Untrusted and optional: an over-long value is cut, never a refused call. The app counts
        # characters and Python counts code points, so a name of family emoji was three times too long.
        return value[:_CONTEXT_LIMITS[info.field_name]] if isinstance(value, str) else value


_CONTEXT_LIMITS = {"agentName": 200, "personName": 200, "place": 300, "timeZone": 64}


def _brief_context(fields: dict) -> dict:
    """What the brief takes from the offer besides the agent: the language and the phone's context."""
    return {"language": fields.get("language", "English"), "agent_name": fields.get("agentName", ""),
            "person": fields.get("personName", ""), "place": fields.get("place", ""),
            "time_zone": fields.get("timeZone", "")}


class _SpokenItem(BaseModel):
    """One finished line of the call: what the person said, or what the voice model said back."""
    model_config = ConfigDict(extra="ignore", strict=True)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=voice_history.MAX_ITEM_CHARS)
    # The person cut the reply off: it ends where they did.
    interrupted: bool = False
    # When the line ended, in seconds since 1970.
    at: float | None = None

    @field_validator("at", mode="before")
    @classmethod
    def _seconds(cls, value: object) -> object:
        return float(value) if type(value) is int else value


class _Transcript(_Voice):
    items: list[_SpokenItem] = Field(min_length=1, max_length=voice_history.MAX_ITEMS)


async def _save_transcript(fields: dict) -> dict:
    try:
        saved = await asyncio.to_thread(voice_history.save, fields["agentId"], fields["sessionId"],
                                        fields["voiceId"], fields["items"])
    except voice_history.VoiceHistoryError as error:
        raise NativeAPIError(409, error.code, "The chat can't take the call's words right now.") from None
    return {"voiceId": fields["voiceId"], **saved}


class _Poll(_Voice):
    after: StrictInt = Field(ge=0, le=9_007_199_254_740_991)


class _Result(_Voice):
    delegationId: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=1500)


def _has_gemini_key(agent_id: str) -> bool:
    """The agent's own Gemini key, read in its profile scope like its other credentials."""
    try:
        with _profile_scope(agent_id):
            return bool(_HUB.gemini_key())
    except Exception as error:
        # A host that can't scope this profile's secrets can't start the call either.
        logger.warning("Bighelp native voice could not read a Gemini key: %s", type(error).__name__)
        return False


async def request(operation: str, request: Request):
    from .native_api import _body, _precondition, _response
    models = {"status": _Status, "offer": _Offer, "poll": _Poll, "result": _Result, "close": _Voice,
              "transcript": _Transcript}
    if operation not in models:
        raise _reject("unknown_voice_operation", 404)
    owner = native_context(request)
    request_id = _precondition(request, owner)
    body = await _body(request, models[operation])
    fields = body.model_dump()
    # The phone's own language, so the voice model never guesses one from the audio.
    fields["language"] = voice_brief.language_name(request.headers.get("accept-language"))
    from hermes_cli.profiles import profile_exists
    from hermes_constants import get_process_hermes_home, set_hermes_home_override, reset_hermes_home_override
    token = set_hermes_home_override(get_process_hermes_home())
    try:
        if not profile_exists(body.agentId):
            raise _reject("profile_not_found", 404)
    finally:
        reset_hermes_home_override(token)
    if native_context(request) != owner:
        raise _reject("context_changed", 412)
    if operation == "status":
        if body.provider == "gemini":
            configured = await asyncio.to_thread(_has_gemini_key, body.agentId)
        else:
            configured = body.provider == "codex_subscription" or bool(os.environ.get("OPENAI_API_KEY"))
        value = {"available": configured, "enabled": True, "provider": body.provider, "interruptSupported": False}
    elif operation == "poll":
        value = _HUB.poll(owner, fields, after=body.after)
    elif operation == "transcript":
        if voice_history.CAPABILITY not in owner.features:
            raise _reject("voice_history_unavailable", 503)
        # Not tied to a call this process holds: a Gemini call is the phone's, and the words of a call
        # that ended, or whose connection changed, still belong in its chat.
        value = await _save_transcript(fields)
    else:
        value = await getattr(_HUB, operation)(owner, fields)
    if native_context(request) != owner:
        if operation == "offer":
            await _HUB.close(owner, fields)
        raise _reject("context_changed", 412)
    return _response(value, owner, request_id)
