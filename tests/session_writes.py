"""Use the host's real write APIs when setting up session fixtures."""

from contextlib import contextmanager


@contextmanager
def writable(home, db):
    if hasattr(db, "try_acquire_session_turn_lease"):
        yield None
    else:
        from persistence_assembly import open_persistence, profile_scope
        with open_persistence(profile_scope(home=home)) as store:
            yield store


def acquire_turn(home, db, session_id, holder):
    with writable(home, db) as store:
        if store is None:
            return db.try_acquire_session_turn_lease(session_id, holder)
        return store.coordination.try_acquire_turn_lease(session_id=session_id, holder=holder)


def release_turn(home, db, session_id, holder):
    with writable(home, db) as store:
        if store is None:
            return db.release_session_turn_lease(session_id, holder)
        return store.coordination.release_turn_lease(session_id=session_id, holder=holder)


def hide_session(home, db, session_id):
    if hasattr(db, "set_session_hidden"):
        return db.set_session_hidden(session_id, True)
    from persistence_assembly import open_persistence, profile_scope
    with open_persistence(profile_scope(home=home)) as store:
        return store.sessions.set_hidden(session_id, True)
