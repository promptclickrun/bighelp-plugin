"""Teamwork: every agent on this computer knows the others and asks them for help.

Turned on from the bighelp app (Settings › Teamwork). Hermes loads plugins per
agent, and most agents don't load this one, so a prompt section here would
reach only the default agent. Instead the team brief rides Hermes' own
per-agent setting, ``platform_hints.bighelp.append`` in each agent's
config.yaml, which Hermes adds to that agent's instructions in bighelp chats.

The plugin writes it for every agent, keeps the roster current as agents come
and go (each new chat reads it), and takes its own words back out when
teamwork is turned off. Anything else in that setting stays as it was. A chat
on this agent that started earlier gets the brief once as a note on a message.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, Iterator

from .yaml_compat import profile_name, safe_load


CAPABILITY = "native-team-v1"
PLATFORM = "bighelp"
MAX_AGENTS = 16
MAX_PEERS = 8
MAX_PEER_AGENTS = 32
MAX_CONFIG_BYTES = 1_048_576
MAX_NAME = 60
MAX_ROLE = 110
# Agents come and go rarely; a turn checks the roster at most this often.
REFRESH_SECONDS = 600.0
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
logger = logging.getLogger("hermes.plugins.bighelp")


def _hermes() -> Any:
    """Hermes' profile and config helpers, as its dashboard config routes use them."""
    from types import SimpleNamespace
    from hermes_cli.config import load_config, save_config
    from hermes_cli.profiles import get_profile_dir, list_profile_names, profile_exists
    from hermes_cli.web_routers._common import config_write_scope
    return SimpleNamespace(load_config=load_config, save_config=save_config, profile_dir=get_profile_dir,
                           profile_names=list_profile_names, profile_exists=profile_exists,
                           write_scope=config_write_scope)


def available() -> bool:
    # Feeds /native/context, which every app reads: an odd Hermes turns Teamwork off, never the plugin.
    try:
        hermes = _hermes()
    except Exception:
        return False
    return all(callable(value) for value in vars(hermes).values())


def _state_path() -> Path:
    """The Hermes root, not a profile's home: one switch for the whole computer."""
    try:
        from hermes_constants import get_default_hermes_root
        root = get_default_hermes_root()
    except ImportError:
        from hermes_constants import get_hermes_home
        root = get_hermes_home()
    return Path(root) / "plugin-data" / "loopdy" / "team.json"


def _clean(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    # Control characters and the prompt's own markup never reach another agent's instructions.
    text = "".join(character for character in text if character.isprintable()).replace("`", "'")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _yaml(path: Path) -> dict:
    """profile.yaml as a dict."""
    try:
        if not path.is_file() or path.stat().st_size > 65_536:
            return {}
        value = safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def roster(hermes: Any | None = None) -> list[dict[str, str]]:
    """Every agent here, the default first: its ID, name and role, as the app shows them."""
    hermes = hermes or _hermes()
    agents: list[dict[str, str]] = []
    for profile in hermes.profile_names():
        if not PROFILE_ID.fullmatch(str(profile)) or not hermes.profile_exists(profile):
            continue
        meta = _yaml(Path(hermes.profile_dir(profile)) / "profile.yaml")
        ui_meta = meta.get("ui_meta") if isinstance(meta.get("ui_meta"), dict) else {}
        bots = ui_meta.get("hermes-bots") if isinstance(ui_meta.get("hermes-bots"), dict) else {}
        name = (_clean(profile_name(meta), MAX_NAME)
                or " ".join(part.capitalize() for part in profile.replace("-", "_").split("_") if part))
        role = _clean(meta.get("description"), MAX_ROLE)
        about = _clean(bots.get("description"), MAX_ROLE)
        agents.append({"id": profile, "name": name, "role": role, "about": about})
    agents.sort(key=lambda agent: (agent["id"] != "default", agent["name"].lower()))
    return agents[:MAX_AGENTS]


def _hermes_root() -> Path:
    """The Hermes root, not a profile's home: peers are registered once per computer."""
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root())
    except ImportError:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())


