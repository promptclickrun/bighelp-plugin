"""Notification-only native enrollment and durable, scoped BuzzKit delivery.

This module owns no Hermes runtime internals. Stock registered observers provide
lifecycle facts; a plugin-owned worker drains frozen requests over HTTPS. Chat,
the legacy provider and LOOPDY_HOME_TARGET are not prerequisites.
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Unsupported private-store locking must not break legacy APIs.
    fcntl = None
import hashlib
import base64
import importlib
import json
import logging
import os
import re
import sqlite3
import stat
import sys
import threading
import time
import types
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import card_detail
from . import host_telemetry
from . import live_alerts
from . import notification_channels
from . import quiet_hours
from . import scheduled_links
from .card_previews import reply_preview
from .reactions import REACTION_SCHEMA
from .notification_crypto import b64url_decode, b64url_encode, canonical_json_bytes, key_id, public_key_bytes, public_key_from_x963, sign_p1363
from .sealed_alerts import seal_alert, seal_avatar
from .session_state import open_profile_store
from .workflow_runner import in_workflow_stage

ORIGIN = "https://link.loopdy.app"
ROOT = "/v1/notifications/host-grants"
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
# Hermes names a turn "<session>:<task>:<8 hex>", so a scheduled run's turn
# ("local-<64 hex>:cron:<job>:<run>:<8 hex>") passes the 128 characters the app
# and the notification service accept. Such a turn gets a short, stable alias.
_LONG_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{128,1023}$")
_PROFILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CRON_SESSION = re.compile(r"^cron_.+_\d{8}_\d{6}$")
_EVENT_TYPES = {
    "session.completed", "session.failed", "scheduled.completed", "scheduled.failed",
    "approval.required", "clarification.required", "subagent.completed", "subagent.failed",
}
_APPROVAL_EVENT = "approval.required"
_CLARIFICATION_EVENT = "clarification.required"
# Workflow runs alert with the existing event types (the notification service knows only
# these): a run that needs the person is a question; the rest are completions. Each kind has
# its own switch per device (workflow_alerts), all on until the device turns one off.
WORKFLOW_ALERT_KINDS = ("needsYou", "succeeded", "failed", "cancelled")
_WORKFLOW_RUN_EVENTS = {
    "waiting_for_you": ("needsYou", _CLARIFICATION_EVENT),
    "needs_attention": ("needsYou", _CLARIFICATION_EVENT),
    "succeeded": ("succeeded", "session.completed"),
    "failed": ("failed", "session.failed"),
    "cancelled": ("cancelled", "session.completed"),
}
_WORKFLOW_COLUMNS = {"needsYou": "needs_you", "succeeded": "succeeded", "failed": "failed", "cancelled": "cancelled"}
WORKFLOW_SESSION_PREFIX = "workflow.run."
# The messaging adapter presents a question just after the clarify tool hook saw it.
_ASKED_WINDOW_SECONDS = 600
_MAX_RICH_TEXT = 1_600
_MAX_AVATAR_BYTES = 524_288
# The notification service refuses an alert without a picture, and Hermes has no default one.
# An agent with no picture it can use (the default agent on a new host, one made with the
# Hermes CLI) shows bighelp's own picture instead of sending no alerts at all.
_DEFAULT_AVATAR = Path(__file__).resolve().parent / "assets" / "default-agent-avatar.png"
_APPROVAL_GRACE_SECONDS = 3
_APPROVAL_TTL_SECONDS = 60
_APPROVAL_LIMIT = 4096
_APPROVAL_HOOKS = ("pre_approval_request", "post_approval_response")
_ACTIVITY_REFRESH_SECONDS = 60
# Seconds between a card's updates while it carries sealed detail, and between its high-priority ones.
_DETAIL_SPACING = 8
_LOUD_SPACING = 30
# How often each process looks for running turns to send again, and how long after a turn's last hook it still does.
_CARD_REFRESH_TICK = 15
_REFRESH_WITHOUT_HOOKS = 1800
# The longest the work route holds its answer for a turn that is starting, and how often it looks.
WORK_WAIT_SECONDS = 8.0
_WORK_WAIT_TICK = 0.1
# A rotating sign-in (the Nous Portal's lasts a day) runs out if bighelp stays closed.
# Waking the phone this often gives it more than one chance to renew before then.
_SIGN_IN_WAKE_SECONDS = 8 * 3600
_SIGN_IN_WAKE_PATH = "/wake"
_ACTIONS = {
    "thinking": "Your agent is working", "waiting": "Your agent needs attention",
    "using_tool": "Your agent is working", "delegating": "Agents are working",
    "responding": "Your agent is responding", "completed": "Your agent finished",
    "failed": "Your agent could not finish",
}
logger = logging.getLogger("hermes.plugins.bighelp.notifications")


class ManagedNotificationError(ValueError):
    """`remote` is the notification service's own error code, when it refused a request with one."""
    def __init__(self, code: str, status: int = 409, remote: str | None = None):
        super().__init__(code)
        self.code, self.status, self.remote = code, status, remote


def _short_turn_ids(payload: dict[str, Any]) -> dict[str, Any]:
    """The hook payload with an over-long but well-formed turn ID replaced by "turn." and its SHA-256."""
    for key in ("turn_id", "parent_turn_id"):
        value = payload.get(key)
        if isinstance(value, str) and _LONG_ID.fullmatch(value):
            payload = {**payload, key: "turn." + hashlib.sha256(value.encode()).hexdigest()}
    return payload


def _relay_turn(turn_id: str, session_id: str) -> str:
    """Older Hermes includes the session ID in the turn. Keep it local, as with long IDs."""
    if session_id and session_id in turn_id:
        return "turn." + hashlib.sha256(turn_id.encode()).hexdigest()
    return turn_id


def _identifier(value: Any, pattern: re.Pattern = _ID) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ManagedNotificationError("notification_coordinate_invalid", 400)
    return value


def _default_avatar() -> dict[str, Any]:
    """Bighelp's own picture (the app icon's art: the lifter), shipped in this package."""
    try:
        with _DEFAULT_AVATAR.open("rb") as handle:
            blob = handle.read(_MAX_AVATAR_BYTES + 1)
    except OSError:
        raise ManagedNotificationError("notification_default_avatar_unavailable", 503) from None
    if not 1 <= len(blob) <= _MAX_AVATAR_BYTES or not blob.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ManagedNotificationError("notification_default_avatar_unavailable", 503)
    return {"mimeType": "image/png", "sha256": hashlib.sha256(blob).hexdigest(),
            "data": "data:image/png;base64," + base64.b64encode(blob).decode("ascii")}


# A reply alert carries only what Hermes itself would deliver (gateway/response_filters.py).
# Scheduled and webhook runs use the loose rule the cron scheduler and webhook adapter use. Any
# other turn stays silent only on an exact marker, and only when no person is waiting for the
# answer; a person who got a bare marker sees the notice Hermes' gateway sends instead.
_AUTONOMOUS_PLATFORMS = frozenset({"cron", "webhook"})
# The one kind prompt.submit lets a client author: an off-screen send nobody sees (a widget tap,
# or an older bighelp reaction note). Hermes history drops these rows, so for silence they are
# machinery too.
_OFF_SCREEN_DISPLAY_KIND = "hidden"
# gateway/run_turn.py's _UNEXPECTED_SILENCE_REPLY, word for word.
_UNEXPECTED_SILENCE_REPLY = ("⚠️ The model returned only a silence marker for a message that needed "
                             "a reply. Try again or rephrase.")
_LEGACY_SILENCE_MARKERS = frozenset({"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY"})
# The alert for a turn whose only answer was the agent's reaction to the person's message.
_REACTION_REPLY = "Reacted {emoji} to your message"
# Hermes runs each group chat member's turn in a session of this source, and its rules there tell an
# agent with nothing new to add to reply "(pass)". Hermes publishes no message for a pass, so it
# sends no alert either. The pattern is gateway/hosted_room_discussion.py's is_pass_text.
_GROUP_CHAT_PLATFORM = "bot_room"
# Where `hermes peer dm` and agent-to-agent DMs land: Hermes' canonical "Bot Chat" session.
_PEER_CHAT_TITLE = "Bot Chat"
# Replies and helper results from a peer chat alert only phones that asked for them;
# a question or approval there still needs the person, so it always alerts.
_PEER_QUIET_EVENTS = frozenset({"session.completed", "session.failed", "subagent.completed", "subagent.failed"})
# Hermes' signature on a message one agent here sends another (tools/bot_mode_dm.py). The handle
# is the sender's profile, @hermes for the default one; a relayed `@x@peer` isn't from this computer.
_AGENT_MESSAGE = re.compile(r"^Message from [^\n()]{1,80}\(@([A-Za-z0-9][A-Za-z0-9_-]{0,63})\):")
# What a phone can turn off, by its name in the preferences and its column in `alert_kinds`.
_ALERT_KINDS = {"scheduledTasks": "scheduled_tasks", "deliveries": "deliveries", "groupChats": "group_chats"}
# `bighelp_send_notification`: at most this many a profile sends in an hour.
_DELIVERY_LIMIT, _DELIVERY_WINDOW_SECONDS = 10, 3600
_GROUP_CHAT_PASS = re.compile(r"\(?\s*pass\s*\)?\.?", re.IGNORECASE)
# Hermes' turn-end file-mutation verifier footer (run_agent.py): a "⚠️ File-mutation verifier:"
# line plus indented "•" bullets, appended AFTER the model's final line. It is runtime machinery,
# not the model's answer, so a run that ended on a silence marker must stay silent with it attached.
_VERIFIER_FOOTER = re.compile(r"\n\s*⚠️?\s*File-mutation verifier:.*\Z", re.DOTALL)


def _without_runtime_footer(response: Any) -> Any:
    return _VERIFIER_FOOTER.sub("", response).rstrip() if isinstance(response, str) else response


def _turn_prompt(history: Any) -> tuple[Any, Any]:
    """The current turn's user-row display kind and ``reply_expected`` flag. Hermes appends the
    turn's user row, typed at turn start, before the model runs."""
    for message in reversed(history if isinstance(history, list) else ()):
        if isinstance(message, dict) and message.get("role") == "user":
            metadata = message.get("display_metadata")
            return (message.get("display_kind"),
                    metadata.get("reply_expected") if isinstance(metadata, dict) else None)
    return None, None


def _turn_reaction(history: Any) -> str | None:
    """The emoji this turn's agent reacted to the person's message with (``bighelp_react_to_message``),
    if it did. Hermes retries a reply with no text, so a reaction that says it all ends on a bare marker."""
    for message in reversed(history if isinstance(history, list) else ()):
        if not isinstance(message, dict) or message.get("role") == "user":
            return None
        content = message.get("content")
        if message.get("role") != "tool" or not isinstance(content, str) or len(content) > 65_536:
            continue
        try:
            result = json.loads(content)
        except ValueError:
            continue
        if not isinstance(result, dict) or result.get("schema") != REACTION_SCHEMA or result.get("success") is not True:
            continue
        for item in result.get("reactions") or ():
            emoji = item.get("emoji") if isinstance(item, dict) and item.get("author") == "agent" else None
            if isinstance(emoji, str) and emoji.strip() and len(emoji.encode()) <= 32:
                return emoji.strip()
    return None


def _delivered_reply(response: Any, *, autonomous: bool, history: Any, group_chat: bool = False) -> Any:
    """``response`` as Hermes would deliver it: ``""`` when the turn stays silent, Hermes' notice
    when a person got a bare marker, else unchanged. Never raises; unsure means unchanged."""
    answer = _without_runtime_footer(response)
    if group_chat and isinstance(answer, str) and _GROUP_CHAT_PASS.fullmatch(answer.strip()):
        return ""
    try:
        rules = importlib.import_module("gateway.response_filters")
    except ImportError:  # Every supported Hermes has it; a bare marker still stays quiet.
        text = answer.strip().upper() if isinstance(answer, str) else ""
        return "" if text in _LEGACY_SILENCE_MARKERS or (autonomous and text.startswith("[SILENT]")) else response
    try:
        if autonomous:
            return "" if rules.is_autonomous_silence_response(answer) else response
        if not rules.is_intentional_silence_response(answer):
            return response
        silence_allowed = getattr(rules, "silence_allowed", None)
        if silence_allowed is None:  # Before the human-turn notice, Hermes kept every bare marker quiet.
            return ""
        kind, reply_expected = _turn_prompt(history)
        if kind == _OFF_SCREEN_DISPLAY_KIND or silence_allowed(kind, reply_expected):
            return ""
        # A reaction that was the whole answer alerts like a messaging app's does.
        emoji = _turn_reaction(history)
        return _REACTION_REPLY.format(emoji=emoji) if emoji else _UNEXPECTED_SILENCE_REPLY
    except Exception:
        logger.warning("Notification silence check unavailable; the reply alerts unchanged")
        return response


def session_reference(profile: str, session_id: str) -> str:
    return b64url_encode(hashlib.sha256(f"{profile}\0{session_id}".encode()).digest())


def host_request_transcript(method: str, path: str, grant_id: str, timestamp: int, nonce: str, raw: bytes) -> bytes:
    return "\n".join(("loopdy-notification-host-v1", method, path, grant_id, str(timestamp), nonce, hashlib.sha256(raw).hexdigest())).encode()


def _send_in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="loopdy-managed-notifications-now", daemon=True).start()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ManagedNotificationError("notification_redirect_rejected", 502)


_REMOTE_CODE = re.compile(r"notification_[a-z_]{1,64}")
# Refusals about one card, picture or route, never about the phone's setup. The service ends a
# Live Activity at its terminal update and answers a later one 403 notification_activity_inactive:
# read as "grant gone", one late update turned off every alert for that phone.
_NOT_GRANT_REFUSALS = frozenset({"notification_activity_inactive", "notification_activity_unknown",
                                 "notification_asset_unknown", "notification_route_unknown"})


def _remote_code(error: HTTPError) -> str | None:
    try:
        value = json.loads(error.read(4097)[:4096])
    except (OSError, ValueError):
        return None
    code = value.get("error") if isinstance(value, dict) else None
    if isinstance(code, dict):  # the notification routes answer {"error": {"code": …}}
        code = code.get("code")
    return code if isinstance(code, str) and _REMOTE_CODE.fullmatch(code) else None


def _grant_gone(error: ManagedNotificationError) -> bool:
    """The service no longer holds this phone's grant, so the host stops alerting through it."""
    return error.status in (403, 404) and error.remote not in _NOT_GRANT_REFUSALS


