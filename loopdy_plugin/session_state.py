"""Session storage for the legacy entry point, including hosts before the storage interface.

Use the documented persistence repositories when present. An error opening one must
never retry with another backend or another profile. This is not the SDK SessionReader.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
import inspect
from pathlib import Path
from typing import Any


class SessionStateNotFound(ValueError):
    """The profile has no Hermes session store."""


def open_profile_store(profile: str, callback: Any, *, read_only: bool = True) -> Any:
    """Use public profile resolution and a separately owned read-only store."""
    from hermes_cli.profiles import get_profile_dir, profile_exists, validate_profile_name
    validate_profile_name(profile)
    if not read_only or not profile_exists(profile):
        raise LookupError("Profile unavailable")
    path = get_profile_dir(profile) / "state.db"
    if not path.is_file():
        raise SessionStateNotFound("Profile session store is unavailable")
    with session_reader(path) as db:
        return callback(db)


def persistence():
    try:
        import persistence_assembly
    except ModuleNotFoundError as error:
        if error.name != "persistence_assembly":
            raise
        return None
    return persistence_assembly


def supports_chat_lookup() -> bool:
    host = persistence()
    if host is not None:
        return callable(getattr(host, "open_persistence_reader", None))
    from hermes_state import SessionDB
    return ("read_only" in inspect.signature(SessionDB).parameters
            and all(callable(getattr(SessionDB, name, None)) for name in
                    ("get_session", "get_session_by_title", "get_compression_tip", "close")))


class ChatReader:
    def __init__(self, store):
        self.store = store

    def get_session(self, session_id):
        row = self.store.sessions.get(session_id)
        return row.as_session_row() if row is not None else None

    def get_session_by_title(self, title):
        row = self.store.sessions.get_by_title(title)
        return row.as_session_row() if row is not None else None

    def get_compression_tip(self, session_id):
        return self.store.lineage.tip(session_id)

    def creation_request(self, session_id):
        return self.store.bindings.receipt(session_id).request_id


@contextmanager
def session_reader(path: Path):
    host = persistence()
    if host is None:
        from hermes_state import SessionDB
        with closing(SessionDB(db_path=path, read_only=True)) as db:
            yield db
    else:
        with host.open_persistence_reader(path) as store:
            yield ChatReader(store)


class ReactionWriter:
    """Preserve the reaction envelope and the user-row check on the storage interface."""

    def __init__(self, store):
        self.store = store

    def latest_message_row_id(self, session_id, *, role, offset):
        return self.store.messages.latest_row_id(session_id, role=role, offset=offset)

    def get_message_role(self, session_id, row_id):
        return self.store.messages.message_role(session_id, row_id)

    def set_message_reaction(self, session_id, row_id, emoji, *, author):
        rows = self.store.messages.set_reaction(session_id, row_id, emoji, author=author)
        if rows is None:
            return None
        return [{"emoji": row.emoji, "author": row.author, "at": row.at, **({"seen": True} if row.seen else {})}
                for row in rows]


def acquire_reactions():
    host = persistence()
    if host is None:
        from hermes_state_registry import acquire, release_or_close
        database = acquire()
        return database, lambda: release_or_close(database)
    store = host.open_persistence(host.profile_scope(), eager=True)
    return ReactionWriter(store), store.close