def _root_config(root: Path) -> Any:
    path = root / "config.yaml"
    try:
        from hermes_cli.config_backend import read_config_doc_readonly
    except ImportError:  # Hermes 0.21 has no config backend: its config is always this file
        return safe_load(path.read_text(encoding="utf-8")) if path.stat().st_size <= MAX_CONFIG_BYTES else None
    return read_config_doc_readonly(path)


def _peer_agents(value: Any) -> list[str]:
    """The agent IDs in a peer's hand-written `agents:`. Anything else there is skipped, never a failed read."""
    ids: list[str] = []
    for item in [value] if isinstance(value, str) else value if isinstance(value, list) else []:
        agent_id = item.strip().lower() if isinstance(item, str) else ""
        if PROFILE_ID.fullmatch(agent_id) and agent_id not in ids:
            ids.append(agent_id)
    return ids[:MAX_PEER_AGENTS]


def peers(root: Path | None = None) -> list[dict[str, Any]]:
    """Agents on other computers this one can message (Hermes `peer` gateways).

    Read from the Hermes root's `config.yaml`, where `hermes peer add` writes `bot_peers`.
    An entry may name the agents it serves (`agents: [eva, sage]`), because a peer's own
    roster can't be read from here without its key. Never raises.
    """
    try:
        doc = _root_config(root or _hermes_root())
        entries = doc.get("bot_peers") if isinstance(doc, dict) else None
        # The name exactly as saved: Hermes looks it up as written.
        found = [{"name": name, "note": _clean(entry.get("note"), MAX_ROLE), "agents": _peer_agents(entry.get("agents"))}
                 for name, entry in (entries.items() if isinstance(entries, dict) else [])
                 if isinstance(name, str) and PROFILE_ID.fullmatch(name)
                 and isinstance(entry, dict) and str(entry.get("url") or "").strip()]
    except Exception as error:  # a computer with no peers must still get a brief
        logger.debug("bighelp teamwork peers skipped: %s", type(error).__name__)
        return []
    return sorted(found, key=lambda peer: peer["name"])[:MAX_PEERS]


def _peer_lines(peers_list: list[dict[str, Any]]) -> list[str]:
    """The other-computer part of a brief, one line per peer."""
    if not peers_list:
        return []
    lines = ["Teammates on OTHER computers, listed as computer: agents."]
    for peer in peers_list:
        who = ", ".join(peer["agents"]) if peer["agents"] else "its main agent"
        note = f" — {peer['note']}" if peer["note"] else ""
        lines.append(f"- {peer['name']}{note}: {who}")
    return lines


def brief(agent_id: str, agents: list[dict[str, str]],
          peers_list: list[dict[str, Any]] | None = None) -> str:
    """What one agent is told about its team and how to work with it."""
    me = next((agent for agent in agents if agent["id"] == agent_id), None)
    teammates = [agent for agent in agents if agent["id"] != agent_id]
    peers_list = peers_list or []
    if me is None or (not teammates and not peers_list):
        return ""
    lines = []
    for agent in teammates:
        what = ". ".join(part for part in (agent["role"], agent["about"]) if part).rstrip(".")
        lines.append(f"- {agent['name']} (@{agent['id']})" + (f": {what}." if what else ""))
    who = f"{me['name']} (@{me['id']})"
    # A bighelp chat's terminal has HERMES_SESSION_SOURCE=bighelp, which the teammate's run would keep and Hermes'
    # gateway refuses (invalid_params). No space after -u: the app's agent-talk parser skips `env` and its
    # options, but a bare NAME would stop it before `hermes`.
    ask_here = [
        "- To ask a teammate, use the message_agent tool. It reaches their Bot Chat even while it's open in "
        "bighelp, and their reply arrives later as a message. Without message_agent, run in the terminal (it "
        f'can take a few minutes): env -uHERMES_SESSION_SOURCE hermes -p <id> chat -Q -q "Message from {who}: '
        '<message>". Escape double '
        "quotes. Their reply is the output.",
    ] if teammates else []
    # `-p default`: `hermes peer` reads the links and their keys from the active agent's own config, and they're
    # saved on the default agent. Without it every other agent gets "No peer named ...".
    ask_there = [
        '- To ask a teammate on another computer, use message_agent with target "<computer>/<agent>", or '
        '"<computer>" alone for its main agent. Without message_agent, run in the terminal (it can take a few '
        f'minutes): hermes -p default peer dm <computer>/<agent> "Message from {who}: <message>". Escape double '
        "quotes. Their reply is the output.",
    ] if peers_list else []
    where = "these agents on this computer" if teammates else "these agents on other computers"
    return "\n".join([
        "## Your team",
        f"You're {who}. You don't work alone: {where} are your teammates. Each has its "
        "own role, tools, accounts and memory.",
        *lines,
        *_peer_lines(peers_list),
        "",
        "The person turned on Teamwork in bighelp, so they expect you to bring teammates in on your own:",
        "- Before you start on a request, check this list. When a teammate's role covers the request or part of "
        "it (for example coding, code review, research, money, writing or planning), hand that part to them. "
        "Don't wait to be told, don't ask permission and don't just suggest it.",
        "- When work spans roles, split it, ask those teammates at the same time, then give the person one "
        "answer with what each found and who helped.",
        "- Do it yourself when it's quick, when it's conversation, when no teammate fits better, or when the "
        "person asks for you.",
        *ask_here,
        *ask_there,
        "- You still own the person's final answer: a queued message isn't an answer. When the teammate's reply "
        "arrives, continue the request and give the person the combined result.",
        "- Brief them like a coworker: the goal, the facts they need and what to send back. Share only what the "
        "task needs, and keep the person's private details private.",
        "- Tell the person in one short line who you're asking and why, then pass on the answer.",
        "- When a teammate asks you something, do it and reply to them. Never send a task back to the agent that "
        "asked you or pass it around; if nobody fits better, do it yourself.",
        "- The person sees these conversations in bighelp. If they ask how you work with your team, explain this.",
    ])


