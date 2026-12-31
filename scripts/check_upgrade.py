"""Exercise the released updater with a local Git fixture. Run with a disposable Hermes clone.

First fetch the v3.59.0 object with git fetch --no-tags origin refs/tags/v3.59.0.
Use the disposable clone's .venv/bin/python to run scripts/check_upgrade.py /path/to/hermes.
On hosts with Hermes PM, add a second argument, the disposable HERMES_HOME from
a prior install with a wheels/ directory for the host build dependencies.
See docs/HERMES_SDK_UPGRADE.md for preparation.
Use a clone with upstream release tags. A shallow clone may report an unknown
base version and admit unsupported plugins. Only committed files go into the candidate. No gateway, tags or remote writes.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import chdir
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BASE = "d6feff83969a669fd39f3bce7ec38fdc1163f828"  # v3.59.0 release fixture
SOURCE = "https://github.com/promptclickrun/bighelp-plugin"


def run(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=480)
    if result.returncode:
        raise RuntimeError(f"{args[:4]} exited {result.returncode}\n{result.stdout[-1800:]}\n{result.stderr[-1800:]}")
    return result.stdout.strip()


def git(root, *args):
    return run("git", *args, cwd=root)


def cli(*args):
    return run(sys.executable, "-m", "hermes_cli.main", *args)


def state(home, *, populate=False, check_replay=False):
    """Exercise the actual released and replacement stores in separate Python processes."""
    sys.path.insert(0, str(home / "plugins/loopdy"))
    from loopdy_plugin import agent_board, workflow_model
    from loopdy_plugin.approval import BighelpApprovalTransport
    from loopdy_plugin.workflow_store import WorkflowStore
    from loopdy_plugin.managed_notifications import ManagedNotifications
    from loopdy_plugin.store import BighelpStore
    from loopdy_plugin.workspace_files import WorkspaceFilesService

    workflows = WorkflowStore(home / "plugin-data/loopdy/workflows")
    if populate:
        workflows.save_draft(None, 0, workflow_model.template("research-draft-review"), None)
    workflow, = workflows.list_workflows(False, None)["workflows"]
    snapshot = {"draft": workflows.get_workflow(workflow["id"], "draft", None)["workflow"]}
    for profile, root in (("default", home), ("second", home / "profiles/second")):
        data = root / "plugin-data/loopdy"
        data.mkdir(parents=True, exist_ok=True)
        board = agent_board.store_for_home(root)
        store = BighelpStore(data / "loopdy.sqlite3")
        notifications = ManagedNotifications(data / "managed-notifications", transport=lambda *_: None)
        files = WorkspaceFilesService(data / "workspace-files")
        if populate:
            workspace = home.parent / profile
            workspace.mkdir()
            (workspace / "example.txt").write_text(profile)
            files.grant("project", root=workspace, label=profile)
            document = json.loads((ROOT / "fixtures/loopdy_card_v1/static-metrics.json").read_text())
            store.save_card_template(profile=profile, name=profile, summary="Example", usage_guidance="Example",
                                     parameters_schema={"type": "object", "properties": {}, "required": [],
                                                        "additionalProperties": False}, document=document)
            for kind in ("feed", "idea", "goal"):
                board.publish(kind, title=f"{kind} in {profile}")
            board.record_approval(session_id="shared", description=profile, command="example", choice="deny")
            board.record_activity(session_id="shared", turn_id="turn", request=profile, summary="example",
                                  category="example", tools=["bighelp_board"], outcome="done")
            store.upsert_device(device_id="phone", endpoint_id=f"endpoint-{profile}", label=profile,
                                preferences={"alerts": False})
            now = int(time.time())
            grant_id = "00000000-0000-4000-8000-000000000001"
            grant = {
                "grantId": grant_id, "hostKeyId": notifications.key_id, "hostPublicKey": notifications.public_key,
                "authorizationEpoch": 1, "profile": profile, "eventTypes": ["approval.required"],
                "createdAt": now, "expiresAt": now + 86400, "revision": 1, "provider": "buzzkit",
                "subscriberScope": "account", "state": "active",
            }
            notifications.transport = lambda *_: {"grant": grant}
            notifications.enroll(grant_id, "00000000-0000-4000-8000-000000000002")
            for name in ("pending", "settled"):
                store.create_approval(approval_id=name, request_digest=profile,
                                      allowed_choices=["once", "deny"], event_id=name, expires_at=now + 86400)
            assert store.respond_approval("settled", "once")
            store.create_form_request(request_id="a" * 32, profile=profile, session_id="shared",
                                      form_schema={"title": profile}, content_hash="b" * 64,
                                      created_at=now, expires_at=now + 86400)
            (root / ".env").write_text(f"EXAMPLE_SETTING={profile}\n")
            if profile == "second":
                (root / "config.yaml").write_text("plugins:\n  enabled: [loopdy]\n")
        assert notifications.active_grant_count() == 1
        assert (notifications.directory / "host-key.pem").stat().st_mode & 0o077 == 0
        if check_replay:
            # A prior decision may still be live when the plugin is updated. No
            # duplicate request may inherit that choice or reach delivery again.
            deliveries = []
            service = SimpleNamespace(deliver=lambda *args, **kwargs: deliveries.append(args) or {"success": True})
            transport = BighelpApprovalTransport(store, service, profile=profile)
            for name in ("pending", "settled"):
                request = SimpleNamespace(
                    request_id=name, digest="unrelated", command="example", description="fixture",
                    pattern_key="example", pattern_keys=["example"], surface="gateway", timeout_seconds=0.1,
                    allowed_choices=("once", "deny"), respond=lambda choice: choice)
                assert transport.present(request) == "deny"
            assert not deliveries
        snapshot[profile] = {
            "items": board.items(), "activity": board.activity(), "history": board.approvals(),
            "device": store.get_device("phone"), "approval": store.get_approval("pending"),
            "settled": store.get_approval("settled"),
            "form": store.get_form_request("a" * 32), "identity": notifications.key_id,
            "templates": store.list_card_templates(profile=profile),
            "files": files.roots(), "read": files.read_file("project", path="example.txt")["text"],
            "settings": (root / ".env").read_text(), "config": (root / "config.yaml").read_text(),
        }
        assert snapshot[profile]["templates"] and snapshot[profile]["read"] == profile
        assert snapshot[profile]["approval"]["allowed_choices"] == ["once", "deny"]
        assert snapshot[profile]["settled"]["choice"] == "once"
        assert snapshot[profile]["form"]["profile"] == profile
    assert snapshot["default"]["identity"] != snapshot["second"]["identity"]
    return json.dumps(snapshot, sort_keys=True)


def fixture(tree, source):
    """Use the next patch number only in the temporary Git fixture when HEAD is still v3.59.0."""
    print(run(sys.executable, ROOT / "scripts/publish_release.py", "--export", tree, "--source", source), flush=True)
    from tools.plugin_guard import scan_plugin, should_allow_plugin_install
    scan = scan_plugin(tree, source=SOURCE)
    serious = [f for f in scan.findings if f.severity in ("high", "critical")]
    assert scan.verdict == "safe" and not serious and should_allow_plugin_install(scan, force=False)[0] is True
    print("Exact exported tree passed the unforced scan.", dict(Counter(f.severity for f in scan.findings)), flush=True)
    version = json.loads((tree / "dashboard/manifest.json").read_text())["version"]
    if version == "3.59.0":
        version = "3.59.1"
        for file in ("plugin.yaml", "dashboard/manifest.json", "loopdy_plugin/version.py"):
            path = tree / file
            text = path.read_text()
            assert text.count('"3.59.0"') == 1
            path.write_text(text.replace('"3.59.0"', f'"{version}"'))
        print("Only the disposable fixture has a synthetic patch version.", flush=True)
    git(tree, "init", "--quiet", "-b", "candidate")
    git(tree, "fetch", "--quiet", "--no-tags", "--depth=1", ROOT.as_uri(), BASE + ":refs/heads/base")
    git(tree, "add", ".")
    git(tree, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--quiet", "-m", "Local upgrade fixture")
    return git(tree, "rev-parse", "HEAD"), version


def check_floor(root):
    """A tagless checkout can silently accept a future requires_hermes floor."""
    probe = root / "floor"
    probe.mkdir()
    (probe / "plugin.yaml").write_text(
        'name: floor\nversion: "0.0.1"\ndescription: Guard test\nrequires_hermes: ">=99.0.0"\n')
    (probe / "__init__.py").write_text("def register(ctx):\n    pass\n")
    doctor = subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "plugins", "doctor", probe, "--ci"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    if doctor.returncode != 1 or "requires hermes >=99.0.0" not in doctor.stdout + doctor.stderr:
        raise RuntimeError("Doctor did not reject the future floor as expected. Check the Hermes release tags.\n"
                           + doctor.stdout[-600:] + doctor.stderr[-600:])
    print("Doctor refused a plugin whose minimum Hermes version is above this host.", flush=True)


def probe_replacement(home):
    """Test direct Git replacement on a harmless throwaway plugin, separate from Bighelp."""
    check_floor(home.parent)
    probe = home.parent / "floor"
    installed = home / "plugins/floor"
    manifest = probe / "plugin.yaml"
    git(probe, "init", "--quiet", "-b", "fixture")

    def commit(version, floor):
        manifest.write_text(f'name: floor\nversion: "{version}"\ndescription: Guard test\n'
                            f'requires_hermes: "{floor}"\n')
        git(probe, "add", "__init__.py", "plugin.yaml")
        git(probe, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "-m", "Installer test")
        return git(probe, "rev-parse", "HEAD")

    first = commit("0.0.1", ">=0.1.0")
    cli("plugins", "install", probe.as_uri(), "--ref", first, "--no-enable")
    assert git(installed, "rev-parse", "HEAD") == first
    second = commit("0.0.2", ">=99.0.0")
    result = subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "plugins", "install", probe.as_uri(),
         "--ref", second, "--force", "--no-enable"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
    revision = git(installed, "rev-parse", "HEAD")
    print("Replacement exit code", result.returncode, "original retained", revision == first, flush=True)
    if revision == second:
        raise SystemExit("FAIL. The installer replaced a compatible plugin with an incompatible one.")
    assert revision == first and result.returncode != 0
    assert "requires hermes >=99.0.0" in result.stdout + result.stderr, result.stdout[-600:]
    print("PASS. The installer rejected the future minimum and retained the compatible installation.")


def check(home, tree, source):
    check_floor(home.parent)
    target, version = fixture(tree, source)
    local = tree.as_uri()
    plugin = home / "plugins/loopdy"
    install = cli("plugins", "install", local, "--ref", BASE, "--enable")
    assert git(plugin, "rev-parse", "HEAD") == BASE
    assert (home / "config.yaml").is_file(), install[-1800:]
    assert "3.59.0" in cli("plugins", "show", "loopdy"), install[-1800:]
    print("Installed the release with Hermes and confirmed discovery.", flush=True)
    before = run(sys.executable, __file__, "--populate")
    status = json.loads(cli("bighelp", "status"))
    assert [device["label"] for device in status["devices"]] == ["default"]
    assert status["notifications"] == {"available": True, "active_grants": 1}
    sys.path.insert(0, str(plugin / "loopdy_plugin"))
    import plugin_update as api
    import plugin_update_worker as worker
    manager = api.production_manager("default", launch_worker=lambda _: None)
    assert manager.plugin_root == plugin and manager.hermes_home == home
    manager.record_runtime_loaded()

    def blocked(call, text):
        try:
            call()
        except worker.UpdateBlocked as error:
            assert text in str(error), error
        else:
            raise AssertionError(f"Expected a refusal for {text}")

    blocked(lambda: worker._recognized_installation(manager), "unrecognized")
    # Model an existing GitHub install in the temporary profile, after checking the public commit.
    git(plugin, "remote", "set-url", "origin", SOURCE)
    dirty = plugin / "local-change.txt"
    dirty.write_text("protect local edits")
    blocked(lambda: worker._recognized_installation(manager), "dirty")
    dirty.unlink()
    with tempfile.TemporaryDirectory() as added:
        (Path(added) / "plugin.yaml").write_text("name: loopdy\ncapabilities: [new_privilege]\n")
        blocked(lambda: worker._validate_staged_plugin(Path(added), home), "approval")

    # Supply only the release metadata and Git transport locally. Production code still
    # checks provenance, versions, checksums, privileges, scanner, Doctor and installer.
    original = worker._run_quiet

    def offline(command, *, timeout, env):
        command = [local if arg == SOURCE else arg for arg in command]
        env.update(GIT_ALLOW_PROTOCOL="file", BIGHELP_TELEMETRY="0", DO_NOT_TRACK="1", UV_OFFLINE="1")
        if "UV_FIND_LINKS" in os.environ:
            env.update(UV_DEFAULT_INDEX=os.environ["UV_DEFAULT_INDEX"], UV_FIND_LINKS=os.environ["UV_FIND_LINKS"])
        if "doctor" in command or "install" in command:
            print("Running", " ".join(command[3:5]), flush=True)
        return original(command, timeout=timeout, env=env)

    def offer(value):
        op = api.new_operation_id()
        manager.start(op, "fixture", restart=False)
        with (
            patch.object(worker, "_resolve_latest_release", return_value=(target, value)),
            patch.object(worker, "_run_quiet", offline),
        ):
            worker._run_operation(manager, op)
        return manager.status(op)

    for prior in ("3.58.0", "3.59.0"):
        result = offer(prior)
        assert result["phase"] == "up_to_date" and result["installed_revision"] == BASE
    print("Local source, edits, added capabilities, downgrade and same-version checks passed.", flush=True)
    result = offer(version)
    assert result["phase"] == "installed_restart_required" and result["installed_revision"] == target
    backup = manager.data_root / "backups" / result["operation_id"]
    assert git(backup / "plugin", "rev-parse", "HEAD") == BASE
    assert json.loads((backup / ".install-metadata.json").read_text())["loopdy"]["revision"] == BASE
    assert json.loads((home / "plugins/.install-metadata.json").read_text())["loopdy"]["revision"] == target
    assert git(plugin, "rev-parse", "HEAD") == target
    assert worker._tree_digest(plugin) == worker._tree_digest(tree)
    assert version in cli("plugins", "show", "loopdy")
    assert json.loads(cli("bighelp", "update-status"))["installed_revision"] == target
    for alias in ("bighelp", "loopdy"):
        current = cli(alias, "status")
        assert json.loads(current) == status and "endpoint-" not in current and '"second"' not in current
    assert run(sys.executable, __file__, "--verify") == before
    print("The updated transport denied duplicate IDs from the released store before delivery.")
    print("PASS. Both profiles retained their data and both CLI aliases work. No gateway restart requested.")


def main():
    if not __debug__:
        raise SystemExit("Assertions must be on")
    if sys.argv[1:] in (["--populate"], ["--read"], ["--verify"]):
        home = Path(os.environ["HERMES_HOME"]).resolve()
        assert home == Path(os.environ["TMPDIR"]).resolve() / ".hermes"
        assert home.parent.name.startswith("bighelp-upgrade-")
        print(state(home, populate=sys.argv[1] == "--populate", check_replay=sys.argv[1] == "--verify"))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path, help="disposable Hermes checkout")
    parser.add_argument("cache", type=Path, nargs="?", help="disposable Hermes PM cache root")
    parser.add_argument("--source", default="HEAD", help="committed candidate to export")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe-replacement", action="store_true",
                      help="separately test refusal of a future minimum on a throwaway plugin")
    mode.add_argument("--cli-release", action="store_true",
                      help="exercise the normal CLI and its detached worker with a local latest-release response")
    args = parser.parse_args()
    host = args.host.resolve()
    if Path(sys.prefix).resolve() != host / ".venv":
        raise SystemExit("Use the Python in the disposable Hermes checkout's .venv")
    with tempfile.TemporaryDirectory(prefix="bighelp-upgrade-") as directory:
        root = Path(directory).resolve()
        home = root / ".hermes"
        home.mkdir()
        if args.cache:
            cache = args.cache.resolve()
            for directory in ("tools", "cache/uv", "wheels"):
                shutil.copytree(cache / directory, home / directory, symlinks=True)
        elif (host / "pm/lock.json").is_file():
            raise SystemExit(__doc__)
        (root / "sitecustomize.py").write_text(
            'import sys\ndef offline(event, args):\n'
            '    if event in ("socket.connect", "socket.getaddrinfo"):\n'
            '        raise OSError("network disabled in fixture")\nsys.addaudithook(offline)\n')
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR")}
        env.update(HOME=str(root), HERMES_HOME=str(home), TMPDIR=str(root), HERMES_DISABLE_LAZY_INSTALLS="1",
                   PYTHONPATH=os.pathsep.join([str(root), str(host)]), BIGHELP_TELEMETRY="0", DO_NOT_TRACK="1",
                   GIT_ALLOW_PROTOCOL="file", UV_OFFLINE="1", LANG="C.UTF-8")
        if args.cache:
            # Hermes PM forwards these two settings but filters UV_OFFLINE.
            # Isolated builds can otherwise refresh an expired index cache.
            (home / "empty-index").mkdir()
            env.update(UV_DEFAULT_INDEX=(home / "empty-index").as_uri(), UV_FIND_LINKS=str(home / "wheels"))
        with patch.dict(os.environ, env, clear=True), chdir(root):
            sys.path.insert(0, str(host))
            source = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.source + "^{commit}")
            print("Host", git(host, "rev-parse", "HEAD"), "plugin", source, flush=True)
            if args.probe_replacement:
                probe_replacement(home)
            elif args.cli_release:
                from check_cli_release import check_cli
                check_cli(home, host, source)
            else:
                check(home, root / "mirror", source)


if __name__ == "__main__":
    main()