def _https_request(method: str, path: str, raw: bytes, headers: dict[str, str]) -> dict[str, Any]:
    if not path.startswith(ROOT + "/") or "?" in path or "#" in path:
        raise ManagedNotificationError("notification_path_invalid", 400)
    request = Request(ORIGIN + path, data=raw if raw else None, headers=headers, method=method)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=12) as response:
            content = response.read(65537)
            if len(content) > 65536:
                raise ManagedNotificationError("notification_response_too_large", 502)
            value = json.loads(content)
            if not isinstance(value, dict) or value.get("version") != 1:
                raise ManagedNotificationError("notification_response_invalid", 502)
            return value
    except HTTPError as error:
        # Do not copy server bodies, tokens, grant contents or headers into logs. Only the
        # service's fixed error code is kept, so a refusal that ends one card can't end the grant.
        raise ManagedNotificationError("notification_remote_rejected", error.code, _remote_code(error)) from None
    except (OSError, json.JSONDecodeError) as error:
        raise ManagedNotificationError("notification_service_unavailable", 503) from error


def _private_directory(path: Path) -> None:
    """Only this user may open the folder with the host key and journal. One this user owns
    but something else left wider (755 from an install script, a copy or a volume) is made
    private: other users could only list it, as its files are private on their own
    (`_private_file`) and adding or replacing them needs write access it never gave."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ManagedNotificationError("notification_private_storage_required", 503) from None
    try:
        info = os.fstat(descriptor)
        if info.st_uid == os.getuid() and info.st_mode & 0o077:
            os.fchmod(descriptor, 0o700)
            info = os.fstat(descriptor)
    except OSError:
        raise ManagedNotificationError("notification_private_storage_required", 503) from None
    finally:
        os.close(descriptor)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ManagedNotificationError("notification_private_storage_required", 503)


def _private_file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ManagedNotificationError("notification_private_storage_required", 503)


class _AlreadyAlerted(Exception):
    """The turn's reply alert already went out from post_llm_call."""