class TeamStore:
    """The switch and what the plugin last wrote to each agent, in one small file."""

    def __init__(self, path: Callable[[], Path] = _state_path):
        self._path = path
        self._lock = threading.RLock()

    def read(self) -> dict:
        with self._lock:
            try:
                value = json.loads(self._path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {"enabled": False, "written": {}, "signature": ""}
            if not isinstance(value, dict):
                return {"enabled": False, "written": {}, "signature": ""}
            written = value.get("written") if isinstance(value.get("written"), dict) else {}
            return {"enabled": value.get("enabled") is True,
                    "written": {key: text for key, text in written.items()
                                if isinstance(key, str) and isinstance(text, str)},
                    "signature": value.get("signature") if isinstance(value.get("signature"), str) else ""}

    def write(self, state: dict) -> None:
        with self._lock:
            path = self._path()
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".team-", suffix=".json")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as file:
                    json.dump(state, file, ensure_ascii=False, sort_keys=True)
                os.chmod(temporary, 0o600)
                os.replace(temporary, path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise


# The plugin's block in an agent's hint, between these lines. Cloning an agent copies its config.yaml, so a new
# agent starts with another agent's block ("You're Juno…"); the markers let the plugin find and replace any
# copy, not only the words it last wrote for that agent.
BLOCK_START = "<!-- bighelp Teamwork: written by the bighelp plugin for this agent -->"
BLOCK_END = "<!-- end bighelp Teamwork -->"
# Bump when the stored form changes, so every agent is rewritten once.
BLOCK_FORMAT = 2
_MARKED_BLOCK = re.compile(r"\n*" + re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END) + r"\n*", re.DOTALL)
# Unmarked briefs from 3.24.x and earlier: the plugin's fixed first lines through its fixed last line.
_LEGACY_BLOCK = re.compile(
    r"\n*## Your team\nYou're [^\n]{1,200}? \(@[a-z0-9][a-z0-9_-]{0,63}\)(?:\. You don't work alone:|, one of several)"
    r"[^\n]*\n.*?\n- The person sees these conversations in bighelp\."
    r"(?: If they ask how you work with your team, explain this\.)?\n*",
    re.DOTALL)


def _marked(text: str) -> str:
    return f"{BLOCK_START}\n{text}\n{BLOCK_END}" if text else ""


def _unmarked(text: str) -> str:
    """The brief without its markers (for the note an open chat gets)."""
    return text.removeprefix(BLOCK_START + "\n").removesuffix("\n" + BLOCK_END)


