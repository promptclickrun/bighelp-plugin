"""Exercise the SDK card package in disposable profiles. Never installs the whole plugin."""

import argparse
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "fixtures/generative_ui_v2"
FIXED = datetime(2026, 8, 22, tzinfo=timezone.utc)
REQUEST = "a" * 32
SESSION = "stored-session"


def payloads():
    for item in json.loads((VECTORS / "manifest.json").read_text())["fixtures"]:
        yield json.loads((VECTORS / item["file"]).read_text()), item["accepted"]
    for name, fields in (("summary", {"body": "Hello"}), ("list", {"items": ["one"]}),
                         ("timeline", {"steps": ["two"]}), ("metrics", {"metrics": {"steps": 21}})):
        yield dict(schema="bighelp.generative_ui", version=1, component=name, title="Local", **fields), True
    provenance = json.loads((VECTORS / "valid-weather.json").read_text())["provenance"]
    for name, data in (
        ("checklist", {"items": [{"id": "one", "label": "First", "completed": False}]}),
        ("selection", {"mode": "single", "submit_label": "Select",
                       "options": [{"id": "one", "label": "First", "stage_text": "First", "enabled": True}]}),
        ("automation", {"job_id": "sample", "profile": "personal", "state": "paused",
                        "schedule": "Daily", "delivery": "local", "prompt": "Nothing", "operations": []}),
    ):
        yield dict(schema="bighelp.generative_ui", version=2, component=name, title="Local",
                   data=data, provenance=provenance), True


def contracts(package, work):
    from hermes_sdk import Plugin, ToolError
    from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
    from hermes_sdk.tools import ArgumentError

    sys.path[:0] = [str(package.parent), str(ROOT)]
    sdk = importlib.import_module("loopdy")
    assert isinstance(sdk.plugin, Plugin) and not hasattr(sdk, "register")
    from loopdy_plugin import tools
    from loopdy_plugin.store import BighelpStore

    class Legacy:
        def __init__(self):
            self.tools = {}

        def register_tool(self, *, name, **spec):
            self.tools[name] = spec

    legacy = Legacy()
    tools.register(legacy, profile="personal", now=lambda: FIXED, request_id_factory=lambda: REQUEST,
                   store=BighelpStore(work / "legacy.sqlite3"))
    group = sdk.cards(lambda: FIXED, lambda: REQUEST)
    assert len(group.tools) == 14
    for item in group.tools:
        before = legacy.tools[item.name]
        assert item.toolset == before["toolset"] == "bighelp"
        schema = dict(before["schema"])
        assert schema.pop("name") == item.name
        schema["parameters"].setdefault("required", [])
        assert item.schema == schema, item.name

    services = FakeServices(profile="personal", session_id=SESSION)
    count = 0
    with TestHost(group, plugin_id="loopdy", services=services) as host:
        for payload, accepted in payloads():
            name = "bighelp_render_" + payload["component"]
            try:
                result = host.call_tool(name, payload)
            except (ArgumentError, ValueError):
                if accepted:
                    raise
            else:
                assert accepted, name
                assert result == legacy.tools[name]["handler"](payload, session_id=SESSION), name
            count += 1
        for key in ("ctx", "session_id", "profile", "deviceId"):
            try:
                host.call_tool("bighelp_render_summary", {"component": "summary", "version": 1, key: "other"})
            except ArgumentError:
                continue
            raise AssertionError(key)
        store = BighelpStore(services.data_dir / "loopdy.sqlite3")
        row = store.get_form_request(REQUEST)
        assert (row["profile"], row["session_id"]) == ("personal", SESSION)
        answers = {"departure_day": "friday", "bags": 2}
        for profile, session, expected in (("other", SESSION, "owner_mismatch"),
                                           ("personal", "other", "owner_mismatch"),
                                           ("personal", SESSION, "accepted")):
            reply = store.submit_form_request(request_id=REQUEST, profile=profile, session_id=session,
                                              idempotency_key="123e4567-e89b-42d3-a456-426614174000",
                                              values=answers, now=int(FIXED.timestamp()))
            assert reply["code"] == expected
        def consume():
            return json.loads(host.call_tool("bighelp_await_form_response", {"request_id": REQUEST}))
        assert consume()["values"] == answers
        assert consume()["code"] == "already_consumed"
        assert store.get_form_request(REQUEST)["values"] is None

    class Denial(FakePolicy):
        def check_read(self, path):
            return "blocked" if refusal == "read" else super().check_read(path)

        def check_write(self, path):
            return "blocked" if refusal == "write" else super().check_write(path)

    for refusal in ("read", "write", "missing session"):
        session = "" if refusal == "missing session" else SESSION
        denied = FakeServices(profile="personal", session_id=session, policy=Denial())
        with TestHost(sdk.cards(lambda: FIXED, lambda: REQUEST), plugin_id="loopdy", services=denied) as host:
            for name, inputs in (("bighelp_render_form", json.loads((VECTORS / "valid-form.json").read_text())),
                                 ("bighelp_await_form_response", {"request_id": REQUEST})):
                result = host.call_tool(name, inputs)
                assert isinstance(result, ToolError), (name, refusal)
                assert not (denied.data_dir / "loopdy.sqlite3").exists()
    print("Read and write refusals and missing sessions blocked both form operations before storage", flush=True)
    print(f"TestHost passed 14 schemas, {count} renderer vectors, injected keys and form ownership/erasure", flush=True)


