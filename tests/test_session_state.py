"""Notifications read an agent's own Hermes session store, read-only."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hermes_state import SessionDB


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        environment = patch.dict(os.environ, {"HERMES_HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_the_default_profile_store_opens_read_only(self):
        from loopdy_plugin.session_state import open_profile_store

        db = SessionDB(db_path=self.home / "state.db")
        db.create_session("session-one", source="bighelp")
        db.close()
        self.assertEqual(open_profile_store("default", lambda store: store.get_session("session-one")["id"]),
                         "session-one")

    def test_a_missing_store_profile_or_write_request_is_refused(self):
        from loopdy_plugin.session_state import SessionStateNotFound, open_profile_store

        with self.assertRaises(SessionStateNotFound):
            open_profile_store("default", lambda store: store)
        with self.assertRaises(LookupError):
            open_profile_store("missing", lambda store: store)
        with self.assertRaises(LookupError):
            open_profile_store("default", lambda store: store, read_only=False)

    def test_an_unavailable_reader_never_opens_a_different_store(self):
        from loopdy_plugin import session_state

        path = self.home / "state.db"
        path.touch()
        host = Mock()
        host.open_persistence_reader.side_effect = PermissionError()
        callback = Mock()
        with patch.object(session_state, "persistence", return_value=host), \
                patch("hermes_state.SessionDB") as older, self.assertRaises(PermissionError):
            session_state.open_profile_store("default", callback)
        host.open_persistence_reader.assert_called_once_with(path)
        older.assert_not_called()
        callback.assert_not_called()

    def test_a_broken_storage_dependency_is_not_an_older_hermes(self):
        from loopdy_plugin import session_state

        original = __import__

        def broken(name, *args, **kwargs):
            if name == "persistence_assembly":
                raise ModuleNotFoundError(name="missing_storage_dependency")
            return original(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=broken), self.assertRaises(ModuleNotFoundError) as failure:
            session_state.persistence()
        self.assertEqual(failure.exception.name, "missing_storage_dependency")


if __name__ == "__main__":
    unittest.main()
