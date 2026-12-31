"""Exercise shipped Swift release resolution and real plugins.manage in a disposable profile.

Use a disposable, tagged Hermes clone with its own .venv. See HERMES_SDK_APP_RELEASE.md.
No actual GitHub requests, user homes, tags, hardware, models or service-manager calls.
Only the release source and Git transport are local fixtures. The resolver and protocol
code come from a verified app Git commit. This does not build or run the Apple app UI.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import httpx
import websockets

from check_cli_release import mirror_git
from check_upgrade import BASE, ROOT, SOURCE, fixture, git

APP = "dd88b821f43262b464d44f586ab4d422d46a0f5a"


def emit(check, **kwargs):
    print(json.dumps(dict(check=check, **kwargs), sort_keys=True), flush=True)


def swift_resolver(app, revision, root):
    """Compile the shipped resolver with a controlled Fetch in place of real GitHub access."""
    def read(name):
        return git(app, "show", f"{revision}:Bighelp/{name}.swift")

    def section(text, start, end):
        offset = text.index(start)
        return text[offset:text.index(end, offset)]

    release = read("Hosts/PluginLatestRelease").split("enum BoundedGitHubFetch {")[0]
    setup = read("Hosts/HostNotificationSetup")
    update = read("Hosts/HostPluginUpdate")
    code = [
        "import Foundation\n#if canImport(FoundationNetworking)\nimport FoundationNetworking\n#endif",
        "enum DirectHermesError: Error { case invalidResponse }",
        read("Workspace/BighelpJSONValue"),
        section(setup, "struct HostPluginPin:", "@MainActor\n@Observable\nfinal class HostNotificationSetupModel"),
        "enum Settings {", section(update, "enum State:", "    let hostID:"),
        section(update, "static func state(installed:", "    /// Asks GitHub"), "}",
        release,
        """