def released_form(release, *, verify=False):
    """Run in a separate process so no candidate store class can write the release fixture."""
    sys.path.insert(0, str(release))
    from loopdy_plugin import tools
    from loopdy_plugin.store import BighelpStore
    from loopdy_plugin.version import PLUGIN_VERSION

    assert PLUGIN_VERSION == "3.59.0"
    assert Path(tools.__file__).resolve().is_relative_to(release)
    store = BighelpStore(Path(os.environ["HERMES_HOME"]) / "plugin-data/loopdy/loopdy.sqlite3")
    if verify:
        assert store.get_form_request(REQUEST)["values"] is None
        assert store.consume_form_response(request_id=REQUEST, profile="default", session_id=SESSION,
                                           now=int(datetime.now(timezone.utc).timestamp()))["code"] == "already_consumed"
        return

    class Registry:
        def register_tool(self, *, name, handler, **_kwargs):
            if name == "bighelp_render_form":
                self.render = handler

    registry = Registry()
    tools.register(registry, profile="default", store=store, request_id_factory=lambda: REQUEST)
    registry.render(json.loads((VECTORS / "valid-form.json").read_text()), session_id=SESSION)
    response = store.submit_form_request(request_id=REQUEST, profile="default", session_id=SESSION,
                                         idempotency_key="123e4567-e89b-42d3-a456-426614174000",
                                         values={"departure_day": "friday", "bags": 2})
    assert response["code"] == "accepted", response["code"]


