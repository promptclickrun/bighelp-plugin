"""Browser previews: what an agent's browser shows, in the chat that asked (docs/BROWSER_PREVIEWS.md).

Live: while a browser tool of a turn runs, the app may ask for a small picture of the page. The agent's own
process takes it, only from the tab this chat's tool last drove, and only while the app keeps asking. It is
read-only: nothing here opens, focuses, scrolls or clicks. The picture is gone when the turn ends.

Saved: ``bighelp_show_browser_result`` keeps one page's title, link, summary and (when the page looks public) a
small picture. The card goes at the end of the turn's own answer, so it stays with that message after the tab
closes.

The dashboard's routes and the agent's tools are two processes: they meet in one private SQLite file per agent.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

from . import card_objects, html_apps
from .image_drafts import _BRIDGE
from .loopdy_cards import BighelpCardError, browser_result_fallback, public_link, render_card
from .naming import TOOLSET

logger = logging.getLogger("hermes.plugins.bighelp")

CAPABILITY = "native-browser-previews-v1"
RESULT_ID = re.compile(r"r_[0-9a-f]{32}\Z")
# Hermes 1.0's one browser tool, and the ones it replaced. ``browser_vault`` fills saved logins: never a preview.
BROWSER_TOOLS = frozenset({
    "browser_exec", "browser_cdp", "browser_navigate", "browser_click", "browser_type", "browser_press",
    "browser_scroll", "browser_back", "browser_snapshot", "browser_vision", "browser_get_images"})

FRAME_SECONDS = 2.0        # between pictures while the app asks
WANTED_SECONDS = 10.0      # how long one ask keeps the pictures coming
IDLE_SECONDS = 15 * 60.0   # a turn whose browser tool went quiet
FRAME_WIDTH = 720
MAX_FRAME_BYTES = 256 * 1024
MAX_PICTURE_BYTES = 160 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
MAX_RESULTS = 300
MAX_TURN_RESULTS = 3
MAX_ITEMS = 5

# Reads only (``throwOnSideEffect``). A page with a password, a card or a code field stays text.
_LOOK = """(() => ({url: location.href, title: document.title, x: scrollX, y: scrollY, w: innerWidth, h: innerHeight,
  fields: !!document.querySelector('input[type=password],input[autocomplete^="cc-"],input[autocomplete="one-time-code"],'
    + 'input[autocomplete$="-password"],iframe[src*="stripe.com"],iframe[src*="paypal.com"],iframe[src*="adyen.com"]')}))()"""
# Where a page is about the person, not the web. Those stay text, with no link.
_PRIVATE_PATH = re.compile(
    r"(?:^|[/._?&=-])(?:account|accounts|auth|bank|banking|billing|cart|checkout|dashboard|inbox|invoice|log-?in|"
    r"mail|messages|my|oauth|order|orders|password|pay|payment|payments|portal|private|profile|receipt|session|"
    r"settings|sign-?in|sso|statement|token|wallet)(?:$|[/._?&=-])", re.I)


class PreviewError(html_apps.AppError):
    """Something the app or the agent is told, with a fixed code."""


@dataclass(frozen=True)
class Look:
    """One look at a page: what it is, and a picture when it may have one."""
    url: str
    title: str
    is_private: bool
    jpeg: bytes | None = None

    @property
    def host(self) -> str:
        return host_of(self.url)


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")[:253]
    except ValueError:
        return ""


def looks_private(url: str) -> bool:
    """Not a public web page, or one whose address says it's the person's own."""
    try:
        parts = urlsplit(url)
        if parts.username or parts.password:
            return True
        return public_link(url) is None or bool(_PRIVATE_PATH.search(f"{parts.hostname}{parts.path}?{parts.query}"))
    except ValueError:
        return True


def _title(value: Any) -> str:
    """Without the mark Hermes' browser tool puts on the tab it drives."""
    return _line(str(value or "").removeprefix("\N{HORSE FACE}"), 160)


def _line(value: Any, maximum: int) -> str:
    text = " ".join(str(value or "").split())
    return "".join(character for character in text if character.isprintable())[:maximum].strip()


# MARK: The page