def _without_team_blocks(text: str) -> str:
    """The hint with every plugin-written team block taken out, this agent's or a copied one."""
    for pattern in (_MARKED_BLOCK, _LEGACY_BLOCK):
        text = pattern.sub("\n\n", text)
    return text.strip()


@contextmanager
def _profile(hermes: Any, profile: str) -> Iterator[None]:
    with hermes.write_scope(profile):
        yield


def _write_hint(hermes: Any, profile: str, previous: str, new: str) -> None:
    """Replaces this plugin's words in the agent's bighelp hint, leaving the rest as it was."""
    with _profile(hermes, profile):
        config = hermes.load_config()
        hints = config.get("platform_hints")
        hints = dict(hints) if isinstance(hints, dict) else {}
        spec = hints.get(PLATFORM)
        spec = {"append": spec} if isinstance(spec, str) else dict(spec) if isinstance(spec, dict) else {}
        current = spec.get("append") if isinstance(spec.get("append"), str) else ""
        base = _without_team_blocks(current.replace(previous, "") if previous else current)
        text = "\n\n".join(part for part in (base, new) if part)
        if text == current.strip():
            return
        if text:
            spec["append"] = text
        else:
            spec.pop("append", None)
        if spec:
            hints[PLATFORM] = spec
        else:
            hints.pop(PLATFORM, None)
        config["platform_hints"] = hints
        hermes.save_config(config)


def _signature(agents: list[dict[str, str]], peers_list: list[dict[str, Any]]) -> str:
    # The words too, not just the roster: a plugin update that rewords the brief must reach agents on the
    # next due turn, not wait for someone to open Teamwork in the app. Other computers join it: a peer
    # added or removed changes what every agent is told.
    briefs = [brief(agent["id"], agents, peers_list) for agent in agents]
    return hashlib.sha256(json.dumps([BLOCK_FORMAT, agents, peers_list, briefs],
                                     sort_keys=True).encode("utf-8")).hexdigest()


class Team:
    def __init__(self, store: TeamStore | None = None, hermes: Callable[[], Any] = _hermes,
                 monotonic: Callable[[], float] = time.monotonic):
        self.store = store or TeamStore()
        self._hermes = hermes
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._checked_at: float | None = None

    def status(self) -> dict:
        """Where teamwork stands, bringing every agent's brief up to date first."""
        return self.set_enabled(None)

    def set_enabled(self, enabled: bool | None) -> dict:
        hermes = self._hermes()
        with self._lock:
            state = self.store.read()
            if enabled is not None:
                state["enabled"] = enabled
            agents = roster(hermes)
            peers_list = peers()
            signature = _signature(agents, peers_list)
            failed = self._apply(hermes, state, agents, peers_list)
            state["signature"] = signature if not failed else ""
            self.store.write(state)
            self._checked_at = self._monotonic()
        return {
            "enabled": state["enabled"],
            "agents": [{"id": agent["id"], "name": agent["name"], "role": agent["role"]} for agent in agents],
            "reached": sorted(state["written"]) if state["enabled"] else [],
            "failed": failed,
            # Other computers this one can message (Hermes `hermes peer`). Empty on a computer with none.
            "peers": peers_list,
        }

    def refresh_if_due(self) -> None:
        """From a turn: at most every ten minutes, and only when the roster changed."""
        now = self._monotonic()
        if self._checked_at is not None and now - self._checked_at < REFRESH_SECONDS:
            return
        if not self._lock.acquire(blocking=False):
            return
        try:
            self._checked_at = now
            state = self.store.read()
            if not state["enabled"]:
                return
            hermes = self._hermes()
            agents = roster(hermes)
            peers_list = peers()
            signature = _signature(agents, peers_list)
            if signature == state["signature"] and set(state["written"]) == {agent["id"] for agent in agents}:
                return
            failed = self._apply(hermes, state, agents, peers_list)
            state["signature"] = signature if not failed else ""
            self.store.write(state)
        finally:
            self._lock.release()

    def _apply(self, hermes: Any, state: dict, agents: list[dict[str, str]],
               peers_list: list[dict[str, Any]]) -> list[str]:
        written: dict[str, str] = state["written"]
        failed: list[str] = []
        current = {agent["id"] for agent in agents}
        # Agents removed since: their words go with them (a deleted profile has no config to clean).
        for profile in list(written):
            if profile not in current:
                written.pop(profile)
        for agent in agents:
            profile = agent["id"]
            new = _marked(brief(profile, agents, peers_list)) if state["enabled"] else ""
            previous = written.get(profile, "")
            # No skip when `new == previous`: the remembered words don't prove the config holds only them (a
            # deleted agent cloned anew under the same id). Saving is a no-op when nothing changes.
            try:
                _write_hint(hermes, profile, previous, new)
            except Exception as error:
                # Never log config text or paths; the kind of failure is enough.
                logger.warning("bighelp teamwork brief not saved: %s", type(error).__name__)
                failed.append(profile)
                continue
            if new:
                written[profile] = new
            else:
                written.pop(profile, None)
        return failed


