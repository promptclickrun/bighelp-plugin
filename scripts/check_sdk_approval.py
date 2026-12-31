"""Check the real Bighelp presenter against public Hermes SDK types in a temporary store.

There is no phone transport here. The callback supplies one synthetic answer at delivery time.
"""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile

from hermes_sdk import Plugin
from hermes_sdk.surface import ApprovalRequest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from loopdy_plugin.approval import BighelpApprovalTransport
from loopdy_plugin.store import BighelpStore


def check(folder):
    store = BighelpStore(folder / "loopdy.sqlite3")
    calls = []

    class Phone:
        def deliver(self, event, *, target):
            calls.append(event)
            assert "fixture description" not in str(event.push_payload)
            assert event.detail["allowed_choices"] == ["once", "deny"]
            if event.approval_id == "offline":
                return {"success": False}
            if event.approval_id == "timeout":
                return {"success": True}
            try:
                store.respond_approval(event.approval_id, "always")
            except ValueError:
                pass
            else:
                raise AssertionError("Widened scope")
            assert store.respond_approval(event.approval_id, "once")
            assert not store.respond_approval(event.approval_id, "deny")
            return {"success": True}

    plugin = Plugin()
    plugin.approval_transport("loopdy", BighelpApprovalTransport(store, Phone(), poll_interval=0.001).present)
    transport, = plugin.surfaces
    assert transport.name == "loopdy"
    first = ApprovalRequest(schema_version=1, request_id="fixture", digest="original",
                            command="fixture", description="fixture description",
                            pattern_key="fixture", pattern_keys=("fixture",), surface="gateway",
                            timeout_seconds=1, allowed_choices=("once", "deny"))
    assert transport.present(first) == first.respond("once")
    for request in (first, replace(first, digest="different"),
                    replace(first, request_id="empty", allowed_choices=()),
                    replace(first, request_id="offline"),
                    replace(first, request_id="timeout", timeout_seconds=0.01)):
        assert transport.present(request) == request.respond("deny")
    assert [event.approval_id for event in calls] == ["fixture", "offline", "timeout"]
    print("SDK approval presenter passed choice, request binding, replay, empty scope, offline and timeout checks")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