class Page:
    """The tab this chat's browser tool last drove, over Hermes' own connection to it.

    ``SUPERVISOR_REGISTRY.capture`` is Hermes' seam for plugins. Its default page isn't enough: in a browser
    several chats share, that can be another chat's tab, or the person's. So a picture needs the tab Hermes
    recorded for this task, and without one there's none. That isn't enough either: Hermes 1.0's unnamed browser
    session is one for the whole computer, so two chats' tools can drive one tab (``Watcher.owns``).
    """

    def __init__(self, handle: Any, target_id: str):
        self._handle, self.target_id, self._session = handle, target_id, None

    @classmethod
    def of(cls, task_id: str) -> "Page | None":
        target_id = driven_target(task_id)
        if target_id is None:
            return None
        from browser.supervisor import SUPERVISOR_REGISTRY
        return cls(SUPERVISOR_REGISTRY.capture(task_id, timeout=3.0), target_id)

    def _call(self, method: str, params: dict[str, Any] | None = None, *, page: bool = True) -> dict[str, Any]:
        if page and self._session is None:
            reply = self._call("Target.attachToTarget", {"targetId": self.target_id, "flatten": True}, page=False)
            self._session = reply["sessionId"]
        reply = self._handle.call(method, params or {}, session_id=self._session if page else None, timeout=5.0)
        return reply.get("result") or {}

    def _read(self) -> dict[str, Any]:
        value = self._call("Runtime.evaluate", {
            "expression": _LOOK, "returnByValue": True, "throwOnSideEffect": True, "silent": True,
        }).get("result", {}).get("value")
        if not isinstance(value, dict) or not isinstance(value.get("url"), str):
            raise ValueError("unreadable page")
        return value

    def look(self, *, width: int = FRAME_WIDTH, quality: int = 50, picture: bool = True) -> Look:
        before = self._read()
        url, title = before["url"], _title(before.get("title"))
        private = bool(before.get("fields")) or looks_private(url)
        if private or not picture:
            return Look(url, title, private)
        view_width, view_height = float(before["w"]), float(before["h"])
        if not (0 < view_width <= 8192 and 0 < view_height <= 8192):
            return Look(url, title, False)
        reply = self._call("Page.captureScreenshot", {
            "format": "jpeg", "quality": quality, "clip": {
                "x": float(before["x"]), "y": float(before["y"]), "width": view_width, "height": view_height,
                "scale": min(1.0, width / view_width)}})
        jpeg = base64.b64decode(reply.get("data") or "", validate=True)
        # The page can move on while its picture is taken: the picture must be of what was checked.
        after = self._read()
        if after["url"] != url or after.get("fields"):
            return Look(after["url"], _title(after.get("title")), True)
        return Look(url, title, False, jpeg if jpeg.startswith(b"\xff\xd8\xff") else None)

    def close(self) -> None:
        if self._session is not None:
            try:
                self._call("Target.detachFromTarget", {"sessionId": self._session}, page=False)
            except Exception:  # noqa: BLE001 -- the browser, or its connection, went first
                pass
            self._session = None


def driven_target(task_id: str) -> str | None:
    """The tab Hermes recorded for this task's browser tool. Nothing when Hermes doesn't say (an older one,
    a cloud browser with no connection of its own): the preview is then text."""
    try:
        from browser.supervisor import SUPERVISOR_REGISTRY
    except ImportError:
        return None
    if not callable(getattr(SUPERVISOR_REGISTRY, "capture", None)):
        return None
    target_id = getattr(SUPERVISOR_REGISTRY.get(task_id), "_driven_target_id", None)
    return target_id if isinstance(target_id, str) and target_id else None


# MARK: The store