enum BoundedGitHubFetch {
    @Sendable static func fetch(_ request: URLRequest, maximumBytes: Int) async throws -> (Data, HTTPURLResponse) {
        throw PluginReleaseError.unreachable
    }
}
@main struct Probe {
    @MainActor static func main() async throws {
        let dir = URL(fileURLWithPath: CommandLine.arguments[1])
        func fixture(_ name: String) throws -> Data { try Data(contentsOf: dir.appendingPathComponent(name)) }
        let body = try fixture("latest.json"), refs = try fixture("refs")
        let client = GitHubPluginReleaseSource(fetch: { request, limit in
            let isRelease = request.url == GitHubPluginReleaseSource.latestReleaseURL
            precondition(isRelease || request.url == GitHubPluginReleaseSource.referencesURL)
            let data = isRelease ? body : refs
            precondition(data.count <= limit)
            return (data, HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil,
                    headerFields: ["Content-Type": isRelease ? "application/json" : "application/x-git-upload-pack-advertisement"])!)
        })
        do {
            let latest = try await client.latest(refresh: true)
            let cached = try await client.latest(refresh: false)
            precondition(latest == cached)
            let installed = try HostInstalledPlugin.decodeList(JSONDecoder().decode(BighelpJSONValue.self,
                                                                                    from: fixture("list.json"))).first
            let state = Settings.state(installed: installed?.version, running: nil, latest: latest.version)
            let choice = installed == nil ? "onboarding" : state == .updateAvailable ? "settings" : "current"
            let result: BighelpJSONValue = .object(["source": .string(choice), "version": .string(latest.version),
                "revision": .string(latest.pin.revision), "installed": .string(installed?.version ?? ""),
                "pin": .string(installed?.pinnedSHA ?? ""), "enabled": .boolean(installed?.configuredEnabled ?? false),
                "params": choice == "current" ? .null :
                    .object(installed == nil ? latest.pin.installParameters : latest.pin.updateParameters)])
            print(String(decoding: try JSONEncoder().encode(result), as: UTF8.self))
        } catch PluginReleaseError.invalidResponse {
            print(#"{"source":"rejected"}"#)
        }
    }
}
"""]
    path = root / "Release.swift"
    path.write_text("\n".join(code))
    executable = root / "resolve"
    subprocess.run(["swiftc", "-module-cache-path", str(root / "swift-cache"), "-parse-as-library", str(path), "-o", str(executable)], check=True, timeout=120)
    return executable


def resolve(executable, version, sha, installed, *, draft=False, prerelease=False,
            refs="annotated", invalid_tag=False):
    root = executable.parent
    tag = "v" + version
    (root / "latest.json").write_text(json.dumps({"tag_name": tag, "draft": draft, "prerelease": prerelease}))
    (root / "list.json").write_text(json.dumps(installed))

    def packet(revision, name):
        line = f"{revision} refs/tags/{name}\n".encode()
        return f"{len(line) + 4:04x}".encode() + line

    target = {
        "annotated": packet("a" * 40, tag) + packet(sha, tag + "^{}"),
        "lightweight": packet(sha, tag),
        "missing": b"",
        "malformed": b"fffftruncated",
    }[refs]
    (root / "refs").write_bytes(packet("f" * 40, "v100.0.0-rc.1") + target + b"0000")
    output = subprocess.check_output([executable, root], timeout=20, stderr=subprocess.DEVNULL)
    answer = json.loads(output)
    if draft or prerelease or invalid_tag or refs in ("missing", "malformed"):
        assert answer == {"source": "rejected"}
    else:
        assert answer["revision"] == sha and answer["version"] == version
    return answer


@contextmanager
def serving(host, root, home, env):
    from DirectHermesAuthenticationProbe import exercise_http, wait_for_fixture_gateway

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    command = [str(host / ".venv/bin/hermes"), "serve", "--host", "127.0.0.1", "--port", str(port),
               "--isolated", "--skip-build"]
    process = subprocess.Popen(command, env=env, cwd=root / "project", stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 150
        with httpx.Client(base_url=origin, trust_env=False, timeout=4) as client:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Fixture exited before sign-in")
                try:
                    if client.get("/api/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.25)
            else:
                raise TimeoutError("Fixture startup")
        _, _, tokens = exercise_http(origin, "fixture", env["HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"],
                                     public_host="fixture.invalid")
        yield origin, tokens["access_token"]
    finally:
        process.terminate()
        try:
            process.wait(timeout=40)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=15)
        wait_for_fixture_gateway(home)


async def probe(connection, home, resolver, version, revision, *, initial, incompatible, missed):
    origin, bearer = connection
    async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=60) as client:
        result = await client.post("/api/auth/ws-ticket", json={}, headers={"Authorization": "Bearer " + bearer})
        assert result.status_code == 200
        ticket = result.json()["ticket"]
    protocols = ["hermes-gateway-v1", "hermes-gateway-ticket." + ticket]
    async with websockets.connect(origin.replace("http:", "ws:") + "/api/ws", subprotocols=protocols,
                                  max_size=8_000_000, ping_timeout=None) as ws:
        assert ws.subprotocol == "hermes-gateway-v1"
        ready = await asyncio.wait_for(ws.recv(), timeout=45)
        event = next(msg["params"] for msg in map(json.loads, ready.splitlines())
                     if msg.get("params", {}).get("type") == "gateway.ready")
        interval = 15 if event.get("payload", {}).get("heartbeat") is True else 20
        ping_at = time.monotonic() + interval
        outstanding = {}
        refusal = None

        async def manage(params):
            nonlocal refusal, ping_at
            sequence = str(uuid.uuid4()).upper()
            started = time.monotonic()
            await ws.send(json.dumps(dict(jsonrpc="2.0", id=sequence, method="plugins.manage", params=params)))
            # Mark a client timeout as a failure. Keep observing a late installation
            # in the fixture so a completed disk write cannot be mistaken for a refusal.
            deadline = started + 300
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now >= ping_at:
                    ping = str(uuid.uuid4()).upper()
                    outstanding[ping] = now
                    await ws.send(json.dumps(dict(jsonrpc="2.0", id=ping, method="gateway.ping", params={})))
                    ping_at = float("inf")
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=min(ping_at, deadline) - now)
                except asyncio.TimeoutError:
                    continue
                for line in raw.splitlines():
                    msg = json.loads(line)
                    if msg.get("id") in outstanding:
                        elapsed = time.monotonic() - outstanding.pop(msg["id"])
                        emit("heartbeat", seconds=round(elapsed, 2), code=msg.get("error", {}).get("code"))
                        if elapsed > 15:
                            missed.append("gateway.ping")
                        if "error" not in msg:
                            ping_at = time.monotonic() + interval
                        elif msg["error"].get("code") != -32601:
                            missed.append("heartbeat refused")
                        continue
                    if msg.get("id") != sequence or "method" in msg:
                        continue
                    elapsed = time.monotonic() - started
                    emit("reply", action=params["action"], seconds=round(elapsed, 2), in_time=elapsed <= 45)
                    if elapsed > 45:
                        missed.append(params["action"])
                    if "error" in msg:
                        error = msg["error"]
                        text = str(error.get("message", "")).lower()
                        reason = next((key for key in ("requires hermes", "permission", "consent", "clone",
                                       "git", "download", "policy", "scan", "blocked", "unsupported", "managed")
                                       if key in text), "other")
                        emit("rpc_refused", action=params["action"], code=error.get("code"), reason=reason)
                        refusal = reason
                        return None
                    return msg["result"]
            raise TimeoutError("plugins.manage")

        async def listing():
            result = await manage({"action": "list"})
            assert result is not None and isinstance(result["plugins"], list)
            # Restrict the Swift input to the public fields read by the client.
            keys = ("name", "key", "version", "status", "pinned_sha")
            return {"plugins": [{k: row[k] for k in keys if k in row} for row in result["plugins"]]}

        async def install(version, sha, *, initial, incompatible=False):
            before = await listing()
            request = resolve(resolver, version, sha, before)
            expected = "onboarding" if initial else "settings"
            assert request["source"] == expected, request["source"]
            params = request["params"]
            assert params == dict(action="install", identifier="promptclickrun/bighelp-plugin", ref=sha,
                                  catalog_name=None, enable=True, force=not initial)
            emit("request", source=expected, version=version, ref=sha, force=params["force"])
            # Keep the exact Swift request. Only Git's network transport is a fixture.
            returned = await manage(params)
            after = resolve(resolver, version, sha, await listing())
            code = home / "plugins/loopdy"
            head = git(code, "rev-parse", "HEAD") if (code / ".git").exists() else None
            manifest = code / "plugin.yaml"
            if head:
                assert git(code, "remote", "get-url", "origin").removesuffix(".git") == SOURCE
            correct = manifest.exists() and f'version: "{version}"' in manifest.read_text()
            retained = (request["pin"] and request["pin"] == after["pin"]
                        and after["installed"] == request["installed"] and head == request["pin"])
            emit("readback", source=expected, version=version, returned=returned is not None,
                 enabled=after["enabled"], exact_pin=after["pin"] == sha, correct_version=after["installed"] == version,
                 disk_matches=head == sha and correct, retained=bool(retained), incompatible=incompatible)
            if incompatible:
                if refusal != "requires hermes":
                    return False
                if initial:
                    return bool(returned is None and not code.exists() and after["source"] == "onboarding")
                return bool(returned is None and retained and after["enabled"] and not correct and head != sha)
            return (after["enabled"] and after["pin"] == sha and after["installed"] == version
                    and correct and head == sha)

        result = await install(version, revision, initial=initial, incompatible=incompatible)
        if any(time.monotonic() - started > 15 for started in outstanding.values()):
            missed.append("gateway.ping")
        return result


def saved(mode):
    result = subprocess.check_output([sys.executable, ROOT / "scripts/check_upgrade.py", mode],
                                     stderr=subprocess.DEVNULL, timeout=90)
    return json.loads(result)


def context(connection, stage):
    origin, bearer = connection
    with httpx.Client(base_url=origin, trust_env=False, timeout=60) as client:
        response = client.get("/api/plugins/loopdy/native/context",
                              headers={"Authorization": "Bearer " + bearer})
        value = response.json() if response.status_code == 200 else {}
        size = len(value.get("features", []))
        version = value.get("pluginVersion")
        full = client.get("/api/plugins/loopdy/native/context",
                          headers={"Authorization": "Bearer " + bearer, "X-Bighelp-Features": "all"})
        assert full.status_code == response.status_code
        complete = full.json() if full.status_code == 200 else {}
        if full.status_code == 200:
            features = complete["features"]
            assert isinstance(features, list) and all(isinstance(name, str) for name in features)
            assert "native-context-v1" in features and len(set(features)) == len(features) <= 256
        assert complete.get("pluginVersion") == version
        assert value.get("features", []) == complete.get("features", [])[:64]
        assert version in (None, "3.59.0", "3.59.1", "3.59.2")
        emit("existing_client", stage=stage, http=response.status_code, advertised=size, version=version,
             full=len(complete.get("features", [])))
        assert size <= 64
        return version if size > 0 else None


def exercise(args, host, root, home, env, resolver, target, future):
    changes = []
    missed = []

    def require_success(safe):
        emit("acceptance", installation_and_recovery=safe, changed_snapshots=changes,
             missed_deadlines=missed)
        failures = []
        if not safe:
            failures.append("incompatible release admission or service recovery")
        if changes:
            failures.append("snapshot preservation")
        if missed:
            failures.append("client deadline")
        if failures:
            raise SystemExit("FAIL. " + ", ".join(failures))

    def serve():
        return serving(host, root, home, env)

    def request(connection, version, sha, *, initial=False, incompatible=False):
        result = asyncio.run(probe(connection, home, resolver, version, sha, initial=initial,
                                   incompatible=incompatible, missed=missed))
        if missed:
            emit("client_deadline_failure", missed=missed)
        return result

    def matches(stage):
        current = saved("--read")
        emit(stage, same_data=before == current, changed_fields=changed(before, current))
        if before != current:
            changes.append(stage)
        for name in ("default", "second"):
            a, b = before[name]["config"], current[name]["config"]
            if a != b:
                try:
                    from hermes_yaml import safe_load
                except ModuleNotFoundError:
                    from yaml import safe_load
                left, right = safe_load(a), safe_load(b)
                paths = []
                for section in left.keys() | right.keys():
                    old, new = left.get(section), right.get(section)
                    if old == new:
                        continue
                    if isinstance(old, dict) and isinstance(new, dict):
                        paths.extend(section + "." + k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
                    else:
                        paths.append(section)
                emit("config_diff", profile=name, same_values=left == right, keys=sorted(paths))
        return before == current

    if args.incompatible_first:
        with serve() as connection:
            config = home / "config.yaml"
            baseline = config.read_bytes()
            safe = request(connection, "3.59.2", future, initial=True, incompatible=True)
            unchanged = config.read_bytes() == baseline
            emit("incompatible_onboarding", refused_and_absent=safe, same_config=unchanged)
        if not unchanged:
            changes.append("first_install_config")
        require_success(safe)
        return

    first = "3.59.1" if args.fresh else "3.59.0"
    with serve() as connection:
        assert request(connection, first, target if args.fresh else BASE, initial=True)
        before = saved("--populate")
        context(connection, "after_onboarding_before_restart")
        matches("after_context")
        if not args.restart:
            if not args.fresh:
                assert request(connection, "3.59.1", target)
                matches("compatible_upgrade")
                context(connection, "after_settings_before_restart")
            safe = request(connection, "3.59.2", future, incompatible=True)
            emit("incompatible_upgrade", original_retained=safe)
            matches("after_incompatible")
            context(connection, "after_incompatible_before_restart")
            require_success(safe)
            return

    # The following backup and all process generations belong to this fixture.
    # Never roll profile stores back with the binaries.
    shutil.copytree(home / "plugins", root / "initial-plugins", symlinks=True)
    if not args.fresh:
        with serve() as connection:
            assert context(connection, "released_after_restart") == first
            matches("before_upgrade")
            assert request(connection, "3.59.1", target)
            matches("compatible_upgrade")
            context(connection, "after_settings_before_restart")
    with serve() as connection:
        assert context(connection, "candidate_after_restart") == "3.59.1"
        matches("activated_data")
        safe = request(connection, "3.59.2", future, incompatible=True)
        emit("incompatible_upgrade", original_retained=safe)
        matches("after_incompatible")
        context(connection, "after_incompatible_before_restart")
    with serve() as connection:
        retained = context(connection, "after_incompatible_restart") == "3.59.1"
    (home / "plugins").rename(root / "last-plugins")
    (root / "initial-plugins").rename(home / "plugins")
    with serve() as connection:
        restored = context(connection, "after_rollback") == first
        same_after = matches("restored_data")
    emit("rollback", restored=restored, same_data=same_after, prior_worked=retained)
    require_success(safe and retained and restored)


def changed(before, after):
    fields = [name + "/" + field for name in ("default", "second") for field in before[name]
              if before[name][field] != after[name].get(field)]
    return fields + (["draft"] if before["draft"] != after["draft"] else [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path)
    parser.add_argument("app", type=Path)
    parser.add_argument("--app-revision", default=APP)
    parser.add_argument("--source", default="HEAD")
    parser.add_argument("--cache", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fresh", action="store_true", help="Begin with onboarding the compatible candidate")
    mode.add_argument("--incompatible-first", action="store_true", help="Offer the incompatible stable at onboarding")
    parser.add_argument("--restart", action="store_true", help="Restart test hosts, then restore the initial package")
    parser.add_argument("--selection-only", action="store_true")
    args = parser.parse_args()
    host = args.host.resolve()
    app = args.app.resolve()
    if not __debug__ or Path(sys.prefix).resolve() != host / ".venv":
        parser.error("Use the disposable host's virtual environment with assertions enabled")
    source = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.source + "^{commit}")
    revision = git(app, "rev-parse", "--verify", "--end-of-options", args.app_revision + "^{commit}")
    emit("inputs", host=git(host, "rev-parse", "HEAD"), app=revision, source=source)
    sys.path.insert(0, str(app / "Scripts"))
    sys.path.insert(0, str(host))
    with tempfile.TemporaryDirectory(prefix="bighelp-upgrade-") as directory:
        root = Path(directory).resolve()
        home = root / ".hermes"
        home.mkdir()
        project = root / "project"
        project.mkdir()
        mirror = root / "mirror"
        env = dict(PATH=os.environ["PATH"], LANG="C.UTF-8", HOME=str(root), HERMES_HOME=str(home), TMPDIR=str(root),
                   PYTHONPATH=str(host), HERMES_DISABLE_LAZY_INSTALLS="1", BIGHELP_TELEMETRY="0", DO_NOT_TRACK="1",
                   GIT_ALLOW_PROTOCOL="file", UV_OFFLINE="1", HERMES_DASHBOARD_SESSION_TOKEN=secrets.token_urlsafe(32),
                   HERMES_DASHBOARD_BASIC_AUTH_USERNAME="fixture", HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=secrets.token_urlsafe(32),
                   HERMES_DASHBOARD_BASIC_AUTH_SECRET=secrets.token_urlsafe(48), HTTP_PROXY="http://127.0.0.1:1",
                   HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost")
        if args.cache:
            for part in ("tools", "cache/uv", "wheels"):
                shutil.copytree(args.cache.resolve() / part, home / part, symlinks=True)
            (home / "empty-index").mkdir()
            env.update(UV_DEFAULT_INDEX=(home / "empty-index").as_uri(), UV_FIND_LINKS=str(home / "wheels"))
        elif (host / "pm/lock.json").exists() and not args.selection_only:
            parser.error("Provide the disposable PM cache")
        from unittest.mock import patch
        with patch.dict(os.environ, env, clear=True):
            resolver = swift_resolver(app, revision, root)
            empty = {"plugins": []}
            resolve(resolver, "3.59.2", "f" * 40, empty, draft=True)
            resolve(resolver, "3.59.2", "f" * 40, empty, prerelease=True)
            resolve(resolver, "3.59.2-rc.1", "f" * 40, empty, invalid_tag=True)
            resolve(resolver, "3.59.0", BASE, empty, refs="missing")
            resolve(resolver, "3.59.0", BASE, empty, refs="malformed")
            current = resolve(resolver, "3.59.0", BASE, empty)
            assert current["source"] == "onboarding" and current["params"]["force"] is False
            assert current == resolve(resolver, "3.59.0", BASE, empty, refs="lightweight")
            for installed in ("3.59.0", "3.59.1"):
                rows = {"plugins": [dict(name="loopdy", key="loopdy", status="enabled",
                                         pinned_sha=BASE, version=installed)]}
                result = resolve(resolver, "3.59.0", BASE, rows)
                assert result["source"] == "current" and result["params"] is None
            emit("swift", rejected_draft=True, rejected_prerelease=True, rejected_rc_suffix=True,
                 rejected_missing_and_bad_refs=True, selected_peeled_and_lightweight=True, no_downgrade=True)
            if args.selection_only:
                return
            target, version = fixture(mirror, source)
            assert version == "3.59.1"
            for part in ("plugin.yaml", "dashboard/manifest.json", "loopdy_plugin/version.py"):
                path = mirror / part
                path.write_text(path.read_text().replace('"3.59.1"', '"3.59.2"'))
            with (mirror / "plugin.yaml").open("a") as out:
                out.write('\nrequires_hermes: ">=99.0.0"\n')
            git(mirror, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qam", "Incompatible stable fixture")
            future = git(mirror, "rev-parse", "HEAD")
            transport = root / "transport"
            transport.mkdir()
            mirror_git(root, transport, SOURCE)
            env["PATH"] = str(transport) + os.pathsep + env["PATH"]
            config = {"dashboard": {"public_url": "http://fixture.invalid"}, "plugins": {"enabled": []},
                      "model": {"provider": "custom", "default": "fixture", "base_url": "http://127.0.0.1:1/v1",
                                "api_key": "fixture"}, "terminal": {"backend": "local", "cwd": str(project)},
                      "memory": {"memory_enabled": False, "user_profile_enabled": False},
                      "gateway": {"unmanaged_idle_exit_seconds": 10}}
            # The modern gateway persists this default on first launch even on
            # 3.59.0. Start with that normal form so byte comparisons stay strict.
            if (host / "hermes_cli/gateway_multiplex_mode.py").is_file():
                config["gateway"]["multiplex_profiles"] = True
            (home / "config.yaml").write_text(json.dumps(config))
            exercise(args, host, root, home, env, resolver, target, future)


if __name__ == "__main__":
    main()