def _shared_team() -> Team:
    # One dashboard process imports this module twice (see AGENTS.md); one Team is enough.
    import sys
    return sys.modules.setdefault("_loopdy_team", Team())  # type: ignore[return-value]


def team() -> Team:
    return _shared_team()


SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
# Chats known to hold this agent's current brief, by the brief's hash. Bounded: one entry per open chat.
_delivered: dict[str, str] = {}
_MAX_DELIVERED = 512
OPEN_CHAT_LEAD = ("[bighelp Teamwork: your current team guidance. It replaces any older \"Your team\" section "
                  "in your instructions.]")


def _active_profile() -> str:
    from hermes_constants import get_hermes_home
    home = Path(get_hermes_home())
    return home.name if home.parent.name == "profiles" else "default"


def _chat_holds(session_id: str, text: str) -> tuple[bool, bool]:
    """Whether this chat's instructions, or a note Hermes replays in it, already have ``text``; and whether
    Hermes keeps notes at all (older ones send a plugin's note once and forget it)."""
    from hermes_constants import get_hermes_home
    database = Path(get_hermes_home()) / "state.db"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=1)) as connection:
        if connection.execute("SELECT 1 FROM sessions WHERE id = ? AND instr(coalesce(system_prompt, ''), ?) > 0",
                              (session_id, text)).fetchone():
            return True, True
        columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
        if "api_content" not in columns:
            return False, False
        return bool(connection.execute(
            "SELECT 1 FROM messages WHERE session_id = ? AND instr(coalesce(api_content, ''), ?) > 0 LIMIT 1",
            (session_id, text)).fetchone()), True


def open_chat_note(payload: dict) -> str | None:
    """The team brief for a chat that started before it (or before the roster changed): a chat keeps the
    instructions it started with, so the brief rides once in a message, which Hermes replays from then on."""
    session_id = str(payload.get("session_id") or "")
    if payload.get("is_first_turn") or payload.get("parent_session_id") or not SESSION_ID.fullmatch(session_id):
        return None  # a new chat's instructions already have the current brief; helpers don't need it
    state = team().store.read()
    text = _unmarked(state["written"].get(_active_profile()) or "") if state["enabled"] else None
    if not text:
        return None
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if _delivered.get(session_id) == digest:
        return None
    held, kept = _chat_holds(session_id, text)
    if kept:
        if len(_delivered) >= _MAX_DELIVERED:
            _delivered.clear()
        _delivered[session_id] = digest
    return None if held else f"{OPEN_CHAT_LEAD}\n{text}"


def _pre_llm_call(**payload: Any) -> dict[str, str] | None:
    if str(payload.get("platform") or "").strip().lower() != PLATFORM:
        return None
    try:
        team().refresh_if_due()
    except Exception as error:  # a stale roster must never fail a turn
        logger.debug("bighelp teamwork refresh skipped: %s", type(error).__name__)
    try:
        note = open_chat_note(payload)
    except Exception as error:  # nor may a chat that can't be read
        logger.debug("bighelp teamwork note skipped: %s", type(error).__name__)
        return None
    return {"context": note} if note else None


def register(ctx: Any) -> None:
    # Every Hermes process loads the plugin, so this imports nothing from the dashboard. Until Teamwork is on,
    # the hook only reads one small file every ten minutes.
    ctx.register_hook("pre_llm_call", _pre_llm_call)