def dispatch(mode, *, upgrade=False):
    # This is a host-side test driver. No loader imports go into the SDK package.
    from hermes_cli import plugins
    from tools.registry import registry

    home = Path(os.environ["HERMES_HOME"])
    manager = plugins.PluginManager()
    try:
        manager.discover_and_load()
        plugin, = [row for row in manager.list_plugins() if row["name"] == "loopdy"]
        assert plugin["enabled"] and not plugin["error"] and plugin["tools"] == 14, plugin
        loaded_here = any(getattr(module, "__file__", None) == str(home / "plugins/loopdy/__init__.py")
                          for module in tuple(sys.modules.values()))
        assert loaded_here == (mode == "in_process"), mode
        def call(name, args, session=SESSION):
            assert registry.get_entry(name).toolset == "bighelp"
            result = registry.dispatch(name, args, session_id=session)
            return json.loads(result) if isinstance(result, str) else result
        summary = call("bighelp_render_summary", {"version": 1, "component": "summary", "body": "Ready"})
        assert summary["card"]["body"] == "Ready" and summary["card"]["schema"] == "loopdy.generative_ui"
        if upgrade:
            tool = "bighelp_await_form_response"
            args = {"request_id": REQUEST}
            assert call(tool, args, "other")["code"] == "owner_mismatch"
            assert call(tool, args)["values"] == {"departure_day": "friday", "bags": 2}
            assert call(tool, args)["code"] == "already_consumed"
        payload = json.loads((VECTORS / "valid-form.json").read_text())
        form = call("bighelp_render_form", payload)
        assert "card" in form, form
        action = form["card"]["action"]
        assert action["owner"]["session_id"] == SESSION and action["owner"]["profile"] == "default"
        assert (home / "plugin-data/loopdy/loopdy.sqlite3").is_file()
        args = {"request_id": action["request_id"]}
        assert call("bighelp_await_form_response", args, "other")["code"] == "owner_mismatch"
        assert call("bighelp_await_form_response", args)["state"] == "pending"
        print(f"{mode}: SDK-only package loaded and dispatched, form ownership preserved", flush=True)
    finally:
        manager.unload()
        # 1.1.0 owns its host until this disposable driver exits.
        if hasattr(plugins, "shutdown_plugin_host_for_home"):
            plugins.shutdown_plugin_host_for_home(home)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contracts-only", action="store_true")
    parser.add_argument("--release", type=Path, help="Trusted, unpacked 3.59.0 release for form handoff tests")
    args = parser.parse_args()
    if args.release and args.contracts_only:
        parser.error("--release requires real SDK dispatch")
    with tempfile.TemporaryDirectory(prefix="bighelp-sdk-") as folder:
        work = Path(folder)
        os.environ.update(HOME=folder, HERMES_HOME=str(work / "contract"), BIGHELP_TELEMETRY="0",
                          HERMES_DISABLE_LAZY_INSTALLS="1", PYTHONDONTWRITEBYTECODE="1")
        package = work / "loopdy"
        shutil.copytree(ROOT / "scripts/sdk_cards", package, ignore=shutil.ignore_patterns("__pycache__"))
        for module in ("display_cards", "card_names", "card_previews", "store", "events", "generative_ui", "loopdy_cards"):
            shutil.copyfile(ROOT / f"loopdy_plugin/{module}.py", package / f"{module}.py")
        contracts(package, work)
        if args.contracts_only:
            return
        def run(home, *command):
            subprocess.run([sys.executable, *command], cwd=work, check=True, timeout=180,
                           env={**os.environ, "HERMES_HOME": str(home)})
        original = (package / "plugin.yaml").read_bytes()
        for cmd in (["manifest", str(package)], ["manifest", str(package), "--check"],
                    ["validate", str(package), "--require-sdk"]):
            run(work / "validator", "-m", "hermes_cli.main", "plugins", *cmd)
        assert original == (package / "plugin.yaml").read_bytes(), "regenerate scripts/sdk_cards/plugin.yaml"
        for mode in ("in_process", "host"):
            home = work / mode
            shutil.copytree(package, home / "plugins/loopdy")
            (home / "config.yaml").write_text(f"plugins:\n  enabled: [loopdy]\n  isolation: {mode}\n")
            driver = (f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
                      "from check_sdk_cards import dispatch, released_form, Path; ")
            if args.release:
                release = f"Path({str(args.release.resolve())!r})"
                run(home, "-c", driver + f"released_form({release})")
            run(home, "-c", driver + f"dispatch({mode!r}, upgrade={bool(args.release)})")
            if args.release:
                run(home, "-c", driver + f"released_form({release}, verify=True)")
                print(f"{mode}: 3.59.0 wrote the response and confirmed erasure after SDK consumption", flush=True)


if __name__ == "__main__":
    main()