class ManagedNotifications:
    """One process-owned observer/worker; SQLite serializes other API processes."""
    def __init__(self, directory: Path, *, transport: Callable = _https_request,
                 clock: Callable = time.time, session_opener: Callable = open_profile_store,
                 observations: dict[str, Any] | None = None,
                 send_on_queue: Callable[[Callable[[], None]], None] | None = None):
        if fcntl is None:
            raise ManagedNotificationError("notification_platform_unavailable", 503)
        self._fcntl = fcntl
        _private_directory(directory)
        self.directory, self.transport, self.clock = directory, transport, clock
        # A new alert goes out from the process that queued it, on its own thread,
        # instead of waiting for whichever Hermes process owns the sender to poll.
        # Tests with an injected transport send only when they drain (or opt in).
        self._send_on_queue = send_on_queue if send_on_queue is not None else (
            _send_in_background if transport is _https_request else None)
        self.session_opener = session_opener
        # An agent's scheduled jobs, for where a run delivers (notification_channels.py).
        self.cron_jobs: Callable[[str], list[dict[str, Any]]] = notification_channels.read_cron_jobs
        self.preference_policy: Callable | None = None
        # Live hook state. A fresh process starts empty; get_managed_notifications
        # passes the process-wide store so every import of this module shares it.
        state = observations if observations is not None else _new_observations()
        self._lock = state["lock"]
        self._wake, self._stop = state["wake"], threading.Event()
        self._worker: threading.Thread | None = None
        self._keeper: threading.Thread | None = None
        self._worker_lock = None
        self._loaded_profiles: set[str] = state["loaded_profiles"]
        self._approval_profiles: set[str] = state["approval_profiles"]
        self._clarification_profiles: set[str] = state["clarification_profiles"]
        # An observation belongs to this producer lifetime, never a recovered prompt.
        self._approval_owner = str(uuid.uuid4())
        self._work: OrderedDict[tuple[str, str, str], dict[str, Any]] = state["work"]
        self._responses: OrderedDict[tuple[str, str, str], str] = state["responses"]
        # Turns whose reply alert already went out from post_llm_call (setdefault: a
        # state dict made by an older copy of this module in the same process).
        self._alerted: OrderedDict[tuple[str, str, str], bool] = state.setdefault("alerted", OrderedDict())
        # Turns whose question alert already went out from the clarify tool hook, so the
        # messaging adapter's own presentation of the same question isn't a second alert.
        self._asked: OrderedDict[tuple[str, str, str], float] = state.setdefault("asked", OrderedDict())
        # Whether each recent turn was started by another agent's signed message (see _note_turn_start).
        self._agent_started: OrderedDict[tuple[str, str, str], bool] = state.setdefault("agent_started", OrderedDict())
        # Agents (and why) whose alerts use bighelp's picture, so the log says so once, not per alert.
        self._default_avatar_logged: set[tuple[str, str]] = state.setdefault("default_avatar_logged", set())
        self._child_owners: dict[tuple[str, str, str], str] = state["child_owners"]
        self._child_goals: dict[tuple[str, str, str], str] = state["child_goals"]
        self._key = self._identity()
        self.public_key = b64url_encode(public_key_bytes(self._key.public_key()))
        self.key_id = key_id(public_key_bytes(self._key.public_key()))
        self.db_path = directory / "journal.sqlite3"
        descriptor = os.open(self.db_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        _private_file(self.db_path)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS grants(grant_id TEXT PRIMARY KEY, public_json TEXT NOT NULL, state TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS subscriptions(grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, profile TEXT NOT NULL, session_id TEXT NOT NULL, session_ref TEXT NOT NULL, PRIMARY KEY(grant_id,profile,session_id));
                CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, detail_json TEXT NOT NULL, occurred_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS pending(intent_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, path TEXT NOT NULL, raw BLOB NOT NULL, expires INTEGER NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL, session_ref TEXT NOT NULL, activity_id TEXT);
                CREATE INDEX IF NOT EXISTS pending_due ON pending(state,next_attempt);
                CREATE TABLE IF NOT EXISTS approval_attention(event_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, profile TEXT NOT NULL, session_id TEXT NOT NULL, turn_id TEXT NOT NULL, tool_call_id TEXT NOT NULL, owner TEXT NOT NULL, state TEXT NOT NULL, expires INTEGER NOT NULL, reason TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS approval_scope ON approval_attention(grant_id,profile,session_id,turn_id);
                CREATE TABLE IF NOT EXISTS recipients(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, public_key TEXT NOT NULL, key_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS avatar_keys(grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, sha256 TEXT NOT NULL, key BLOB NOT NULL, nonce BLOB NOT NULL, PRIMARY KEY(grant_id,sha256));
                CREATE TABLE IF NOT EXISTS preferences(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, peer_chats INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS workflow_alerts(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, needs_you INTEGER NOT NULL, succeeded INTEGER NOT NULL, failed INTEGER NOT NULL, cancelled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS workflow_cursor(id INTEGER PRIMARY KEY CHECK(id=1), last_seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS scheduled_links(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS alert_kinds(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, scheduled_tasks INTEGER NOT NULL, deliveries INTEGER NOT NULL, group_chats INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS delivery_log(profile TEXT NOT NULL, sent_at INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS delivery_log_profile ON delivery_log(profile,sent_at);
                CREATE TABLE IF NOT EXISTS channel_rules(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, rules TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS quiet_hours(grant_id TEXT PRIMARY KEY REFERENCES grants(grant_id) ON DELETE CASCADE, enabled INTEGER NOT NULL, start_minute INTEGER NOT NULL, end_minute INTEGER NOT NULL, time_zone TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS activities(activity_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(grant_id) ON DELETE CASCADE, profile TEXT NOT NULL, session_id TEXT NOT NULL, session_ref TEXT NOT NULL, lease_expires INTEGER NOT NULL, work_turn TEXT, state TEXT NOT NULL, last_timestamp INTEGER NOT NULL DEFAULT 0, last_signature TEXT, last_queued_at INTEGER NOT NULL DEFAULT 0);
            """)
            # Added for sealed card detail: the chat row's key from the phone, and when an
            # update last went out at high priority.
            # The dashboard and the gateway can start together: the one that comes second finds the column there.
            for column in ("card_key BLOB", "last_loud_at INTEGER NOT NULL DEFAULT 0"):
                try: db.execute("ALTER TABLE activities ADD COLUMN " + column)
                except sqlite3.OperationalError: pass
            db.executescript(live_alerts.SCHEMA)
            db.executescript(scheduled_links.SCHEMA)

    @contextmanager
    def _db(self):
        connection = sqlite3.connect(self.db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _identity(self):
        # A separate sidecar lock avoids locking SQLite's own inode. Never place
        # private key material inside the replaceable plugin install directory.
        lock_path = self.directory / "identity.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+b") as lock:
            _private_file(lock_path)
            self._fcntl.flock(lock, self._fcntl.LOCK_EX)
            path = self.directory / "host-key.pem"
            if not path.exists():
                key = ec.generate_private_key(ec.SECP256R1())
                encoded = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                temp = self.directory / f".host-key-{uuid.uuid4()}.tmp"
                try:
                    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(fd, "wb") as output:
                        output.write(encoded); output.flush(); os.fsync(output.fileno())
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
            _private_file(path)
            if path.stat().st_size > 4096:
                raise ManagedNotificationError("notification_identity_invalid", 503)
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
                raise ManagedNotificationError("notification_identity_invalid", 503)
            return key

    def capabilities(self) -> dict[str, Any]:
        with self._lock:
            loaded = bool(self._loaded_profiles)
            approval_loaded = bool(self._approval_profiles)
            clarification_loaded = bool(self._clarification_profiles)
        return {"version": 1, "hostKeyId": self.key_id, "hostPublicKey": self.public_key,
                "managedEnrollmentSupported": True, "supportedEventTypes": sorted(_EVENT_TYPES),
                "sealedAlerts": {"version": 2}, "preferences": {"peerChats": True, "workflows": True, "scheduledLinks": True,
                                                                "channels": True, "kinds": True},
                "richLiveActivitySupported": True, "sealedCardDetail": {"version": card_detail.VERSION},
                "producerCapabilities": {
                    "sessionCompletion": loaded, "sessionFailure": loaded, "richLiveActivity": loaded,
                    "nativeApproval": approval_loaded, "nativeClarification": clarification_loaded}}

    def provider_contract(self) -> dict[str, Any]:
        return {"version": 1, "provider": "buzzkit",
                "subscriberScopes": ["notification-instance", "account"],
                "preferences": "buzzkit-topics", "richContentRequired": True,
                "serverSendingAuthorityOnHost": False,
                "eventTypes": sorted(_EVENT_TYPES), "maximumAvatarBytes": _MAX_AVATAR_BYTES,
                "maximumTextCharacters": _MAX_RICH_TEXT,
                "topics": {
                    "chat-replies-completions": ["session.completed", "session.failed"],
                    "scheduled-tasks-deliveries": ["scheduled.completed", "scheduled.failed"],
                    "questions-approvals": ["approval.required", "clarification.required"],
                    "subagent-completions": ["subagent.completed", "subagent.failed"],
                }}

    def _request(self, method: str, grant_id: str, suffix: str = "", raw: bytes = b"",
                 *, before_transport: Callable | None = None):
        _identifier(grant_id, _UUID)
        path = ROOT + "/" + grant_id + suffix
        timestamp, nonce = int(self.clock()), b64url_encode(os.urandom(32))
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "Loopdy-Managed-Notifications/1", "x-loopdy-host-key-id": self.key_id,
                   "x-loopdy-timestamp": str(timestamp), "x-loopdy-nonce": nonce,
                   "x-loopdy-signature": b64url_encode(sign_p1363(self._key, host_request_transcript(method, path, grant_id, timestamp, nonce, raw)))}
        if before_transport is not None and not before_transport():
            raise ManagedNotificationError("notification_attention_retired", 410)
        return self.transport(method, path, raw, headers)

    def _validate_grant(self, value: Any, grant_id: str) -> dict[str, Any]:
        if (not isinstance(value, dict) or value.get("grantId") != grant_id
                or value.get("hostKeyId") != self.key_id
                or value.get("hostPublicKey") != self.public_key
                or value.get("provider") != "buzzkit"
                or value.get("subscriberScope") not in {"notification-instance", "account"}
                or value.get("state") != "active"):
            raise ManagedNotificationError("notification_grant_identity_mismatch", 403)
        for field in ("revision", "authorizationEpoch", "createdAt", "expiresAt"):
            if type(value.get(field)) is not int or value[field] < 1:
                raise ManagedNotificationError("notification_grant_invalid", 502)
        if (not value["createdAt"] < value["expiresAt"] <= value["createdAt"] + 2592000
                or value["expiresAt"] <= int(self.clock())):
            raise ManagedNotificationError("notification_grant_expired", 403)
        _identifier(value.get("profile"), _PROFILE)
        event_types = value.get("eventTypes")
        if (not isinstance(event_types, list) or not event_types
                or any(not isinstance(event_type, str) for event_type in event_types)
                or len(set(event_types)) != len(event_types) or not set(event_types) <= _EVENT_TYPES):
            raise ManagedNotificationError("notification_grant_invalid", 502)
        if value["subscriberScope"] == "notification-instance":
            _identifier(value.get("instanceId"), _UUID)
        elif "instanceId" in value:
            _identifier(value.get("instanceId"), _UUID)
        fields = ("grantId", "hostKeyId", "hostPublicKey", "authorizationEpoch", "profile",
                  "eventTypes", "createdAt", "expiresAt", "revision", "provider",
                  "subscriberScope", "state")
        expected = set(fields) | ({"instanceId"} if "instanceId" in value else set())
        if set(value) != expected:
            raise ManagedNotificationError("notification_grant_invalid", 502)
        result = {field: value[field] for field in fields}
        if "instanceId" in value:
            result["instanceId"] = value["instanceId"]
        return result

    def enroll(self, grant_id: str, idempotency_key: str):
        _identifier(grant_id, _UUID); _identifier(idempotency_key, _UUID)
        value = self._request("POST", grant_id, "/claim", canonical_json_bytes({"version": 2, "idempotencyKey": idempotency_key}))
        grant = self._validate_grant(value.get("grant"), grant_id)
        with self._db() as db:
            if db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] >= 256 and not db.execute("SELECT 1 FROM grants WHERE grant_id=?", (grant_id,)).fetchone():
                raise ManagedNotificationError("notification_enrollment_limit")
            previous = db.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
            encoded = canonical_json_bytes(grant).decode()
            if previous and (previous["public_json"] != encoded or previous["state"] != "active"):
                raise ManagedNotificationError("notification_enrollment_conflict")
            db.execute("INSERT OR IGNORE INTO grants VALUES(?,?,'active',?)", (grant_id, encoded, grant["expiresAt"]))
        return {"version": 1, "grant": grant}

    def register_recipient(self, grant_id: str, public_key: str):
        """The phone's content key for this enrollment, sent directly by the phone.
        Later alerts for the grant are sealed so only that phone can read them."""
        self._grant(grant_id)
        try:
            raw = b64url_decode(public_key, expected_length=65)
            public_key_from_x963(raw)
        except ValueError as error:
            raise ManagedNotificationError("notification_recipient_key_invalid", 422) from error
        recipient_id = key_id(raw)
        with self._db() as db:
            db.execute("INSERT INTO recipients VALUES(?,?,?) ON CONFLICT(grant_id) DO UPDATE SET public_key=excluded.public_key, key_id=excluded.key_id",
                       (grant_id, public_key, recipient_id))
        return {"version": 1, "recipientKeyId": recipient_id}

    def _sealed_event(self, db, grant_id: str, recipient_public_key: str, *, event_id: str, event_type: str,
                      session_reference: str, turn_id: str, occurred_at: int, title: str, text: str,
                      avatar: dict[str, Any]) -> bytes:
        image = base64.b64decode(avatar["data"].split(",", 1)[1], validate=True)
        row = db.execute("SELECT key,nonce FROM avatar_keys WHERE grant_id=? AND sha256=?", (grant_id, avatar["sha256"])).fetchone()
        if row:
            avatar_key, avatar_nonce = bytes(row["key"]), bytes(row["nonce"])
        else:
            # One key per image keeps the encrypted avatar identical, so the service stores it once.
            avatar_key, avatar_nonce = os.urandom(32), os.urandom(12)
            db.execute("INSERT INTO avatar_keys VALUES(?,?,?,?)", (grant_id, avatar["sha256"], avatar_key, avatar_nonce))
        sealed_avatar = seal_avatar(grant_id=grant_id, image=image, key=avatar_key, nonce=avatar_nonce)
        cipher_sha256 = hashlib.sha256(sealed_avatar).hexdigest()
        envelope = seal_alert(
            grant_id=grant_id, event_id=event_id, event_type=event_type, title=title, body=text,
            avatar={"mimeType": avatar["mimeType"], "sha256": avatar["sha256"], "cipherSha256": cipher_sha256,
                    "key": b64url_encode(avatar_key), "nonce": b64url_encode(avatar_nonce)},
            recipient_public_key=b64url_decode(recipient_public_key, expected_length=65),
            sender_private_key=self._key, issued=occurred_at)
        return canonical_json_bytes({
            "version": 3, "eventId": event_id, "eventType": event_type, "sessionReference": session_reference,
            "turnId": turn_id, "occurredAt": occurred_at, "sealed": envelope,
            "avatar": {"sha256": cipher_sha256,
                       "data": "data:application/octet-stream;base64," + base64.b64encode(sealed_avatar).decode("ascii")},
            "sound": True})

    def _grant(self, grant_id: str) -> dict[str, Any]:
        _identifier(grant_id, _UUID)
        with self._db() as db:
            row = db.execute("SELECT * FROM grants WHERE grant_id=? AND state='active' AND expires>?", (grant_id, int(self.clock()))).fetchone()
        if not row:
            raise ManagedNotificationError("notification_enrollment_inactive", 404)
        return json.loads(row["public_json"])

    def active_grant_count(self) -> int:
        """How many phones or accounts get this host's alerts now, for `hermes bighelp status`."""
        with self._db() as db:
            return int(db.execute("SELECT COUNT(*) FROM grants WHERE state='active' AND expires>?",
                                  (int(self.clock()),)).fetchone()[0])

    def enrollment(self, grant_id: str):
        local = self._grant(grant_id)
        try:
            remote = self._validate_grant(self._request("GET", grant_id).get("grant"), grant_id)
        except ManagedNotificationError as error:
            if _grant_gone(error): self.remove(grant_id)
            raise
        if remote != local:
            self.remove(grant_id)
            raise ManagedNotificationError("notification_enrollment_changed", 403)
        return {"version": 1, "grant": remote}

    def remove(self, grant_id: str):
        _identifier(grant_id, _UUID)
        with self._db() as db:
            db.execute("UPDATE grants SET state='removed' WHERE grant_id=?", (grant_id,))
            db.execute("UPDATE approval_attention SET state='retired',reason='removed' WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM subscriptions WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM pending WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM activities WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM recipients WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM avatar_keys WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM quiet_hours WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM scheduled_links WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM channel_rules WHERE grant_id=?", (grant_id,))
            db.execute("DELETE FROM alert_kinds WHERE grant_id=?", (grant_id,))
        return {"version": 1, "state": "removed", "grantId": grant_id}

    def preferences(self, grant_id: str):
        """This phone's alert preferences for the host. Peer chats start off; workflow alerts start on.
        Scheduled links start off: a phone turns them on when it can open them (scheduled_links.py).
        Every channel starts on (notification_channels.py), and so does every alert kind."""
        self._grant(grant_id)
        with self._db() as db:
            row = db.execute("SELECT peer_chats FROM preferences WHERE grant_id=?", (grant_id,)).fetchone()
            workflows = self._workflow_alerts(db, grant_id)
            kinds = self._alert_kinds(db, grant_id)
            links = db.execute("SELECT enabled FROM scheduled_links WHERE grant_id=?", (grant_id,)).fetchone()
            rules = self._channel_rules(db, grant_id)
        return {"version": 1, "peerChats": bool(row and row["peer_chats"]), "workflows": workflows,
                "scheduledLinks": bool(links and links["enabled"]), "channels": rules.public(), "kinds": kinds}

    @staticmethod
    def _alert_kinds(db, grant_id: str) -> dict[str, bool]:
        """The kinds of alert this phone gets: scheduled tasks, deliveries (bighelp_send_notification)
        and group chats. All start on."""
        row = db.execute("SELECT * FROM alert_kinds WHERE grant_id=?", (grant_id,)).fetchone()
        return {kind: bool(row[column]) if row else True for kind, column in _ALERT_KINDS.items()}

    @staticmethod
    def _channel_rules(db, grant_id: str) -> notification_channels.ChannelRules:
        row = db.execute("SELECT rules FROM channel_rules WHERE grant_id=?", (grant_id,)).fetchone()
        return notification_channels.ChannelRules.stored(row["rules"] if row else None)

    def channels(self, grant_id: str):
        """Channels this phone's agent has talked on or delivers to, for its Channels list."""
        grant = self._grant(grant_id)
        profile = _identifier(grant.get("profile"), _PROFILE)
        found = notification_channels.profile_channels(profile, opener=self.session_opener, jobs=self.cron_jobs)
        return {"version": 1, "profile": profile, "channels": found}

    @staticmethod
    def _workflow_alerts(db, grant_id: str) -> dict[str, bool]:
        row = db.execute("SELECT * FROM workflow_alerts WHERE grant_id=?", (grant_id,)).fetchone()
        return {kind: bool(row[column]) if row else True for kind, column in _WORKFLOW_COLUMNS.items()}

    def set_preferences(self, grant_id: str, *, peer_chats: Any, workflows: Any = None, scheduled_links: Any = None,
                        channels: Any = None, kinds: Any = None):
        self._grant(grant_id)
        if type(peer_chats) is not bool or (scheduled_links is not None and type(scheduled_links) is not bool):
            raise ManagedNotificationError("notification_preferences_invalid", 422)
        if workflows is not None and (not isinstance(workflows, dict) or set(workflows) != set(WORKFLOW_ALERT_KINDS)
                                      or any(type(value) is not bool for value in workflows.values())):
            raise ManagedNotificationError("notification_preferences_invalid", 422)
        if kinds is not None and (not isinstance(kinds, dict) or set(kinds) != set(_ALERT_KINDS)
                                  or any(type(value) is not bool for value in kinds.values())):
            raise ManagedNotificationError("notification_preferences_invalid", 422)
        rules = None
        if channels is not None:
            try:
                rules = notification_channels.ChannelRules.validated(channels)
            except ValueError:
                raise ManagedNotificationError("notification_preferences_invalid", 422) from None
        with self._db() as db:
            if rules is not None:
                db.execute("INSERT INTO channel_rules VALUES(?,?) ON CONFLICT(grant_id) DO UPDATE SET rules=excluded.rules",
                           (grant_id, rules.stored_json()))
            db.execute("INSERT INTO preferences VALUES(?,?) ON CONFLICT(grant_id) DO UPDATE SET peer_chats=excluded.peer_chats",
                       (grant_id, int(peer_chats)))
            if workflows is not None:
                db.execute("INSERT OR REPLACE INTO workflow_alerts VALUES(?,?,?,?,?)",
                           (grant_id, *(int(workflows[kind]) for kind in WORKFLOW_ALERT_KINDS)))
            if scheduled_links is not None:
                db.execute("INSERT INTO scheduled_links VALUES(?,?) ON CONFLICT(grant_id) DO UPDATE SET enabled=excluded.enabled",
                           (grant_id, int(scheduled_links)))
            if kinds is not None:
                db.execute("INSERT OR REPLACE INTO alert_kinds VALUES(?,?,?,?)",
                           (grant_id, *(int(kinds[kind]) for kind in _ALERT_KINDS)))
        return self.preferences(grant_id)

    def _quiet_window(self, grant_id: str, db=None) -> dict[str, Any] | None:
        if db is None:
            with self._db() as db:
                return self._quiet_window(grant_id, db)
        row = db.execute("SELECT * FROM quiet_hours WHERE grant_id=?", (grant_id,)).fetchone()
        if not row:
            return None
        return {"enabled": bool(row["enabled"]), "startMinute": row["start_minute"],
                "endMinute": row["end_minute"], "timeZone": row["time_zone"]}

    def quiet_hours(self, grant_id: str):
        """This device's Quiet Hours on this host, and whether they hold right now."""
        self._grant(grant_id)
        value = self._quiet_window(grant_id)
        return {"version": 1, "grantId": grant_id, "quietHours": value,
                "quietNow": quiet_hours.is_quiet(value, self.clock())}

    def set_quiet_hours(self, grant_id: str, *, enabled: Any, start_minute: Any, end_minute: Any, time_zone: Any):
        """The device sends its window with its own time zone, so "now" follows its clock."""
        self._grant(grant_id)
        try:
            value = quiet_hours.window(enabled=enabled, start_minute=start_minute,
                                       end_minute=end_minute, time_zone=time_zone)
        except quiet_hours.QuietHoursError as error:
            raise ManagedNotificationError(error.code, 422) from None
        with self._db() as db:
            db.execute("INSERT INTO quiet_hours VALUES(?,?,?,?,?) ON CONFLICT(grant_id) DO UPDATE SET "
                       "enabled=excluded.enabled, start_minute=excluded.start_minute, "
                       "end_minute=excluded.end_minute, time_zone=excluded.time_zone",
                       (grant_id, int(value["enabled"]), value["startMinute"], value["endMinute"], value["timeZone"]))
        return self.quiet_hours(grant_id)

    def _note_turn_start(self, profile: str, session_id: str, turn_id: Any, message: Any):
        """Remember whether another agent's signed message started this turn. Hermes hands the turn's
        own message to pre_llm_call and post_llm_call, so no history row needs reading."""
        if not isinstance(message, str) or not isinstance(turn_id, str) or not _ID.fullmatch(turn_id):
            return
        key = (profile, session_id, turn_id)
        with self._lock:
            self._agent_started[key] = _AGENT_MESSAGE.match(message.strip()) is not None
            self._agent_started.move_to_end(key)
            while len(self._agent_started) > 256:
                self._agent_started.popitem(last=False)

    def _is_peer_chat(self, profile: str, session_id: str, turn_id: str | None = None) -> bool:
        """Agents talking to each other: a turn that another agent's message started. The Bot Chat is
        also where a person talks to the agent, so a turn they started is an ordinary chat. When the
        turn's message wasn't seen, Hermes' canonical Bot Chat session counts, as before."""
        with self._lock:
            started = self._agent_started.get((profile, session_id, turn_id))
        if started is not None:
            return started
        try:
            row = self._session(profile, session_id)
        except ManagedNotificationError:
            return False
        title = row.get("title")
        return isinstance(title, str) and title.strip() == _PEER_CHAT_TITLE

    def _session(self, profile: str, session_id: str):
        _identifier(profile, _PROFILE); _identifier(session_id)
        def read(db):
            row = db.get_session(session_id)
            if not isinstance(row, dict) or row.get("id") != session_id:
                raise ManagedNotificationError("notification_session_unknown", 404)
            # Public store profile metadata, never current selected UI state.
            owner = row.get("profile_name")
            if owner != profile or row.get("deleted_at") or row.get("archived_at"):
                raise ManagedNotificationError("notification_session_forbidden", 403)
            return row
        try:
            return self.session_opener(profile, read, read_only=True)
        except (LookupError, OSError, sqlite3.Error) as error:
            raise ManagedNotificationError("notification_session_unavailable", 503) from error

    def subscribe(self, grant_id: str, profile: str, session_id: str, enabled: bool):
        grant = self.enrollment(grant_id)["grant"]
        if profile != grant["profile"] or type(enabled) is not bool:
            raise ManagedNotificationError("notification_scope_forbidden", 403)
        self._session(profile, session_id)
        reference = session_reference(profile, session_id)
        with self._db() as db:
            if enabled:
                count = db.execute("SELECT COUNT(*) FROM subscriptions WHERE grant_id=?", (grant_id,)).fetchone()[0]
                if count >= 128 and not db.execute("SELECT 1 FROM subscriptions WHERE grant_id=? AND profile=? AND session_id=?", (grant_id, profile, session_id)).fetchone():
                    raise ManagedNotificationError("notification_session_limit")
                db.execute("INSERT OR IGNORE INTO subscriptions VALUES(?,?,?,?)", (grant_id, profile, session_id, reference))
            else:
                db.execute("UPDATE approval_attention SET state='retired',reason='unsubscribed' WHERE grant_id=? AND profile=? AND session_id=?", (grant_id, profile, session_id))
                db.execute("DELETE FROM subscriptions WHERE grant_id=? AND profile=? AND session_id=?", (grant_id, profile, session_id))
                db.execute("DELETE FROM pending WHERE grant_id=? AND session_ref=?", (grant_id, reference))
                db.execute("DELETE FROM activities WHERE grant_id=? AND session_ref=?", (grant_id, reference))
        return {"version": 1, "grantId": grant_id, "profile": profile, "sessionId": session_id, "sessionReference": reference, "enabled": enabled}

    def work_snapshot(self, grant_id: str, profile: str, session_id: str, *, wait: float = 0.0):
        """Read only this process's public-hook observations, never DB starts.

        A current session observation is not correlation with a mobile frame.
        Retained older turns remain addressable by explicit activity registration.

        The app asks the moment a turn starts. Hermes fires the turn's first hook a little later,
        once the turn's memory and context are ready, so until then this chat has no work or only
        its last, finished turn. `wait` holds the answer up to that many seconds for running work
        to show. An app told "no work" kept the card to itself for the whole turn: it then got no
        update with the app away, and no sealed detail.
        """
        grant = self.enrollment(grant_id)["grant"]
        if profile != grant["profile"]:
            raise ManagedNotificationError("notification_scope_forbidden", 403)
        self._session(profile, session_id)
        deadline = time.monotonic() + max(0.0, min(float(wait), WORK_WAIT_SECONDS))
        while True:
            with self._lock, self._db() as db:
                self._require_subscription(db, grant_id, profile, session_id)
                work = next((value for key, value in reversed(self._work.items())
                             if key[:2] == (profile, session_id)), None)
                snapshot = None
                if work is not None:
                    phase, count, terminal = self._work_projection(work)
                    snapshot = {"profile": profile, "sessionId": session_id,
                                "turnId": work["turn"], "phase": phase,
                                "activeSubagentCount": count, "terminal": terminal,
                                "outcome": work["outcome"], "observedAt": work["observed_at"]}
                if (snapshot is not None and not snapshot["terminal"]) or time.monotonic() >= deadline:
                    return {"version": 1, "grantId": grant_id, "work": snapshot}
            # Outside the lock, so the turn's hooks run. This copy's close ends the wait.
            if self._stop.wait(_WORK_WAIT_TICK): deadline = 0.0

    def _require_subscription(self, db, grant_id: str, profile: str, session_id: str):
        # Recheck local authority after cloud/SessionDB awaits, in the transaction
        # used by the read/write. A concurrent removal cannot resurrect authority.
        # An active grant covers every session in its profile; per-session
        # rows remain as explicit opt-ins but are no longer required.
        if not db.execute("SELECT 1 FROM grants g WHERE g.grant_id=? AND g.state='active' "
                          "AND g.expires>? AND json_extract(g.public_json,'$.profile')=?",
                          (grant_id, int(self.clock()), profile)).fetchone():
            raise ManagedNotificationError("notification_session_not_subscribed")

    @staticmethod
    def _work_projection(work):
        count = sum(state == "active" for state in work["children"].values())
        outcome = work["outcome"]
        phase = "delegating" if count else ("completed" if outcome == "cancelled" else (outcome if outcome in ("completed", "failed") else work["phase"]))
        return phase, min(count, 99), outcome is not None and count == 0

    def event(self, grant_id: str, event_id: str):
        self.enrollment(grant_id)
        if not re.fullmatch(re.escape(grant_id) + r":[0-9a-f]{64}", event_id):
            raise ManagedNotificationError("notification_event_unknown", 404)
        with self._db() as db:
            row = db.execute("SELECT detail_json FROM events WHERE event_id=? AND grant_id=?", (event_id, grant_id)).fetchone()
        if not row:
            raise ManagedNotificationError("notification_event_unknown", 404)
        event = json.loads(row["detail_json"])
        self._session(event["profile"], event["sessionId"])
        return {"version": 1, "event": event}

    def subscribe_activity(self, grant_id: str, activity_id: str, profile: str, session_id: str, reference: str, lease_expires: int, turn_id: str | None = None):
        _identifier(activity_id)
        if turn_id is not None: _identifier(turn_id)
        grant = self.enrollment(grant_id)["grant"]
        self._session(profile, session_id)
        if profile != grant["profile"] or reference != session_reference(profile, session_id):
            raise ManagedNotificationError("notification_scope_forbidden", 403)
        receipt = self._request("GET", grant_id, "/live-activities/" + activity_id).get("activity")
        if not isinstance(receipt, dict) or receipt.get("grantId") != grant_id or receipt.get("activityId") != activity_id or receipt.get("sessionReference") != reference or receipt.get("status") != "active" or receipt.get("leaseExpires") != lease_expires or type(lease_expires) is not int or lease_expires <= int(self.clock()):
            raise ManagedNotificationError("notification_activity_unconfirmed")
        with self._lock:
            with self._db() as db:
                self._require_subscription(db, grant_id, profile, session_id)
                prior = db.execute("SELECT * FROM activities WHERE activity_id=?", (activity_id,)).fetchone()
                if prior and (prior["grant_id"] != grant_id or prior["session_ref"] != reference
                              or prior["profile"] != profile or prior["session_id"] != session_id
                              or prior["state"] not in ("active", "terminal_pending", "terminal_accepted")
                              or (turn_id is not None and prior["work_turn"] not in (None, turn_id))):
                    raise ManagedNotificationError("notification_activity_conflict")
                if not prior and db.execute("SELECT COUNT(*) FROM activities WHERE lease_expires>?", (int(self.clock()),)).fetchone()[0] >= 128:
                    raise ManagedNotificationError("notification_activity_limit")
                # Explicit delayed registration must select that retained observed
                # turn, never today's current turn. A retry preserves its owner.
                turn = prior["work_turn"] if prior and prior["work_turn"] is not None else turn_id
                if turn is not None:
                    work = self._work.get((profile, session_id, turn))
                    if work is None:
                        raise ManagedNotificationError("notification_work_unobserved")
                else:
                    work = next((value for key, value in reversed(self._work.items())
                                 if key[:2] == (profile, session_id) and not value["terminal"]
                                 and value["outcome"] is None), None)
                    turn = work["turn"] if work else None
                db.execute("INSERT INTO activities(activity_id,grant_id,profile,session_id,session_ref,lease_expires,work_turn,state) VALUES(?,?,?,?,?,?,?,'active') ON CONFLICT(activity_id) DO UPDATE SET lease_expires=excluded.lease_expires,work_turn=COALESCE(activities.work_turn,excluded.work_turn)", (activity_id, grant_id, profile, session_id, reference, lease_expires, turn))
            # Commit the owner first, then enqueue under the same observation lock.
            # No later hook is needed (including a turn ending before token arrival).
            # Terminal pending/accepted retries keep their original frozen request.
            if work is not None:
                phase, count, terminal = self._work_projection(work)
                self._queue_activity(profile, session_id, work["turn"], phase, count, terminal, stopped=work["outcome"] == "cancelled" and terminal, detail=work.get("detail"))
        return {"version": 1, "activityId": activity_id, "grantId": grant_id, "sessionReference": reference, "state": "subscribed"}

    def set_card_key(self, grant_id: str, activity_id: str, key: Any):
        """The phone's key for this chat row's sealed detail (card_detail.py).

        It comes over the phone's own connection to this host. The next update for
        the card carries the detail, so the card fills in at once.
        """
        self._grant(grant_id); _identifier(activity_id)
        secret = card_detail.key_from(key)
        if secret is None: raise ManagedNotificationError("notification_card_key_invalid", 400)
        with self._lock:
            with self._db() as db:
                row = db.execute("SELECT profile,session_id,work_turn,card_key FROM activities WHERE activity_id=? AND grant_id=?", (activity_id, grant_id)).fetchone()
                if not row: raise ManagedNotificationError("notification_activity_unknown", 404)
                if row["card_key"] is not None and bytes(row["card_key"]) == secret:
                    # The app sends the key again with each registration it repeats. Nothing changed.
                    return {"version": 1, "activityId": activity_id, "grantId": grant_id, "state": "sealed"}
                db.execute("UPDATE activities SET card_key=?,last_signature=NULL WHERE activity_id=?", (secret, activity_id))
            work = self._work.get((row["profile"], row["session_id"], row["work_turn"])) if row["work_turn"] else None
            if work is not None and not work["terminal"]:
                phase, count, terminal = self._work_projection(work)
                self._queue_activity(row["profile"], row["session_id"], work["turn"], phase, count, terminal,
                                     detail=work.get("detail"), at_once=True)
        return {"version": 1, "activityId": activity_id, "grantId": grant_id, "state": "sealed"}

    def remove_activity(self, grant_id: str, activity_id: str):
        self._grant(grant_id); _identifier(activity_id)
        with self._db() as db:
            db.execute("DELETE FROM activities WHERE activity_id=? AND grant_id=?", (activity_id, grant_id))
            db.execute("DELETE FROM pending WHERE activity_id=? AND grant_id=?", (activity_id, grant_id))
        return {"version": 1, "activityId": activity_id, "grantId": grant_id, "state": "removed"}

    def owns_alert(self, event: Any, device_id: str) -> bool:
        # Native observer attention never steals the legacy approval transport.
        if getattr(event, "type", None) not in {"session.completed", "session.failed"}: return False
        with self._db() as db:
            rows = db.execute("SELECT g.public_json FROM grants g WHERE g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?", (int(self.clock()), event.profile)).fetchall()
        return any(event.type in json.loads(row["public_json"])["eventTypes"] for row in rows)

    @staticmethod
    def _approval_event_id(grant_id: str, profile: str, session_id: str, turn_id: str, tool_call_id: str):
        # Tool-scoped attention, NOT the identity of a native approval request.
        digest = hashlib.sha256(canonical_json_bytes(
            [profile, session_id, turn_id, tool_call_id, _APPROVAL_EVENT])).hexdigest()
        return grant_id + ":" + digest

    def _retire_approval_scope(self, profile: str, session_id: str, turn_id: str,
                               tool_call_id: str, reason: str):
        """Empty tool is an exact turn-end tombstone; never an invented turn."""
        now = int(self.clock())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT g.* FROM grants g WHERE g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?", (now, profile)).fetchall()
            for row in rows:
                grant = json.loads(row["public_json"])
                if _APPROVAL_EVENT not in grant["eventTypes"]: continue
                scope = (grant["grantId"], profile, session_id, turn_id)
                where = "grant_id=? AND profile=? AND session_id=? AND turn_id=?"
                if tool_call_id:
                    where += " AND tool_call_id=?"
                    scope += (tool_call_id,)
                db.execute(f"UPDATE approval_attention SET state='retired',reason=? WHERE {where}", (reason, *scope))
                db.execute(f"UPDATE pending SET state='retired' WHERE state IN ('pending','sending') AND intent_id IN (SELECT event_id FROM approval_attention WHERE {where})", scope)
                # Also fence response-before-pre and delayed pre after turn end.
                event_id = self._approval_event_id(grant["grantId"], profile, session_id, turn_id, tool_call_id)
                db.execute("INSERT OR IGNORE INTO approval_attention SELECT ?,?,?,?,?,?,?,'retired',?,? WHERE (SELECT COUNT(*) FROM approval_attention WHERE grant_id=?)<?",
                           (event_id, grant["grantId"], profile, session_id, turn_id, tool_call_id,
                            self._approval_owner, now, reason, grant["grantId"], _APPROVAL_LIMIT))
        self._wake.set()

    def _observe_approval(self, hook: str, *, profile: str, **payload: Any):
        # The native gateway observer's session_id is the stored observability
        # identity. session_key is routing identity and must NEVER substitute.
        if payload.get("surface") != "gateway" or payload.get("coalesced", False) is not False:
            return
        if payload.get("parent_session_id") or payload.get("platform") == "subagent": return
        profile = _identifier(profile, _PROFILE)
        if "profile_name" in payload and payload["profile_name"] != profile: return
        session_id = _identifier(payload.get("session_id"))
        turn_id = _identifier(payload.get("turn_id"))
        tool_call_id = _identifier(payload.get("tool_call_id"))
        if hook == "post_approval_response":
            # Every gateway disposition retires; never persist command/choice text.
            self._retire_approval_scope(profile, session_id, turn_id, tool_call_id, "response")
            self._observe_card_approval(hook, profile, payload)
            return
        self._session(profile, session_id)
        self._observe_card_approval(hook, profile, payload)
        content = self._rich_text(payload.get("description") or payload.get("command"))
        self._queue_event(profile, session_id, turn_id, _APPROVAL_EVENT,
                          tool_call_id=tool_call_id, content_text=content)

    def _observe_question(self, profile: str, session_id: str, payload: dict[str, Any]):
        """The agent asked a question with the clarify tool.

        Chats in the bighelp app run on the dashboard, where no adapter presents
        the question, so this is the only place that sees it. Each question alerts
        once, as it is asked; it is shown in the chat, not in the alert's actions.
        """
        turn, call = payload.get("turn_id"), payload.get("tool_call_id")
        if not isinstance(turn, str) or not _ID.fullmatch(turn): return
        if not isinstance(call, str) or not _ID.fullmatch(call): return
        question = _clarify_question(payload.get("args"))
        if not question: return
        try:
            self._queue_event(profile, session_id, turn, _CLARIFICATION_EVENT,
                              event_key="tool:" + call, content_text=question)
        except ManagedNotificationError:
            # No text (or not even bighelp's picture): the question still waits in the chat.
            logger.warning("Question notification unavailable")
            return
        with self._lock:
            self._asked[(profile, session_id, turn)] = self.clock()
            self._asked.move_to_end((profile, session_id, turn))
            while len(self._asked) > 256:
                self._asked.popitem(last=False)

    @staticmethod
    def _rich_text(value: Any) -> str:
        if isinstance(value, str):
            text = " ".join(value.split())
        elif isinstance(value, dict):
            text = " ".join(" ".join(str(value.get(key) or "").split())
                            for key in ("text", "content", "message", "error"))
            text = " ".join(text.split())
        else:
            text = ""
        if not text:
            raise ManagedNotificationError("notification_rich_content_required", 422)
        return text if len(text) <= _MAX_RICH_TEXT else text[:_MAX_RICH_TEXT - 1].rstrip() + "…"

    def _agent_presentation(self, profile: str) -> tuple[str, dict[str, Any]]:
        """The agent's name and picture for an alert: its own picture, or bighelp's."""
        from .adapter import profile_display_name

        name = profile_display_name(profile)
        try:
            return name, self._agent_avatar(profile)
        except ManagedNotificationError as error:
            reason = error.code
        avatar = _default_avatar()
        key = (profile, reason)
        with self._lock:
            first = key not in self._default_avatar_logged
            if first:
                if len(self._default_avatar_logged) >= 256:
                    self._default_avatar_logged.clear()
                self._default_avatar_logged.add(key)
        if first:
            logger.warning("Notification uses the default agent picture (%s)", reason)
        return name, avatar

    @staticmethod
    def _agent_avatar(profile: str) -> dict[str, Any]:
        """The agent's own picture from Hermes, when the notification service can take it."""
        try:
            from tui_gateway.server import handle_request

            response = handle_request({"jsonrpc": "2.0", "id": "loopdy-notification-avatar",
                                       "method": "profiles.get_asset",
                                       "params": {"name": profile, "asset": "avatar"}})
        except Exception:
            # Only the picture is missing; never log the exception text (it can carry paths).
            raise ManagedNotificationError("notification_agent_avatar_unavailable", 503) from None
        if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
            raise ManagedNotificationError("notification_agent_avatar_unavailable", 503)
        result = response["result"]
        if result.get("found") is not True:
            raise ManagedNotificationError("notification_agent_avatar_required", 422)
        mime = result.get("mime")
        size = result.get("size")
        data_url = result.get("data")
        if (mime not in {"image/png", "image/jpeg", "image/webp"}
                or type(size) is not int or not 1 <= size <= _MAX_AVATAR_BYTES
                or not isinstance(data_url, str) or not data_url.startswith(f"data:{mime};base64,")):
            raise ManagedNotificationError("notification_agent_avatar_too_large", 422)
        try:
            blob = base64.b64decode(data_url.split(",", 1)[1], validate=True)
        except (ValueError, TypeError) as error:
            raise ManagedNotificationError("notification_agent_avatar_invalid", 422) from error
        if len(blob) != size:
            raise ManagedNotificationError("notification_agent_avatar_invalid", 422)
        return {"mimeType": mime, "sha256": hashlib.sha256(blob).hexdigest(), "data": data_url}

    def publish_observed_clarification(self, *, profile: str, session_id: str,
                                       request_id: str, question: str) -> None:
        """Bind a presented prompt to the one exact live Hermes hook turn.

        The adapter has already resolved ``session_id`` from Hermes' public
        session index. The turn comes only from the matching ``pre_llm_call``
        observation; no routing key, request id, timestamp, or generated value is
        accepted as a substitute.
        """
        profile = _identifier(profile, _PROFILE)
        session_id = _identifier(session_id)
        self._session(profile, session_id)
        with self._lock:
            turns = [key[2] for key, work in self._work.items()
                     if key[:2] == (profile, session_id)
                     and not work["terminal"] and work["outcome"] is None]
        if len(turns) != 1:
            raise ManagedNotificationError("notification_clarification_turn_unavailable", 409)
        self.publish_clarification(
            profile=profile,
            session_id=session_id,
            turn_id=turns[0],
            request_id=request_id,
            question=question,
        )

    def publish_clarification(self, *, profile: str, session_id: str, turn_id: str,
                              request_id: str, question: str) -> None:
        """Producer seam for the existing clarification presenter.

        The parent adapter wiring calls this only after Hermes emitted an actionable
        native clarification for the exact stored session. It performs no network I/O.
        """
        profile = _identifier(profile, _PROFILE)
        with self._lock:
            if profile not in self._clarification_profiles:
                raise ManagedNotificationError("notification_clarification_producer_unavailable", 503)
        session_id = _identifier(session_id)
        turn_id = _identifier(turn_id)
        request_id = _identifier(request_id)
        with self._lock:
            if self._asked.get((profile, session_id, turn_id), 0) > self.clock() - _ASKED_WINDOW_SECONDS:
                return
        self._session(profile, session_id)
        self._queue_event(profile, session_id, turn_id, _CLARIFICATION_EVENT,
                          event_key=request_id, content_text=self._rich_text(question))

    @staticmethod
    def _local_agent(handle: str) -> str | None:
        """The agent on this computer that signs its messages @handle, or None."""
        profile = "default" if handle == "hermes" else handle
        if profile == "default":
            return profile
        if not _PROFILE.fullmatch(profile):
            return None
        from hermes_constants import get_hermes_home

        home = get_hermes_home()
        root = home.parent.parent if home.parent.name == "profiles" else home
        return profile if (root / "profiles" / profile).is_dir() else None

    def _observe_agent_messages(self, profile: str, session_id: str, payload: dict[str, Any]):
        """Messages since this agent last spoke: a delivery can save one without a turn of its
        own, and the turn starts on Hermes' notice that the handoff finished instead."""
        history = payload.get("conversation_history")
        recent: list[Any] = []
        for row in reversed(history if isinstance(history, list) else []):
            if not isinstance(row, dict) or row.get("role") == "assistant":
                break
            if row.get("role") == "user":
                recent.append(row.get("content"))
        for message in [*reversed(recent[:8]), payload.get("user_message")]:
            self._observe_agent_message(profile, session_id, message)

    def _observe_agent_message(self, profile: str, session_id: str, message: Any):
        """Another agent here wrote to this one, often its answer to work this one handed over.
        A phone with Peer chats on hears it from that agent, in this agent's chat, once."""
        if not isinstance(message, str):
            return
        text = message.strip()
        match = _AGENT_MESSAGE.match(text)
        if not match:
            return
        sender = self._local_agent(match.group(1))
        body = text[match.end():].strip()
        if not sender or sender == profile or not body:
            return
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        self._queue_event(profile, session_id, f"agent-message.{digest[:32]}", "session.completed",
                          event_key=digest, content_text=body, sender=sender)

    def _openable_chat(self, profile: str, session_id: str) -> bool | None:
        """Whether a session is a chat of this agent that a person reads: True or False, or None
        when its store can't say right now."""
        def read(db):
            row = db.get_session(session_id)
            return (isinstance(row, dict) and row.get("id") == session_id and row.get("profile_name") == profile
                    and not row.get("deleted_at") and not scheduled_links.is_unattended(row))
        try:
            return bool(self.session_opener(profile, read, read_only=True))
        except (LookupError, OSError, ValueError, sqlite3.Error):
            return None

    def _observe_cron_tool(self, profile: str, session_id: str, payload: dict[str, Any]):
        """The agent made, changed or removed a scheduled job with Hermes' cron tool. Made or
        changed in a person's chat, the job's alerts take a phone back to that chat."""
        change = scheduled_links.cron_tool_change(payload.get("tool_name"), payload.get("args"), payload.get("result"))
        if change is None:
            return
        action, job = change
        if action == "unlink":
            with self._db() as db:
                scheduled_links.unlink(db, profile, job)
            return
        # A scheduled run's own turn is no one's chat, and neither is a session of another agent.
        if scheduled_links.job_of_run(profile, session_id) or self._openable_chat(profile, session_id) is not True:
            return
        with self._db() as db:
            scheduled_links.link(db, profile, job, session_id, int(self.clock()))

    def _scheduled_link(self, profile: str, session_id: str) -> str | None:
        """Where a scheduled run's alert takes a phone that opens links: the job's chat while it is
        still this agent's, else the job. None when the run names no job: the alert keeps the run."""
        try:
            job = scheduled_links.job_of_run(profile, session_id)
            if job is None:
                return None
            with self._db() as db:
                chat = scheduled_links.linked_chat(db, profile, job)
            if chat is not None:
                openable = self._openable_chat(profile, chat)
                if openable:
                    return scheduled_links.CHAT_PREFIX + chat
                if openable is False:
                    with self._db() as db:
                        scheduled_links.unlink(db, profile, job, chat)
            return scheduled_links.JOB_PREFIX + job
        except (ValueError, OSError, sqlite3.Error):
            logger.warning("Scheduled alert link unavailable; the alert names its run")
            return None

    def _kind_is_off(self, profile: str, now: int, kind: str) -> bool:
        """Whether any phone with this agent's alerts turned this kind off."""
        with self._db() as db:
            return db.execute(f"SELECT 1 FROM alert_kinds k JOIN grants g ON g.grant_id=k.grant_id WHERE k.{_ALERT_KINDS[kind]}=0 "
                              "AND g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?",
                              (now, profile)).fetchone() is not None

    def _is_group_chat(self, profile: str, session_id: str) -> bool:
        """Whether a session is a Group Chat member's turn. A session that can't be read isn't."""
        try:
            row = self.session_opener(profile, lambda db: db.get_session(session_id), read_only=True)
        except Exception:
            return False
        source = row.get("source") if isinstance(row, dict) and row.get("id") == session_id else None
        return isinstance(source, str) and source.strip().lower() == _GROUP_CHAT_PLATFORM

    def _filters_channels(self, profile: str, now: int) -> bool:
        """Whether any phone with this agent's alerts turned a channel off."""
        with self._db() as db:
            rows = db.execute("SELECT c.rules FROM channel_rules c JOIN grants g ON g.grant_id=c.grant_id "
                              "WHERE g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?",
                              (now, profile)).fetchall()
        return any(not notification_channels.ChannelRules.stored(row["rules"]).is_default for row in rows)

    def _alert_channels(self, profile: str, session_id: str, event_type: str) -> frozenset[str] | None:
        """The channels an alert comes from: its session's source, or for a scheduled run, where the job
        delivers. None when the session can't be read: the alert isn't filtered then."""
        try:
            row = self.session_opener(profile, lambda db: db.get_session(session_id), read_only=True)
        except Exception:  # A gone or unreadable session still alerts, as before.
            row = None
        row = row if isinstance(row, dict) and row.get("id") == session_id else {}
        # Agents' Bot Chat shows in bighelp, whichever way Hermes made it (its CLI stores `cli`).
        # Peer chats has its own switch.
        title = row.get("title")
        if isinstance(title, str) and title.strip() == _PEER_CHAT_TITLE:
            return frozenset({notification_channels.BIGHELP})
        source = row.get("source")
        cron = isinstance(source, str) and source.strip().lower() == "cron"
        if event_type.startswith("scheduled.") or cron or (source is None and _CRON_SESSION.fullmatch(session_id)):
            job = scheduled_links.job_of_run(profile, session_id)
            return notification_channels.scheduled_channels(profile, job, failed=event_type == "scheduled.failed",
                                                            jobs=self.cron_jobs)
        channel = notification_channels.channel_of_source(source) if isinstance(source, str) else None
        return frozenset({channel}) if channel else None

    def _queue_event(self, profile: str, session_id: str, turn_id: str, event_type: str,
                     *, tool_call_id: str | None = None, event_key: str = "",
                     content_text: str, title: str | None = None, workflow_kind: str | None = None,
                     alerted_devices: set[str] | None = None, sender: str | None = None,
                     delivery: bool = False) -> int:
        """Queues one alert for each phone that gets it and returns how many. A delivery is
        bighelp_send_notification's alert: it files under scheduled.completed, and its link opens the chat."""
        approval = event_type == _APPROVAL_EVENT
        tool_call_id = _identifier(tool_call_id) if approval else ""
        content_text = self._rich_text(content_text)
        agent_name, avatar = self._agent_presentation(profile)
        if title:
            agent_name = title
        if sender:
            # Another agent's message reads as from that agent: its name, and its picture (or bighelp's).
            try:
                agent_name, avatar = self._agent_presentation(sender)
            except ManagedNotificationError:
                from .adapter import profile_display_name
                agent_name = profile_display_name(sender)
        now = int(self.clock())
        queued: list[str] = []
        if delivery:
            link = scheduled_links.CHAT_PREFIX + session_id if self._openable_chat(profile, session_id) is True else None
        else:
            link = self._scheduled_link(profile, session_id) if event_type.startswith("scheduled.") else None
        # Kinds a phone can turn off. Questions and approvals always alert, even from a group chat.
        scheduled_run = event_type.startswith("scheduled.") and not delivery
        group_chat = (workflow_kind is None and sender is None and not delivery
                      and event_type not in (_APPROVAL_EVENT, _CLARIFICATION_EVENT)
                      and self._kind_is_off(profile, now, "groupChats") and self._is_group_chat(profile, session_id))
        # Agents talking to each other alert only phones that asked for it (Peer chats).
        peer_chat = sender is not None or (workflow_kind is None and event_type in _PEER_QUIET_EVENTS
                                           and self._is_peer_chat(profile, session_id, turn_id))
        # Where the alert comes from, worked out only when a phone here picks its channels. Workflows are
        # bighelp's own and have their own switches.
        filtering = workflow_kind is None and sender is None and self._filters_channels(profile, now)
        channels = self._alert_channels(profile, session_id, event_type) if filtering else None
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT g.* FROM grants g WHERE g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?", (now, profile)).fetchall()
            for row in rows:
                grant = json.loads(row["public_json"])
                if event_type not in grant["eventTypes"]: continue
                if filtering and not self._channel_rules(db, grant["grantId"]).allows(channels): continue
                if scheduled_run or delivery or group_chat:
                    kinds = self._alert_kinds(db, grant["grantId"])
                    if (scheduled_run and not kinds["scheduledTasks"] or delivery and not kinds["deliveries"]
                            or group_chat and not kinds["groupChats"]):
                        continue
                if peer_chat and not db.execute("SELECT 1 FROM preferences WHERE grant_id=? AND peer_chats=1", (grant["grantId"],)).fetchone():
                    continue
                if workflow_kind is not None:
                    if not self._workflow_alerts(db, grant["grantId"])[workflow_kind]:
                        continue
                    # One alert per device, though it may hold a grant for more than one agent here.
                    device = grant.get("instanceId") or grant["grantId"]
                    if alerted_devices is not None:
                        if device in alerted_devices:
                            continue
                        alerted_devices.add(device)
                digest = hashlib.sha256(canonical_json_bytes(
                    [profile, session_id, turn_id, event_type, event_key])).hexdigest()
                event_id = self._approval_event_id(grant["grantId"], profile, session_id, turn_id, tool_call_id) if approval else grant["grantId"] + ":" + digest
                if db.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone(): continue
                if approval:
                    # The direct listener and event detail must honor the same recipient/session
                    # boundary as the final push, before sealing or offering the command.
                    if not db.execute("SELECT 1 FROM subscriptions WHERE grant_id=? AND profile=? AND session_id=?",
                                      (grant["grantId"], profile, session_id)).fetchone(): continue
                    turn_end = self._approval_event_id(grant["grantId"], profile, session_id, turn_id, "")
                    if db.execute("SELECT 1 FROM approval_attention WHERE event_id IN (?,?)", (event_id, turn_end)).fetchone(): continue
                    if db.execute("SELECT COUNT(*) FROM approval_attention WHERE grant_id=?", (grant["grantId"],)).fetchone()[0] >= _APPROVAL_LIMIT: continue
                if db.execute("SELECT COUNT(*) FROM events WHERE grant_id=?", (grant["grantId"],)).fetchone()[0] >= 4096: continue
                if db.execute("SELECT COUNT(*) FROM pending WHERE grant_id=? AND state IN ('pending','sending')", (grant["grantId"],)).fetchone()[0] >= 32: continue
                # Alerts leave this host only sealed for the phone. Until the phone has
                # registered its key (it does right after enrolling), there's no alert.
                recipient = db.execute("SELECT public_key FROM recipients WHERE grant_id=?", (grant["grantId"],)).fetchone()
                if not recipient:
                    logger.info("Managed notification skipped: the phone's content key isn't registered yet")
                    continue
                content_kind = ("workflow" if workflow_kind is not None
                                else "approval" if approval else "clarification" if event_type == _CLARIFICATION_EVENT
                                else "scheduled" if event_type.startswith("scheduled.")
                                else "subagent" if event_type.startswith("subagent.")
                                else "failure" if event_type == "session.failed" else "reply")
                detail = {"eventId": event_id, "eventType": event_type, "profile": profile,
                          "sessionId": session_id, "turnId": turn_id, "occurredAt": now,
                          "agent": {"id": profile, "name": agent_name,
                                    "avatarSha256": avatar["sha256"]},
                          "content": {"kind": content_kind, "text": content_text}}
                expires = min(now + (_APPROVAL_TTL_SECONDS if approval else 300 if event_type == _CLARIFICATION_EVENT else 900), grant["expiresAt"])
                if approval:
                    db.execute("INSERT INTO approval_attention VALUES(?,?,?,?,?,?,?,?,?,?)",
                               (event_id, grant["grantId"], profile, session_id, turn_id, tool_call_id,
                                self._approval_owner, "pending", expires, "observed"))
                reference = session_reference(profile, session_id)
                # The run stays the alert's identity; a phone that opens links is taken to the job's chat or the job.
                if link and db.execute("SELECT 1 FROM scheduled_links WHERE grant_id=? AND enabled=1",
                                       (grant["grantId"],)).fetchone():
                    reference = session_reference(profile, link)
                # End to end: only the enrolled phone can read the name, text and avatar.
                raw = self._sealed_event(db, grant["grantId"], recipient["public_key"], event_id=event_id,
                    event_type=event_type, session_reference=reference,
                    turn_id=_relay_turn(turn_id, session_id), occurred_at=now,
                    title=agent_name, text=content_text, avatar=avatar)
                db.execute("INSERT INTO events VALUES(?,?,?,?)",
                           (event_id, grant["grantId"], canonical_json_bytes(detail).decode(), now))
                due = now + _APPROVAL_GRACE_SECONDS if approval else now
                # A device with bighelp open gets it directly first; the push waits for its ack.
                # In its Quiet Hours it gets no offer, and _send_row skips the push.
                if not quiet_hours.is_quiet(self._quiet_window(grant["grantId"], db), now):
                    due = live_alerts.offer(db, grant["grantId"], event_id, due, self.clock())
                db.execute("INSERT INTO pending(intent_id,grant_id,path,raw,expires,state,next_attempt,session_ref) VALUES(?,?,?,?,?,'pending',?,?)",
                           (event_id, grant["grantId"], "/events", raw, expires, due, reference))
                host_telemetry.alert_queued(event_type=event_type, queue_ms=max(0, due - now) * 1000)
                if not approval:
                    queued.append(event_id)
        self._wake.set()
        # Approvals wait their grace period and stay with the sender that owns them.
        if queued and self._send_on_queue is not None:
            self._send_on_queue(lambda: self._send_now(queued))
        return len(queued)

    def notify(self, profile: str, session_id: str, title: str, message: str) -> dict[str, Any]:
        """An agent's own alert (bighelp_send_notification): the phones enrolled for this agent get it now,
        without a scheduled task. Returns {"sent": devices} or {"sent": 0, "reason": plain words}. A phone
        that turned Deliveries off, or is in its Quiet Hours, follows its own choice like any alert."""
        profile = _identifier(profile, _PROFILE)
        session_id = session_id if _ID.fullmatch(session_id or "") else f"delivery.{uuid.uuid4().hex}"
        now = int(self.clock())
        with self._db() as db:
            devices = [row for row in db.execute(
                "SELECT g.grant_id,g.public_json FROM grants g WHERE g.state='active' AND g.expires>? "
                "AND json_extract(g.public_json,'$.profile')=?", (now, profile)).fetchall()
                if "scheduled.completed" in json.loads(row["public_json"])["eventTypes"]]
            if not devices:
                return {"sent": 0, "reason": "No phone has notifications on for this agent."}
            if not any(self._alert_kinds(db, row["grant_id"])["deliveries"] for row in devices):
                return {"sent": 0, "reason": "Every phone turned off Deliveries for this agent."}
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM delivery_log WHERE sent_at<=?", (now - _DELIVERY_WINDOW_SECONDS,))
            if db.execute("SELECT COUNT(*) FROM delivery_log WHERE profile=?", (profile,)).fetchone()[0] >= _DELIVERY_LIMIT:
                return {"sent": 0, "reason": f"This agent already sent {_DELIVERY_LIMIT} notifications in the last hour. "
                                             "Try again later."}
            reservation = db.execute("INSERT INTO delivery_log VALUES(?,?)", (profile, now)).lastrowid
        unique = uuid.uuid4().hex
        sent = 0
        try:
            sent = self._queue_event(profile, session_id, f"delivery.{unique}", "scheduled.completed",
                                     event_key=unique, content_text=f"{title} — {message}", delivery=True)
        finally:
            if not sent:  # A notification nobody got doesn't count toward the hour's limit.
                with self._db() as db:
                    db.execute("DELETE FROM delivery_log WHERE rowid=?", (reservation,))
        return {"sent": sent} if sent else {"sent": 0, "reason": "No phone could be alerted right now."}

    def observe(self, hook: str, *, profile: str, **payload: Any):
        """Synchronous stock hook: persist only; never perform network I/O here."""
        try:
            self._observe(hook, profile=profile, **payload)
        except (ValueError, OSError, sqlite3.Error):
            logger.warning("Managed notification lifecycle observation unavailable")

    def _observe(self, hook: str, *, profile: str, **payload: Any):
        if self._stop.is_set(): return
        payload = _short_turn_ids(payload)
        # A workflow stage's turns never alert or drive a Live Activity; a command
        # it asks to run still needs the person's approval.
        stage_session = payload.get("parent_session_id") if hook in ("subagent_start", "subagent_stop") \
            else payload.get("session_id")
        if hook not in _APPROVAL_HOOKS and in_workflow_stage(
                stage_session if isinstance(stage_session, str) else "",
                payload.get("user_message") if hook == "pre_llm_call" else None): return
        if hook in _APPROVAL_HOOKS:
            self._observe_approval(hook, profile=profile, **payload)
            return
        if hook not in ("pre_llm_call", "post_llm_call", "pre_tool_call", "post_tool_call", "post_api_request",
                        "on_session_end", "subagent_start", "subagent_stop"):
            return
        profile = _identifier(payload.get("profile_name") or profile, _PROFILE)
        child_hook = hook in ("subagent_start", "subagent_stop")
        session_id = payload.get("parent_session_id") if child_hook else payload.get("session_id")
        if not isinstance(session_id, str) or not _ID.fullmatch(session_id): return
        if not child_hook and (payload.get("parent_session_id") or payload.get("platform") == "subagent"): return
        # Recorded with or without a phone enrolled, so a phone that enrolls later still gets the job's chat.
        if hook == "post_tool_call" and scheduled_links.is_cron_tool(payload.get("tool_name")):
            self._observe_cron_tool(profile, session_id, payload)
        with self._db() as db:
            if not db.execute("SELECT 1 FROM grants g WHERE g.state='active' AND g.expires>? AND json_extract(g.public_json,'$.profile')=?", (int(self.clock()), profile)).fetchone(): return
        if hook == "pre_tool_call" and payload.get("tool_name") == "clarify" and not child_hook:
            self._observe_question(profile, session_id, payload)
        if hook in ("pre_llm_call", "post_llm_call") and not child_hook:
            self._note_turn_start(profile, session_id, payload.get("turn_id"), payload.get("user_message"))
        if hook == "pre_llm_call" and not child_hook:
            try:
                self._observe_agent_messages(profile, session_id, payload)
            except (ValueError, OSError):
                logger.warning("Agent message alert unavailable")
        turn = payload.get("turn_id")
        if hook == "post_llm_call" and isinstance(turn, str) and _ID.fullmatch(turn):
            coordinate = (profile, session_id, turn)
            scheduled = payload.get("platform") == "cron" or _CRON_SESSION.fullmatch(session_id) is not None
            try:
                # A turn Hermes keeps silent keeps no reply here either, so neither this alert
                # nor the on_session_end fallback pushes a marker. Failures still alert. The
                # check reads the raw reply: _rich_text collapses the lines the loose rule reads.
                reply = _delivered_reply(
                    payload.get("assistant_response"), history=payload.get("conversation_history"),
                    autonomous=scheduled or payload.get("platform") in _AUTONOMOUS_PLATFORMS,
                    group_chat=payload.get("platform") == _GROUP_CHAT_PLATFORM)
                # Cards in the reply read as words, never as their JSON (card_previews.py).
                response_text = (self._rich_text(reply_preview(reply, payload.get("conversation_history")))
                                 if reply else "")
            except ManagedNotificationError:
                response_text = ""
            if response_text:
                with self._lock:
                    self._responses[coordinate] = response_text
                    self._responses.move_to_end(coordinate)
                    while len(self._responses) > 256:
                        self._responses.popitem(last=False)
            # Hermes fires post_llm_call once per finished, uninterrupted turn, right after the
            # reply is saved. on_session_end comes only after post-turn work (external memory
            # sync, reviews) that can take several seconds, so the reply alert goes out now.
            if response_text and not child_hook:
                try:
                    self._queue_event(profile, session_id, turn,
                                      "scheduled.completed" if scheduled else "session.completed",
                                      content_text=response_text)
                except (ValueError, OSError):
                    logger.warning("Notification presentation unavailable; work state remains authoritative")
                else:
                    with self._lock:
                        self._alerted[coordinate] = True
                        while len(self._alerted) > 256:
                            self._alerted.popitem(last=False)
        if not child_hook and isinstance(turn, str) and _ID.fullmatch(turn):
            if hook == "on_session_end":
                self._retire_approval_scope(profile, session_id, turn, "", "turn_end")
            elif hook == "post_tool_call":
                tool = payload.get("tool_call_id")
                if isinstance(tool, str) and _ID.fullmatch(tool):
                    self._retire_approval_scope(profile, session_id, turn, tool, "tool_end")
        if (hook == "on_session_end" and isinstance(turn, str) and _ID.fullmatch(turn)
                and payload.get("interrupted") is not True):
            with self._lock:
                content = self._responses.pop((profile, session_id, turn), "")
                alerted = self._alerted.pop((profile, session_id, turn), False)
            # Alert presentation must not prevent the authoritative work/Activity
            # terminal below, including turns with no text or unavailable avatars.
            # A turn already alerted from post_llm_call gets no second alert, not even
            # "failed": that alert already carried the reply Hermes wrote about it.
            try:
                if alerted: raise _AlreadyAlerted()
                scheduled = payload.get("platform") == "cron" or _CRON_SESSION.fullmatch(session_id) is not None
                if payload.get("failed") is True:
                    content = self._rich_text(payload.get("error") or content)
                    self._queue_event(profile, session_id, turn,
                                      "scheduled.failed" if scheduled else "session.failed",
                                      content_text=content)
                elif payload.get("completed") is True and content:
                    self._queue_event(profile, session_id, turn,
                                      "scheduled.completed" if scheduled else "session.completed",
                                      content_text=content)
            except _AlreadyAlerted:
                pass
            except (ValueError, OSError):
                logger.warning("Notification presentation unavailable; work state remains authoritative")
        with self._lock:
            if child_hook:
                child = payload.get("child_session_id") or payload.get("child_subagent_id")
                turn = self._child_owners.get((profile, session_id, child)) if isinstance(child, str) else None
                if turn is None and hook == "subagent_start": turn = payload.get("parent_turn_id")
            if not isinstance(turn, str) or not _ID.fullmatch(turn): return
            coordinate = (profile, session_id, turn)
            work = self._work.get(coordinate)
            if hook == "pre_llm_call" and isinstance(turn, str) and _ID.fullmatch(turn):
                if work is None or work["turn"] != turn:
                    if len(self._work) >= 128:
                        # Never discard a live cohort or an activity's retained
                        # canonical owner merely because newer work appeared.
                        with self._db() as db:
                            bound = {(row["profile"], row["session_id"], row["work_turn"])
                                     for row in db.execute("SELECT profile,session_id,work_turn FROM activities WHERE lease_expires>?", (int(self.clock()),))}
                        evicted = next((key for key, value in self._work.items()
                                        if value["terminal"] and key not in bound), None)
                        if evicted is None: return
                        self._work.pop(evicted)
                        for child_key in tuple(self._child_owners):
                            if child_key[:2] == evicted[:2] and self._child_owners[child_key] == evicted[2]:
                                self._child_owners.pop(child_key, None)
                                self._child_goals.pop(child_key, None)
                    work = {"turn": turn, "phase": "thinking", "outcome": None, "children": {}, "terminal": False,
                            "observed_at": int(self.clock()), "detail": card_detail.new_detail(int(self.clock()))}
                    self._work[coordinate] = work
                elif work["terminal"]: return
            if work is None or work["terminal"]: return
            # A turn observed before this plugin version loaded has none yet.
            work.setdefault("detail", card_detail.new_detail(work["observed_at"]))
            if child_hook:
                child = payload.get("child_session_id") or payload.get("child_subagent_id")
                parent_turn = payload.get("parent_turn_id")
                if not isinstance(child, str) or not _ID.fullmatch(child): return
                owner_key = (profile, session_id, child)
                if hook == "subagent_start":
                    if not isinstance(parent_turn, str) or parent_turn != work["turn"]: return
                    if len(work["children"]) >= 128 and child not in work["children"]: return
                    self._child_owners.setdefault(owner_key, parent_turn)
                    if self._child_owners[owner_key] != work["turn"]: return
                    goal = payload.get("child_goal")
                    if isinstance(goal, str):
                        goal = " ".join(goal.split())
                        if goal:
                            self._child_goals.setdefault(owner_key, goal[:400])
                    # A repeated start after stop cannot resurrect this child.
                    work["children"].setdefault(child, "active")
                    if work["children"][child] == "active" and isinstance(goal, str) and goal:
                        work["detail"]["goals"][child] = card_detail._line(goal, 60)
                else:
                    if self._child_owners.get(owner_key) != work["turn"] or work["children"].get(child) != "active": return
                    work["children"][child] = "ended"
                    work["detail"]["goals"].pop(child, None)
                    status = payload.get("child_status")
                    goal = payload.get("child_goal")
                    if not isinstance(goal, str) or not " ".join(goal.split()):
                        goal = self._child_goals.get(owner_key, "")
                    goal = " ".join(goal.split()) if isinstance(goal, str) else ""
                    if status in ("completed", "failed") and goal:
                        self._queue_event(
                            profile, session_id, turn,
                            "subagent.completed" if status == "completed" else "subagent.failed",
                            event_key=child,
                            content_text=f"{goal} — {status}",
                        )
                    self._child_goals.pop(owner_key, None)
            elif turn != work["turn"] or work["terminal"] or work["outcome"] is not None: return
            elif hook == "on_session_end":
                if payload.get("interrupted") is True:
                    work["outcome"] = "cancelled"
                elif payload.get("failed") is True:
                    work["outcome"] = "failed"
                    # Significant alert already persisted independently of activity state.
                elif payload.get("completed") is True:
                    work["outcome"] = "completed"
                    # Significant alert already persisted independently of activity state.
                else: return
            elif hook == "post_llm_call":
                work["phase"] = "responding"
                work["detail"]["preview"] = self._responses.get((profile, session_id, turn), "")
            elif hook == "post_api_request":
                # One model request of the turn ended. The phase is the tool hooks' to set.
                card_detail.model_answered(work["detail"], payload)
            elif hook == "pre_tool_call":
                card_detail.tool_started(work["detail"], payload.get("tool_name"), payload.get("args"))
                question = _clarify_question(payload.get("args")) if payload.get("tool_name") == "clarify" else ""
                work["detail"]["question"] = question
                work["detail"]["ask"] = "q" if question else ""
                work["phase"] = "waiting" if question else "using_tool"
            elif hook == "post_tool_call":
                card_detail.tool_finished(work["detail"], payload.get("tool_name"), payload.get("args"))
                work["detail"]["question"] = work["detail"]["ask"] = ""
                work["phase"] = "using_tool"
            work["observed_at"] = int(self.clock())
            phase, active_count, terminal = self._work_projection(work)
            work["terminal"] = terminal
            # Rich-v1 uses completed as the terminal transport state. Stopped
            # remains explicit fixed copy; cancellation never queues an alert.
            self._queue_activity(profile, session_id, work["turn"], phase, active_count, terminal,
                                 allow_bind=hook == "pre_llm_call", stopped=work["outcome"] == "cancelled" and terminal,
                                 detail=work["detail"])

    def _observe_card_approval(self, hook: str, profile: str, payload: dict[str, Any]):
        """A command waits for the person's yes: the card says so until they answer."""
        session_id, turn = payload.get("session_id"), payload.get("turn_id")
        if not isinstance(session_id, str) or not isinstance(turn, str): return
        with self._lock:
            work = self._work.get((profile, session_id, turn))
            if work is None or work["terminal"] or work["outcome"] is not None: return
            work.setdefault("detail", card_detail.new_detail(work["observed_at"]))
            asking = hook == "pre_approval_request"
            # A short command is shown whole, so the phone may take the answer on the card. Anything
            # longer shows its description, and the person reads the command in the app first.
            command = card_detail.whole_command(payload.get("command")) if asking else ""
            work["detail"]["question"] = (command or self._rich_text(payload.get("description") or payload.get("command"))) if asking else ""
            work["detail"]["ask"] = ("c" if command else "a") if asking else ""
            work["phase"] = "waiting" if asking else "using_tool"
            phase, active_count, terminal = self._work_projection(work)
            self._queue_activity(profile, session_id, turn, phase, active_count, terminal, detail=work["detail"])

    def _queue_activity(self, profile: str, session_id: str, turn: str, phase: str, count: int, terminal: bool, *,
                        allow_bind: bool = False, stopped: bool = False, detail: dict[str, Any] | None = None,
                        at_once: bool = False):
        now = int(self.clock())
        with self._db() as db:
            rows = db.execute("SELECT a.*,g.expires AS grant_expires FROM activities a JOIN grants g USING(grant_id) WHERE a.profile=? AND a.session_id=? AND a.state='active' AND a.lease_expires>? AND g.state='active' AND g.expires>?", (profile, session_id, now, now)).fetchall()
            for row in rows:
                if row["work_turn"] not in (None, turn) or (row["work_turn"] is None and not allow_bind): continue
                action = "Stopped" if stopped and terminal and phase == "completed" else _ACTIONS[phase]
                # With the phone's key for this row, the update also carries the sealed detail.
                key = bytes(row["card_key"]) if row["card_key"] else None
                plain = card_detail.plaintext(detail, phase) if key and detail else None
                status = json.dumps([turn, phase, count, action])
                signature = status if plain is None else json.dumps([turn, phase, count, action, card_detail.digest(plain)])
                # A real hook re-sends an unchanged state once a minute, inside the
                # 120-second stale window, so a long run of tool calls stays current.
                if row["last_signature"] == signature and row["last_queued_at"] > now - _ACTIVITY_REFRESH_SECONDS: continue
                # Queue the latest significant state.
                pending = db.execute("SELECT raw,next_attempt FROM pending WHERE activity_id=? AND state='pending' ORDER BY next_attempt LIMIT 1", (row["activity_id"],)).fetchone()
                timestamp = max(now, json.loads(bytes(pending["raw"]))["timestamp"]) if pending else max(now, row["last_timestamp"] + 1)
                expires = min(timestamp + 120, row["grant_expires"], row["lease_expires"])
                if expires <= timestamp: continue
                update_id = b64url_encode(hashlib.sha256(canonical_json_bytes([row["grant_id"], row["activity_id"], turn, signature, timestamp])).digest())
                update = {"version": 2, "updateId": update_id, "sessionReference": row["session_ref"], "phase": phase,
                          "currentAction": action, "progress": 100 if terminal else 0, "completedSteps": 0,
                          "activeSubagentCount": count, "latestTool": None, "timestamp": timestamp, "expires": expires}
                urgent = terminal or phase == "waiting" or at_once
                # A card with detail changes with each step, so its updates go _DETAIL_SPACING apart, not 30 s.
                due = now if urgent else max(now, pending["next_attempt"] if pending else row["last_queued_at"] + (_DETAIL_SPACING if plain else 30))
                loud = True
                if plain is not None:
                    update["sealed"] = card_detail.seal(key, timestamp, plain)
                    # Apple limits high-priority card updates. A new step alone goes at low priority,
                    # except that one update every _LOUD_SPACING is high, so a locked phone keeps up.
                    # An update that takes the place of a high-priority one that never left is high too.
                    same_status = (row["last_signature"] or "").startswith(status[:-1] + ",")
                    waiting_loud = pending is not None and not json.loads(bytes(pending["raw"])).get("quiet")
                    loud = urgent or waiting_loud or not same_status or due - row["last_loud_at"] >= _LOUD_SPACING
                    if not loud: update["quiet"] = True
                # Only nonterminal updates may be superseded; terminal is durable.
                db.execute("DELETE FROM pending WHERE activity_id=? AND state='pending'", (row["activity_id"],))
                db.execute("INSERT INTO pending(intent_id,grant_id,path,raw,expires,state,next_attempt,session_ref,activity_id) VALUES(?,?,?,?,?,'pending',?,?,?)", (update_id, row["grant_id"], "/live-activities/" + row["activity_id"] + "/updates", canonical_json_bytes(update), expires, due, row["session_ref"], row["activity_id"]))
                db.execute("UPDATE activities SET work_turn=?,state=?,last_timestamp=?,last_signature=?,last_queued_at=?,last_loud_at=? WHERE activity_id=?", (turn, "terminal_pending" if terminal else "active", timestamp, signature, due, due if loud else row["last_loud_at"], row["activity_id"]))
                host_telemetry.alert_queued(event_type="liveactivity", queue_ms=max(0, due - now) * 1000)
        self._wake.set()

    def producer_loaded(self, profile: str, *, start_worker: bool = True,
                        approval_hooks_loaded: bool = False,
                        clarification_producer_loaded: bool = False):
        with self._lock:
            self._loaded_profiles.add(profile)
            if approval_hooks_loaded:
                self._approval_profiles.add(profile)
            if clarification_producer_loaded:
                self._clarification_profiles.add(profile)
            if start_worker and self._keeper is None:
                # In every Hermes process, not only the one that sends: a turn's state lives where it runs.
                self._keeper = threading.Thread(target=self._keep_cards_current, name="loopdy-card-refresh", daemon=True)
                self._keeper.start()
            if start_worker and self._worker is None:
                lock_path = self.directory / "worker.lock"
                fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                lock = os.fdopen(fd, "a+b")
                try: self._fcntl.flock(lock, self._fcntl.LOCK_EX | self._fcntl.LOCK_NB)
                except BlockingIOError:
                    lock.close(); return
                self._worker_lock = lock
                self._worker = threading.Thread(target=self._run, name="loopdy-managed-notifications", daemon=True)
                self._worker.start()

    def _keep_cards_current(self):
        while not self._stop.wait(_CARD_REFRESH_TICK):
            try: self.refresh_activities()
            except (ValueError, OSError, sqlite3.Error): logger.warning("Live Activity refresh unavailable")

    def refresh_activities(self):
        """Sends a running turn's state again while no hook fires.

        A card goes stale 120 seconds after its last update. A question that waits for the person,
        or one long tool call, fires no hook in that time, and the card then said its updates paused.
        `_queue_activity` sends an unchanged state at most once in _ACTIVITY_REFRESH_SECONDS. A turn with
        no hook for _REFRESH_WITHOUT_HOOKS is left alone, unless it waits for the person.
        """
        now = int(self.clock())
        with self._lock:
            for (profile, session_id, turn), work in list(self._work.items()):
                if work["terminal"] or work["outcome"] is not None: continue
                if work["phase"] != "waiting" and now - work["observed_at"] > _REFRESH_WITHOUT_HOOKS: continue
                phase, count, terminal = self._work_projection(work)
                self._queue_activity(profile, session_id, turn, phase, count, terminal, detail=work.get("detail"))

    def close(self):
        self._stop.set(); self._wake.set()
        if self._worker is not None: self._worker.join(timeout=15)
        with self._lock:
            self._loaded_profiles.clear()
            self._approval_profiles.clear()
            self._clarification_profiles.clear()
            self._child_goals.clear()
            if self._worker_lock is not None and (self._worker is None or not self._worker.is_alive()):
                self._worker_lock.close(); self._worker_lock = None

    def _run(self):
        while not self._stop.is_set():
            try:
                # Workflow alerts must never stop the sender for everything else.
                self.queue_workflow_alerts()
            except Exception:
                logger.warning("Workflow alerts unavailable", exc_info=True)
            try: self.queue_sign_in_wakes(); self.drain_pending()
            except (ValueError, OSError, sqlite3.Error): logger.warning("Managed notification journal unavailable")
            # Short wait: another Hermes process may have queued the alert (this process
            # owns the sender), and its wake-up doesn't reach this thread.
            self._wake.wait(1); self._wake.clear()

    def _approval_transport_ready(self, row) -> bool:
        """Last local fence after signing, immediately before the HTTPS call.

        Do not hold a lock across network I/O: observers must not delay the
        native decision. A decision after this fence can still race admission;
        an accepted push is not recallable and only states a past-tense fact.
        """
        if self._stop.is_set(): return False
        with self._db() as db:
            attention = db.execute("SELECT * FROM approval_attention WHERE event_id=? AND grant_id=?",
                                   (row["intent_id"], row["grant_id"])).fetchone()
        if not attention or attention["owner"] != self._approval_owner or attention["state"] != "pending": return False
        try:
            self._session(attention["profile"], attention["session_id"])
        except (ValueError, OSError, sqlite3.Error):
            return False
        now = int(self.clock())
        with self._db() as db:
            current = db.execute("SELECT g.public_json,p.raw,p.session_ref FROM pending p "
                "JOIN approval_attention a ON a.event_id=p.intent_id AND a.grant_id=p.grant_id "
                "JOIN grants g ON g.grant_id=a.grant_id "
                "JOIN subscriptions s ON s.grant_id=a.grant_id AND s.profile=a.profile AND s.session_id=a.session_id "
                "WHERE p.intent_id=? AND p.state='sending' AND p.expires>? AND a.state='pending' AND a.owner=? AND a.expires>? "
                "AND g.state='active' AND g.expires>?",
                (row["intent_id"], now, self._approval_owner, now, now)).fetchone()
        if not current or self._stop.is_set(): return False
        grant = json.loads(current["public_json"])
        return (grant["profile"] == attention["profile"] and _APPROVAL_EVENT in grant["eventTypes"]
                and bytes(current["raw"]) == bytes(row["raw"])
                and current["session_ref"] == session_reference(attention["profile"], attention["session_id"]))

    def queue_workflow_alerts(self):
        """Alerts for workflow runs: one when a run needs the person, and when it ends.

        Reads the run journal (the workflow store's `events`) after the last entry seen, so a
        run that changes in any process alerts once. The first look starts at the newest entry:
        runs from before this plugin version don't alert.
        """
        events = self._workflow_events()
        if events is None:
            return
        rows, newest = events
        with self._db() as db:
            seen = db.execute("SELECT last_seq FROM workflow_cursor WHERE id=1").fetchone()
            if seen is None:
                db.execute("INSERT INTO workflow_cursor VALUES(1,?)", (newest,))
                return
            last = seen["last_seq"]
            profiles = [row[0] for row in db.execute(
                "SELECT DISTINCT json_extract(public_json,'$.profile') FROM grants WHERE state='active' AND expires>?",
                (int(self.clock()),))]
        for row in rows:
            if row["seq"] <= last:
                continue
            kind, event_type = _WORKFLOW_RUN_EVENTS[row["kind"]]
            name = " ".join(str(row["name"] or "Workflow").split())[:80] or "Workflow"
            devices: set[str] = set()
            for profile in sorted(profile for profile in profiles if isinstance(profile, str)):
                try:
                    self._queue_event(profile, WORKFLOW_SESSION_PREFIX + row["run_id"], f"workflow.{row['seq']}",
                                      event_type, content_text=row["text"] or name, title=name,
                                      workflow_kind=kind, alerted_devices=devices)
                except (ValueError, OSError):
                    logger.warning("Workflow alert presentation unavailable")
            last = row["seq"]
            with self._db() as db:
                db.execute("UPDATE workflow_cursor SET last_seq=? WHERE id=1", (last,))

    def _workflow_events(self):
        """(new run journal rows that alert, newest seq), or None while there's no workflow store."""
        try:
            from .workflow_api import workflows_root
            database = workflows_root() / "workflows.sqlite3"
        except Exception:
            return None
        if not database.is_file():
            return None
        with self._db() as db:
            seen = db.execute("SELECT last_seq FROM workflow_cursor WHERE id=1").fetchone()
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=1)
        except sqlite3.Error:
            return None
        try:
            connection.row_factory = sqlite3.Row
            newest = connection.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
            if seen is None:
                return [], newest
            kinds = ",".join("?" for _ in _WORKFLOW_RUN_EVENTS)
            rows = connection.execute(
                "SELECT e.seq,e.run_id,e.kind,e.text,w.name FROM events e JOIN runs r ON r.id=e.run_id "
                f"LEFT JOIN workflows w ON w.id=r.workflow_id WHERE e.seq>? AND e.kind IN ({kinds}) "
                "AND r.sample=0 ORDER BY e.seq LIMIT 50",
                (seen["last_seq"], *_WORKFLOW_RUN_EVENTS)).fetchall()
            return rows, newest
        except sqlite3.Error:
            return None
        finally:
            connection.close()

    def queue_sign_in_wakes(self):
        """A quiet push every few hours asks each enrolled phone to renew its sign-in.
        One per grant per interval: the interval is in the intent ID."""
        now = int(self.clock())
        interval = now // _SIGN_IN_WAKE_SECONDS
        raw = canonical_json_bytes({"version": 1, "reason": "renew-sign-in"})
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO pending(intent_id,grant_id,path,raw,expires,state,next_attempt,session_ref) "
                       "SELECT 'wake:'||g.grant_id||':'||?,g.grant_id,?,?,?,'pending',?,'' FROM grants g "
                       "JOIN recipients r USING(grant_id) WHERE g.state='active' AND g.expires>?",
                       (interval, _SIGN_IN_WAKE_PATH, raw, now + 3600, now, now))

    def drain_pending(self):
        """Bounded durable retry, exposed for main-owned no-send composition tests."""
        now = int(self.clock())
        with self._db() as db:
            # Never replay a previous producer's assertion of human waiting.
            # API-only construction is read-only here: retirement happens only in
            # the process-owned drain (not when another API reader opens the DB).
            db.execute("UPDATE approval_attention SET state='retired',reason=CASE WHEN owner!=? THEN 'recovery' ELSE 'timeout' END WHERE state='pending' AND (owner!=? OR expires<=?)", (self._approval_owner, self._approval_owner, now))
            db.execute("UPDATE pending SET state='retired' WHERE state IN ('pending','sending') AND intent_id IN (SELECT event_id FROM approval_attention WHERE state='retired')")
            db.execute("UPDATE pending SET state='pending' WHERE state='sending' AND next_attempt<=?", (now,))
            db.execute("UPDATE pending SET state='expired' WHERE state='pending' AND expires<=?", (now,))
            db.execute("DELETE FROM pending WHERE expires<?", (now - 86400,))
            db.execute("DELETE FROM events WHERE occurred_at<?", (now - 2592000,))
            db.execute("DELETE FROM grants WHERE expires<?", (now - 86400,))
            db.execute("DELETE FROM activities WHERE lease_expires<?", (now - 86400,))
            rows = db.execute("SELECT p.* FROM pending p JOIN grants g USING(grant_id) WHERE p.state='pending' AND p.next_attempt<=? AND p.expires>? AND g.state='active' AND g.expires>? ORDER BY p.next_attempt,p.intent_id LIMIT 32", (now, now, now)).fetchall()
        for row in rows:
            if self._stop.is_set(): return
            self._send_row(row)

    def _send_now(self, intent_ids: list[str]):
        """Sends alerts this process just queued. The claim below lets exactly one
        sender (this one or the owner's drain) deliver each; approvals never come here."""
        try:
            # Alerts offered to a device with bighelp open wait for its ack; the rest go first.
            waiting = live_alerts.offered(self, intent_ids)
            if waiting and len(waiting) < len(intent_ids):
                self._send_now([intent for intent in intent_ids if intent not in waiting])
                intent_ids = waiting
            live_alerts.await_acks(self, intent_ids)
            now = int(self.clock())
            with self._db() as db:
                marks = ",".join("?" * len(intent_ids))
                rows = db.execute(f"SELECT p.* FROM pending p JOIN grants g USING(grant_id) WHERE p.intent_id IN ({marks}) AND p.state='pending' AND p.next_attempt<=? AND p.expires>? AND g.state='active' AND g.expires>? ORDER BY p.intent_id", (*intent_ids, now, now, now)).fetchall()
            for row in rows:
                if self._stop.is_set(): return
                self._send_row(row)
        except (ValueError, OSError, sqlite3.Error):
            logger.warning("Managed notification immediate send unavailable; the sender retries")

    def _queued_event(self, row) -> tuple[str, bytes]:
        """Check the sealed event against its local journal entry before signing a retry."""
        event = json.loads(row["raw"])
        if not isinstance(event, dict) or event.get("version") != 3:
            raise ValueError("notification_event_invalid")
        with self._db() as db:
            detail = db.execute("SELECT detail_json FROM events WHERE event_id=? AND grant_id=?",
                                (row["intent_id"], row["grant_id"])).fetchone()
        local = json.loads(detail["detail_json"]) if detail else None
        kind, sealed = event.get("eventType"), event.get("sealed")
        if (not isinstance(local, dict) or not isinstance(sealed, dict)
                or not isinstance(kind, str) or kind not in _EVENT_TYPES or local.get("eventType") != kind
                or any(part.get("eventId") != row["intent_id"] for part in (event, sealed, local))
                or sealed.get("grantId") != row["grant_id"] or event.get("sessionReference") != row["session_ref"]):
            raise ValueError("notification_event_invalid")
        profile = _identifier(local.get("profile"), _PROFILE)
        session, turn = _identifier(local.get("sessionId")), _identifier(local.get("turnId"))
        # A scheduled alert can link to a job or chat instead of the run's own session.
        if not kind.startswith("scheduled.") and session_reference(profile, session) != row["session_ref"]:
            raise ValueError("notification_event_invalid")
        # Older v3 alerts may still carry a raw turn containing the session ID.
        # Keep the persisted row intact for the approval ownership check.
        alias = _relay_turn(turn, session)
        if event.get("turnId") not in (turn, alias):
            raise ValueError("notification_event_invalid")
        return kind, canonical_json_bytes({**event, "turnId": alias})

    def _send_row(self, row):
        now = int(self.clock())
        with self._db() as db:
            claimed = db.execute("UPDATE pending SET state='sending',next_attempt=? WHERE intent_id=? AND state='pending' AND expires>? AND EXISTS(SELECT 1 FROM grants WHERE grants.grant_id=pending.grant_id AND grants.state='active' AND grants.expires>?)", (now + 30, row["intent_id"], now, now)).rowcount
        if claimed != 1: return
        if row["path"] == "/events" and quiet_hours.is_quiet(self._quiet_window(row["grant_id"]), now):
            # Quiet Hours on that device: the alert never leaves this host and is never
            # sent later. The reply is in the chat; a question or approval waits there.
            with self._db() as db:
                db.execute("UPDATE pending SET state='quiet' WHERE intent_id=? AND state='sending'", (row["intent_id"],))
                db.execute("UPDATE approval_attention SET state='retired',reason='quiet_hours' WHERE event_id=? AND state='pending'", (row["intent_id"],))
            return
        if row["path"] == "/events":
            try:
                kind, raw = self._queued_event(row)
            except (ValueError, TypeError, RecursionError):
                # Never send an unsealed or inconsistent alert. A missing local
                # record says nothing about the phone's grant at the relay.
                with self._db() as db:
                    db.execute("UPDATE pending SET state='failed' WHERE intent_id=? AND state='sending'", (row["intent_id"],))
                    db.execute("UPDATE approval_attention SET state='retired',reason='send_failed' WHERE event_id=? AND state='pending'", (row["intent_id"],))
                return
        else:
            kind = "wake" if row["path"] == _SIGN_IN_WAKE_PATH else "liveactivity"
            raw = bytes(row["raw"])
        started = time.monotonic()
        try:
            result = self._request("POST", row["grant_id"], row["path"], raw,
                                   before_transport=(lambda: self._approval_transport_ready(row))
                                   if kind == _APPROVAL_EVENT else None)
            if result.get("status") not in ("accepted", "duplicate") or not isinstance(result.get("deliveryId"), str):
                raise ManagedNotificationError("notification_delivery_unconfirmed", 503)
        except ManagedNotificationError as error:
            host_telemetry.alert_sent(event_type=kind, relay_ms=(time.monotonic() - started) * 1000,
                                      result=error.code, attempt=row["attempts"] + 1)
            host_telemetry.error(code=error.code, stage="notification_send")
            if row["path"] == _SIGN_IN_WAKE_PATH:
                # A wake is a nicety: one refused (a service without wakes answers 404)
                # waits for the next interval and never retires the phone's alerts.
                with self._db() as db:
                    db.execute("UPDATE pending SET state='failed',attempts=attempts+1 WHERE intent_id=? AND state='sending'", (row["intent_id"],))
                return
            if _grant_gone(error):
                self.remove(row["grant_id"])
            elif row["activity_id"] and error.status in (403, 404, 410):
                # The service ended this card (its terminal update, a lease or the phone):
                # stop sending for it and keep every other alert.
                with self._db() as db:
                    db.execute("UPDATE pending SET state='failed',attempts=attempts+1 WHERE activity_id=? AND state IN ('pending','sending')", (row["activity_id"],))
                    db.execute("DELETE FROM activities WHERE activity_id=? AND grant_id=?", (row["activity_id"], row["grant_id"]))
            else:
                with self._db() as db:
                    state = "failed" if error.status in (400, 401, 410, 422) else "pending"
                    if error.status == 400 and row["activity_id"] and b'"sealed"' in bytes(row["raw"]):
                        # A notification service that does not take sealed detail: the card goes on with its status.
                        db.execute("UPDATE activities SET card_key=NULL,last_signature=NULL WHERE activity_id=?", (row["activity_id"],))
                    # A post-hook/removal racing an in-flight failed request
                    # must not resurrect the retired intent.
                    db.execute("UPDATE pending SET state=?,attempts=attempts+1,next_attempt=? WHERE intent_id=? AND state='sending'", (state, now + min(60, 2 ** min(row["attempts"] + 1, 6)), row["intent_id"]))
                    if state == "failed":
                        db.execute("UPDATE approval_attention SET state='retired',reason='send_failed' WHERE event_id=? AND state='pending'", (row["intent_id"],))
            return
        host_telemetry.alert_sent(event_type=kind, relay_ms=(time.monotonic() - started) * 1000,
                                  result=result.get("status"), attempt=row["attempts"] + 1)
        with self._db() as db:
            db.execute("UPDATE pending SET state='accepted' WHERE intent_id=? AND state='sending'", (row["intent_id"],))
            if row["activity_id"] and json.loads(bytes(row["raw"])).get("phase") in ("completed", "failed"):
                db.execute("UPDATE activities SET state='terminal_accepted' WHERE activity_id=? AND state='terminal_pending'", (row["activity_id"],))

_instances: dict[str, ManagedNotifications] = {}
_instances_lock = threading.Lock()
_SHARED_OBSERVATIONS = "_loopdy_managed_notification_observations"


def _clarify_question(args: Any) -> str:
    """What the clarify tool asks: one question, or the first of a batch."""
    if not isinstance(args, dict): return ""
    questions = args.get("questions")
    if isinstance(questions, list) and questions:
        texts = [str((item.get("question") if isinstance(item, dict) else item) or "").strip()
                 for item in questions[:64]]
        texts = [text for text in texts if text]
        if not texts: return ""
        return texts[0] if len(texts) == 1 else f"{texts[0]} (+{len(texts) - 1} more)"
    question = args.get("question")
    return question.strip() if isinstance(question, str) else ""


def _new_observations() -> dict[str, Any]:
    return {"lock": threading.RLock(), "wake": threading.Event(),
            "work": OrderedDict(), "responses": OrderedDict(), "alerted": OrderedDict(), "asked": OrderedDict(),
            "child_owners": {}, "child_goals": {},
            "loaded_profiles": set(), "approval_profiles": set(), "clarification_profiles": set(),
            "default_avatar_logged": set()}


def _shared_observations(directory: Path) -> dict[str, Any]:
    """Live hook state for ``directory``, shared by every copy of this module.

    A dashboard imports this package twice: Hermes' plugin loader as
    ``hermes_plugins.<slug>.loopdy_plugin`` (lifecycle hooks) and the dashboard
    router loader as top-level ``loopdy_plugin`` (the /notifications routes).
    Each copy has its own ``_instances``, so the router's /work read never saw
    the running turn and phones kept their Live Activity local-only. Only plain
    containers, locks and events live here; neither copy sees the other's classes.
    """
    registry = sys.modules.get(_SHARED_OBSERVATIONS)
    if registry is None:
        candidate = types.ModuleType(_SHARED_OBSERVATIONS)
        candidate.lock, candidate.directories = threading.Lock(), {}
        registry = sys.modules.setdefault(_SHARED_OBSERVATIONS, candidate)
    with registry.lock:
        return registry.directories.setdefault(os.path.realpath(directory), _new_observations())


def get_managed_notifications() -> ManagedNotifications:
    from hermes_constants import get_hermes_home
    directory = get_hermes_home() / "plugin-data" / "loopdy" / "managed-notifications"
    with _instances_lock:
        key = str(directory)
        if key not in _instances:
            _instances[key] = ManagedNotifications(directory, observations=_shared_observations(directory))
        return _instances[key]


def journal_problem() -> str | None:
    """Why the routes can't open the journal, as one fixed code, or None when they can.

    It opens the journal exactly as the routes do, under the active Hermes home of the request. Only a
    ManagedNotificationError counts: its fixed code stays until a person fixes the host. A busy or briefly
    unreadable database is not a problem to report, so the capability stays listed and the route answers as
    it does. A journal that opens stays cached; a failure is not cached, so a host owner's fix is seen at once.
    """
    try:
        get_managed_notifications()
    except ManagedNotificationError as error:
        return error.code
    except Exception:
        return None
    return None