class PreviewStore:
    """One agent's running browser turns, and its saved results."""

    def __init__(self, directory: Path, *, now: Callable[[], float] = time.time):
        self.path = directory / "browser-previews.sqlite3"
        self._now = now
        self._lock = threading.RLock()
        directory.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(descriptor)
        with self._db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS turns(
                session_id TEXT NOT NULL, turn_id TEXT NOT NULL, touched REAL NOT NULL, wanted REAL NOT NULL DEFAULT 0,
                title TEXT NOT NULL DEFAULT '', host TEXT NOT NULL DEFAULT '', frame_id TEXT, frame BLOB,
                PRIMARY KEY(session_id, turn_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                session_id TEXT NOT NULL, call_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                PRIMARY KEY(session_id, call_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS results(
                result_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, turn_id TEXT NOT NULL, created REAL NOT NULL,
                card TEXT NOT NULL, picture BLOB, shown INTEGER NOT NULL DEFAULT 0)""")

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                # A live picture that's gone is gone from the file too.
                db.execute("PRAGMA secure_delete=ON")
                if not write:
                    yield db
                    return
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
                db.execute("COMMIT")
            finally:
                db.close()

    # Live

    def began(self, session_id: str, turn_id: str, call_id: str) -> None:
        now = self._now()
        with self._db(write=True) as db:
            # One turn of a chat runs at a time. Any other row is a turn whose end nobody saw (a restart).
            for table in ("turns", "calls"):
                db.execute(f"DELETE FROM {table} WHERE session_id=? AND turn_id<>?", (session_id, turn_id))
            db.execute("DELETE FROM turns WHERE touched<?", (now - IDLE_SECONDS,))
            db.execute("DELETE FROM calls WHERE NOT EXISTS (SELECT 1 FROM turns WHERE turns.session_id=calls.session_id "
                       "AND turns.turn_id=calls.turn_id) AND session_id<>?", (session_id,))
            db.execute("INSERT INTO turns(session_id,turn_id,touched) VALUES(?,?,?) "
                       "ON CONFLICT(session_id,turn_id) DO UPDATE SET touched=excluded.touched", (session_id, turn_id, now))
            db.execute("INSERT OR REPLACE INTO calls VALUES(?,?,?)", (session_id, call_id, turn_id))

    def ended(self, session_id: str, turn_id: str | None = None) -> None:
        with self._db(write=True) as db:
            for table in ("turns", "calls"):
                if turn_id is None:
                    db.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
                else:
                    db.execute(f"DELETE FROM {table} WHERE session_id=? AND turn_id=?", (session_id, turn_id))

    def is_wanted(self, session_id: str, turn_id: str) -> bool | None:
        """Whether the app asked lately; nothing when the turn is over."""
        with self._db() as db:
            row = db.execute("SELECT touched,wanted FROM turns WHERE session_id=? AND turn_id=?",
                             (session_id, turn_id)).fetchone()
        now = self._now()
        if row is None or now - row["touched"] > IDLE_SECONDS:
            return None
        return now - row["wanted"] <= WANTED_SECONDS

    def show(self, session_id: str, turn_id: str, look: Look | None) -> None:
        """The newest look, or none: a page that may not be shown takes the last picture away with it."""
        jpeg = look.jpeg if look and look.jpeg and len(look.jpeg) <= MAX_FRAME_BYTES else None
        with self._db(write=True) as db:
            db.execute("UPDATE turns SET title=?,host=?,frame_id=?,frame=? WHERE session_id=? AND turn_id=?",
                       ("" if look is None or look.is_private else look.title, look.host if look else "",
                        secrets.token_hex(8) if jpeg else None, jpeg, session_id, turn_id))

    def live(self, session_id: str, call_id: str, known: str | None = None) -> dict[str, Any]:
        """What the app shows for a tool call of this chat's running turn. Asking keeps the pictures coming."""
        now = self._now()
        with self._db(write=True) as db:
            row = db.execute(
                "SELECT turns.* FROM calls JOIN turns ON turns.session_id=calls.session_id AND turns.turn_id=calls.turn_id "
                "WHERE calls.session_id=? AND calls.call_id=?", (session_id, call_id)).fetchone()
            if row is None or now - row["touched"] > IDLE_SECONDS:
                return {"state": "ended"}
            stale = now - row["wanted"] > WANTED_SECONDS
            db.execute("UPDATE turns SET wanted=? WHERE session_id=? AND turn_id=?", (now, session_id, row["turn_id"]))
        answer: dict[str, Any] = {"state": "live", "title": row["title"], "host": row["host"], "frameId": None}
        # Nobody asked for a while, so nobody looked: the kept picture is of an earlier moment.
        if row["frame"] is not None and not stale:
            answer["frameId"] = row["frame_id"]
            if row["frame_id"] != known:
                answer["jpeg"] = base64.b64encode(row["frame"]).decode("ascii")
        return answer

    # Saved

    def save(self, session_id: str, turn_id: str, card: dict[str, Any], picture: bytes | None) -> None:
        with self._db(write=True) as db:
            count = db.execute("SELECT COUNT(*) FROM results WHERE session_id=? AND turn_id=?",
                               (session_id, turn_id)).fetchone()[0]
            if count >= MAX_TURN_RESULTS:
                raise PreviewError(409, "too_many_results", f"An answer shows at most {MAX_TURN_RESULTS} browser results.")
            db.execute("INSERT INTO results(result_id,session_id,turn_id,created,card,picture) VALUES(?,?,?,?,?,?)",
                       (card["result_id"], session_id, turn_id, self._now(), json.dumps(card, ensure_ascii=False), picture))
            db.execute("DELETE FROM results WHERE result_id NOT IN "
                       "(SELECT result_id FROM results ORDER BY created DESC, rowid DESC LIMIT ?)", (MAX_RESULTS,))

    def take(self, session_id: str, turn_id: str) -> list[dict[str, Any]]:
        """This turn's results that no answer shows yet, once."""
        with self._db(write=True) as db:
            rows = db.execute("SELECT result_id,card FROM results WHERE session_id=? AND turn_id=? AND shown=0 "
                              "ORDER BY created, rowid", (session_id, turn_id)).fetchall()
            db.executemany("UPDATE results SET shown=1 WHERE result_id=?", [(row["result_id"],) for row in rows])
        return [json.loads(row["card"]) for row in rows]

    def picture(self, result_id: str) -> bytes:
        with self._db() as db:
            row = db.execute("SELECT picture FROM results WHERE result_id=?", (result_id,)).fetchone()
        if row is None or row["picture"] is None:
            raise PreviewError(404, "result_not_found", "That picture isn't available.")
        return row["picture"]


_stores: dict[str, PreviewStore] = {}
_stores_lock = threading.Lock()


def store_for_home(home: Path) -> PreviewStore:
    directory = (home / "plugin-data" / "loopdy").resolve()
    with _stores_lock:
        store = _stores.get(str(directory))
        if store is None:
            store = _stores[str(directory)] = PreviewStore(directory)
        return store


def available() -> bool:
    return html_apps.available()


# MARK: Watching a turn


class Watcher:
    """Follows the browser tools of the turns in this process, and takes pictures while the app asks."""

    def __init__(self, *, page: Callable[[str], Page | None] = Page.of,
                 target: Callable[[str], str | None] = driven_target, seconds: float = FRAME_SECONDS):
        self._page, self._target, self._seconds = page, target, seconds
        self._lock = threading.Lock()
        self._turns: dict[str, tuple[str, str]] = {}     # chat -> its running turn and task
        self._drivers: dict[str, str] = {}               # tab -> the chat whose tool drove it last
        self._threads: dict[tuple[str, str], threading.Event] = {}

    def turn(self, session_id: str) -> tuple[str, str] | None:
        with self._lock:
            return self._turns.get(session_id)

    def owns(self, session_id: str, target_id: str | None) -> bool:
        """Chats on one browser can drive the same tab: only the one that drove it last sees it."""
        with self._lock:
            return target_id is not None and self._drivers.get(target_id) == session_id

    def tool_began(self, **payload: Any) -> None:
        ids = _ids(payload)
        if ids is None:
            return
        session_id, turn_id, task_id, call_id = ids
        with self._lock:
            self._turns[session_id] = (turn_id, task_id)
            while len(self._turns) > 512:
                self._turns.pop(next(iter(self._turns)))
        if payload.get("tool_name") not in BROWSER_TOOLS or not call_id:
            return
        self._drove(session_id, task_id)
        store = store_for_home(html_apps.current_home())
        store.began(session_id, turn_id, call_id)
        key = (session_id, turn_id)
        with self._lock:
            if key in self._threads:
                return
            stop = self._threads[key] = threading.Event()
        threading.Thread(target=self._watch, args=(store, session_id, turn_id, task_id, stop),
                         name="bighelp-browser-preview", daemon=True).start()

    def tool_ended(self, **payload: Any) -> None:
        ids = _ids(payload)
        if ids is not None and payload.get("tool_name") in BROWSER_TOOLS:
            self._drove(ids[0], ids[2])

    def _drove(self, session_id: str, task_id: str) -> None:
        if (target_id := self._target(task_id)) is not None:
            with self._lock:
                self._drivers.pop(target_id, None)
                self._drivers[target_id] = session_id
                while len(self._drivers) > 512:
                    self._drivers.pop(next(iter(self._drivers)))

    def turn_ended(self, **payload: Any) -> None:
        session_id, turn_id = payload.get("session_id"), payload.get("turn_id")
        if not isinstance(session_id, str) or not session_id:
            return
        with self._lock:
            running = self._turns.get(session_id)
            turn_id = turn_id if isinstance(turn_id, str) and turn_id else running[0] if running else None
            if running and running[0] == turn_id:
                self._turns.pop(session_id, None)
            stop = self._threads.pop((session_id, turn_id or ""), None)
        if stop is not None:
            stop.set()
            store_for_home(html_apps.current_home()).ended(session_id, turn_id)

    def close(self) -> None:
        with self._lock:
            stops = list(self._threads.values())
            self._threads.clear()
            self._turns.clear()
        for stop in stops:
            stop.set()

    def _watch(self, store: PreviewStore, session_id: str, turn_id: str, task_id: str, stop: threading.Event) -> None:
        page: Page | None = None
        try:
            while not stop.is_set():
                wanted = store.is_wanted(session_id, turn_id)
                if wanted is None:
                    break
                if wanted:
                    look = None
                    try:
                        target_id = self._target(task_id)
                        if page is not None and page.target_id != target_id:
                            page.close()
                            page = None
                        if self.owns(session_id, target_id):
                            page = page or self._page(task_id)
                            look = page.look() if page else None
                            # Another chat may have taken the tab while its picture was taken.
                            if not self.owns(session_id, target_id):
                                look = None
                    except Exception as error:  # noqa: BLE001 -- a closed tab, a reconnect: text until the next look
                        logger.debug("Bighelp browser preview skipped: %s", type(error).__name__)
                        if page is not None:
                            page.close()
                        page = None
                    if not stop.is_set():
                        store.show(session_id, turn_id, look)
                stop.wait(self._seconds)
        except sqlite3.Error as error:
            logger.warning("Bighelp browser preview stopped: %s", type(error).__name__)
        finally:
            if page is not None:
                page.close()
            with self._lock:
                self._threads.pop((session_id, turn_id), None)


def _ids(payload: dict[str, Any]) -> tuple[str, str, str, str] | None:
    session_id, turn_id, task_id, call_id = (
        payload.get(key) if isinstance(payload.get(key), str) else ""
        for key in ("session_id", "turn_id", "task_id", "tool_call_id"))
    if html_apps.SESSION_ID.fullmatch(session_id) is None or not turn_id or len(turn_id) > 512 or not task_id:
        return None
    return session_id, turn_id, task_id, call_id if len(call_id) <= 512 else ""


WATCHER = Watcher()


# MARK: The tool


def _text(args: dict[str, Any], key: str, maximum: int, *, required: bool = False) -> str | None:
    value = args.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not (text := _line(value, maximum + 1)) or len(text) > maximum:
        raise PreviewError(400, "invalid_arguments", f"{key} is 1 to {maximum} characters of plain text.")
    return text


def _items(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ITEMS:
        raise PreviewError(400, "invalid_arguments", f"items is a list of 1 to {MAX_ITEMS} results.")
    rows = []
    for item in value:
        if not isinstance(item, dict) or set(item) - {"title", "url", "detail"}:
            raise PreviewError(400, "invalid_arguments", "Each item has a title and a url, and optionally a detail.")
        row = {"title": _text(item, "title", 160, required=True), "url": public_link(item.get("url"))}
        if row["url"] is None:
            raise PreviewError(400, "invalid_arguments", "Each item's url is a public https page.")
        if detail := _text(item, "detail", 120):
            row["detail"] = detail
        rows.append(row)
    return rows


def show_result(args: Any, context: dict[str, Any], *, now: Callable[[], datetime],
                watcher: Watcher | None = None) -> dict[str, Any]:
    watcher = watcher or WATCHER
    if not isinstance(args, dict) or set(args) - {"title", "summary", "url", "picture", "items"}:
        raise PreviewError(400, "invalid_arguments", "Arguments are title, and optionally summary, url, picture and items.")
    session_id = html_apps._session(context)
    if card_objects.BROWSER_RESULT not in html_apps._declared(session_id):
        raise PreviewError(409, "previews_unavailable", "This chat's Bighelp app can't show browser results. Answer in text.")
    title = _text(args, "title", 120, required=True)
    summary, items = _text(args, "summary", 280), _items(args.get("items"))
    wants_picture = args.get("picture", True)
    if not isinstance(wants_picture, bool):
        raise PreviewError(400, "invalid_arguments", "picture is true or false.")
    running = watcher.turn(session_id)
    if running is None:
        raise PreviewError(409, "previews_unavailable", "Call this in the turn that used the browser.")
    turn_id, task_id = running
    look = _saved_look(watcher, session_id, task_id, wants_picture)
    given = args.get("url")
    link = public_link(given) if given is not None else None
    if given is not None and link is None:
        raise PreviewError(400, "invalid_arguments", "url is a public https page.")
    if link is None and look is not None and not look.is_private:
        link = public_link(look.url)
    if link is not None and looks_private(link):
        link = None
    # A picture only of the page the card opens.
    picture = look.jpeg if look and look.jpeg and link and public_link(look.url) == link else None
    if picture is not None and len(picture) > MAX_PICTURE_BYTES:
        picture = None
    host = host_of(link) if link else (look.host if look else "")
    if not host and not items:
        raise PreviewError(409, "no_page", "The browser has no page to keep. Give url, or answer in text.")
    result: dict[str, Any] = {"result_id": "r_" + secrets.token_hex(16), "title": title, "host": host,
                              "saved_at": now().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "picture": picture is not None}
    for key, value in (("url", link), ("summary", summary), ("items", items)):
        if value:
            result[key] = value
    build_card(result, now=now())  # refuse here, where the agent can fix it
    store_for_home(html_apps.current_home()).save(session_id, turn_id, result, picture)
    return {"success": True, "result_id": result["result_id"], "picture": picture is not None,
            "note": "Bighelp adds this result under your answer to this message. Don't write a card for it. "
                    "Still say what you found, with any prices and caveats, in the answer itself."}


def _saved_look(watcher: Watcher, session_id: str, task_id: str, picture: bool) -> Look | None:
    try:
        if not watcher.owns(session_id, driven_target(task_id)):
            return None
        page = Page.of(task_id)
        if page is None:
            return None
        try:
            look = page.look(width=640, quality=60, picture=picture)
        finally:
            page.close()
        return look if watcher.owns(session_id, page.target_id) else None
    except Exception as error:  # noqa: BLE001 -- the tab is closed: the result is text
        logger.debug("Bighelp browser result has no page: %s", type(error).__name__)
        return None


def build_card(result: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """An ordinary text card for older readers, with the result beside its text for the ones that draw it."""
    return render_card({
        "schema": "loopdy.card", "version": 1, "title": result["title"][:120], "spoken_summary": result["title"][:120],
        "data_sources": [], "root": "browser_result",
        "elements": {"browser_result": {
            "type": "text", "children": [], "props": {"value": {"literal": browser_result_fallback(result)}},
            "browser_result": result}},
    }, now=now, allow_apps=True)


def reply_cards(*, response_text: Any = None, session_id: Any = None, turn_id: Any = None, **payload: Any) -> str | None:
    """The turn's answer with its cards after it. Hermes takes the first plugin's rewrite, so shopping rows and
    browser results share this one. The answer's own words never change."""
    text = html_apps.shopping_reply(response_text=response_text, session_id=session_id, turn_id=turn_id, **payload)
    if not all(isinstance(value, str) and value for value in (response_text, session_id, turn_id)):
        return text
    try:
        cards = store_for_home(html_apps.current_home()).take(session_id, turn_id)
        if not cards:
            return text
        from .generative_ui import rendered_card_delivery
        now = datetime.now(timezone.utc)
        parts = [rendered_card_delivery(build_card(card, now=now))["display_markdown"] for card in cards]
        return "\n\n".join([text or response_text, *parts])
    except (BighelpCardError, OSError, sqlite3.Error, ValueError) as error:
        logger.warning("Bighelp browser results skipped: %s", type(error).__name__)
        return text


TOOL = "bighelp_show_browser_result"
DESCRIPTION = (
    "Keep what you found in the browser as a card under your answer in this Bighelp chat: call it once per result, "
    "while the page is open and before your final answer. It saves the page your browser shows now (its link, and a "
    "small picture when the page is public), and stays with your message after the tab closes. title and summary are "
    "in the person's language. items: up to 5 results to compare (places, hotels, pages), each with its own link and "
    "a short detail such as a price or a rating. url: only when the result isn't the page that's open. "
    "picture: false for anything personal. A page with a login or payment form is kept as text. "
    "Your answer still says what you found."
    + _BRIDGE
)


def parameters() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["title"], "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "summary": {"type": "string", "minLength": 1, "maxLength": 280},
        "url": {"type": "string", "pattern": "^https://", "maxLength": 2048},
        "picture": {"type": "boolean", "description": "Keep a picture of the page (default true)."},
        "items": {"type": "array", "minItems": 1, "maxItems": MAX_ITEMS, "items": {
            "type": "object", "additionalProperties": False, "required": ["title", "url"], "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 160},
                "url": {"type": "string", "pattern": "^https://", "maxLength": 2048},
                "detail": {"type": "string", "minLength": 1, "maxLength": 120}}}}}}


def _handle(args: Any = None, **context: Any) -> str:
    try:
        return html_apps._json(show_result(args, context, now=lambda: datetime.now(timezone.utc)))
    except html_apps._ToolError as error:
        return html_apps._json({"success": False, "error": "previews_unavailable", "message": error.message})
    except (PreviewError, BighelpCardError) as error:
        return html_apps._json({"success": False, "error": error.code, "message": str(error)})
    except (OSError, sqlite3.Error) as error:
        logger.warning("Bighelp browser result failed: %s", type(error).__name__)
        return html_apps._json({"success": False, "error": "previews_unavailable",
                                "message": "Browser results aren't available on this computer right now."})


def _observer(callback: Callable[..., None]) -> Callable[..., None]:
    """Never the tool's or the turn's business: an error here is a fixed line in the log."""
    def observe(*_args: Any, **payload: Any) -> None:
        try:
            callback(**payload)
        except Exception as error:  # noqa: BLE001
            logger.warning("Bighelp browser preview unavailable: %s", type(error).__name__)
        return None
    return observe


def register(ctx: Any) -> None:
    """The saved result needs the answer's rewrite hook, and both need to see a tool start with its chat and turn."""
    try:
        from hermes_cli.plugins import VALID_HOOKS as hooks
    except ImportError:
        hooks = ()
    middleware = getattr(ctx, "register_middleware", None)
    rewrites = "transform_llm_output" in hooks
    if callable(middleware):
        middleware("tool_request", _observer(WATCHER.tool_began))
        ctx.register_hook("post_tool_call", _observer(WATCHER.tool_ended))
        for hook in ("post_llm_call", "on_session_end"):
            ctx.register_hook(hook, _observer(WATCHER.turn_ended))
        on_unload = getattr(ctx, "on_unload", None)
        if callable(on_unload):
            on_unload(WATCHER.close)
        if rewrites:
            ctx.register_tool(name=TOOL, toolset=TOOLSET, handler=_handle, emoji="🔖",
                              schema={"name": TOOL, "description": DESCRIPTION, "parameters": parameters()})
    if rewrites:
        ctx.register_hook("transform_llm_output", reply_cards)
