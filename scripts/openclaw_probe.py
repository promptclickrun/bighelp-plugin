"""Exercise the app's OpenClaw adapter and native HTTP routes on disposable local hosts.

Run from bighelp-plugin with a trusted app checkout, an isolated worker venv with
openclaw/companion/requirements.txt installed, and the npm Gateway executable.
For example, python scripts/openclaw_probe.py --app ../bighelp --python /path/to/venv/bin/python
--openclaw /path/to/node_modules/.bin/openclaw --baseline /path/to/unpacked-release
--hermes /path/to/disposable-hermes-checkout

Only supply a dedicated Hermes clone. Running a dashboard against a shared clone
can change its launchers. The worker's separate interpreter must lack Hermes by
default. Rerun with --with-hermes and the clone's .venv/bin/python to check both.
The probe does not sign in an iPhone, exercise chat turns or contact a model.
"""
import argparse
from contextlib import contextmanager, nullcontext
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/plugins/loopdy"
CONTEXT = PREFIX + "/native/context"
LOOPBACK = "127.0.0.1"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def environment(home):
    # Do not inherit a selected profile, credentials, model or plugin overrides.
    return {
        **{k: os.environ[k] for k in ("PATH", "LANG") if k in os.environ},
        "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "127.0.0.1,localhost",
        "HOME": str(home), "TMPDIR": str(home), "HERMES_HOME": str(home / "hermes"),
        "BIGHELP_TELEMETRY": "0", "HERMES_DISABLE_LAZY_INSTALLS": "1",
        "OPENCLAW_HOME": str(home), "OPENCLAW_STATE_DIR": str(home / "state"),
        "OPENCLAW_CONFIG_PATH": str(home / "state" / "openclaw.json"),
        "OPENCLAW_DISABLE_BONJOUR": "1", "OPENCLAW_NO_AUTO_UPDATE": "1",
        "OPENCLAW_SKIP_CHANNELS": "1", "OPENCLAW_SKIP_CRON": "1",
    }


def check_library(args):
    adapter = args.app / "openclaw"
    with tempfile.TemporaryDirectory() as folder:
        def worker(*cmd):
            return subprocess.check_output([args.python, "-I", "-B", *cmd], env=environment(Path(folder)),
                                           cwd=folder, stderr=subprocess.PIPE, timeout=90)

        available = worker("-c", "from importlib.util import find_spec; "
                           "print(sum(find_spec(m) is not None for m in ('hermes_cli', 'hermes_sdk')))").strip()
        check(available == (b"2" if args.with_hermes else b"0"), "Unexpected worker Hermes installation")

        def describe(plugin):
            return worker(adapter / "companion/bridge.py", plugin, "--describe")

        raw = describe(args.plugin)
        if args.baseline:
            check(raw == describe(args.baseline), "Companion schemas differ from the supplied release")
            cards = ROOT / "scripts/openclaw_cards.py"
            replies = worker(cards, args.app, args.plugin)
            check(replies == worker(cards, args.app, args.baseline), "Card results differ from the release")
            print(f"Matched {len(replies.splitlines())} card calls, sha256={hashlib.sha256(replies).hexdigest()}",
                  flush=True)
        names = [tool["name"] for tool in json.loads(raw)["tools"]]
        manifest = json.loads((adapter / "openclaw.plugin.json").read_text())["contracts"]["tools"]
        client = (args.app / "Bighelp/DirectHermes/OpenClawPlugins.swift").read_text()
        reviewed = re.search(r"static let reviewedTools: Set<String> = \[([^\]]+)\]", client)
        check(reviewed and sorted(re.findall(r'"(\w+)"', reviewed[1])) == sorted(manifest) == sorted(names),
              "Client, Gateway and companion disagree on reviewed tools")
        print(f"Worker Hermes installed={args.with_hermes}, tools={len(names)}, "
              f"baseline compared={bool(args.baseline)}, sha256={hashlib.sha256(raw).hexdigest()}", flush=True)


class Client:
    def __init__(self, hermes):
        with socket.socket() as sock:
            sock.bind((LOOPBACK, 0))
            self.port = sock.getsockname()[1]
        self.hermes = hermes
        self.token = secrets.token_hex(32)
        self.etag = None

    def auth(self, token):
        return {"X-Hermes-Session-Token": token} if self.hermes else {"Authorization": "Bearer " + token}

    def request(self, path, body=None, *, auth=None, headers=None):
        options = self.auth(self.token) if auth is None else dict(auth)
        if body is not None:
            options.update({"Content-Type": "application/json", "X-Loopdy-Request-ID": str(uuid.uuid4()),
                            "If-Match": self.etag})
        conn = HTTPConnection(LOOPBACK, self.port, timeout=90)
        try:
            conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                         {**options, **(headers or {})})
            response = conn.getresponse()
            raw = response.read(1_048_577)
            check(len(raw) <= 1_048_576 and self.token.encode() not in raw, "Unsafe or oversized response")
            if response.status == 200 and path.startswith(PREFIX):
                check("no-store" in response.headers.get("cache-control", ""), "Missing no-store")
                if body is not None:
                    check(response.headers.get("X-Loopdy-Request-ID") == options["X-Loopdy-Request-ID"],
                          "Mismatched request ID")
            return response.status, response.headers, raw
        finally:
            conn.close()

    def native(self, route, body, *, status=200, etag=None):
        code, _, raw = self.request(PREFIX + "/native/" + route, body, headers={"If-Match": etag or self.etag})
        check(code == status, f"{route} expected HTTP {status}, got {code}")
        return json.loads(raw) if status == 200 else None

    def ready(self, process, stock):
        deadline = time.monotonic() + 360
        path = "/startupz" if stock else CONTEXT
        while time.monotonic() < deadline:
            check(process.poll() is None, f"Host exited during startup ({process.returncode})")
            try:
                code, headers, raw = self.request(path)
            except OSError:
                time.sleep(0.5)
                continue
            if code == 200:
                if stock:
                    check(self.request(CONTEXT)[0] == 404, "Stock Gateway unexpectedly offers native routes")
                    print("Stock Gateway started without Bighelp, context returned 404", flush=True)
                else:
                    self.etag = headers["ETag"]
                    self.context = json.loads(raw)
                return
            check(code in (503, 404), f"Host startup returned HTTP {code}")
            time.sleep(0.5)
        raise TimeoutError("Host did not become ready")

    def verify(self, deny):
        check(self.request(CONTEXT, auth={})[0] in (401, 403), "Anonymous access")
        code, headers, raw = self.request(CONTEXT, headers={"X-Bighelp-Features": "all"})
        check(code == 200 and self.etag == headers["ETag"], "Negotiated context or ETag changed")
        features = json.loads(raw)["features"]
        legacy = self.context["features"]
        check(len(legacy) <= 64 and set(legacy) <= set(features), "Older app feature list invalid")
        check({"native-context-v1", "native-app-state-v1", "native-agent-board-v1"} <= set(features),
              "Required capabilities missing")
        if not self.hermes:
            tools = "bighelp-openclaw-tools-v1"
            check((tools in features) == (not deny), "Tool policy mismatch")
            if deny:
                check(self.context["unavailable"][tools] == "tools_not_allowed", "Missing tool denial")
            self.native("core-files/read", {}, status=404)
            self.native("board/list", {"agentId": "unknown"}, status=404)
            check(self.native("board/list", {"agentId": "other"})["items"] == [], "Other board not empty")
            keys = set()
            for profile in ("default", "other"):
                code, _, raw = self.request(PREFIX + "/notifications/capabilities?profile=" + profile)
                check(code == 200, "Notification capabilities unavailable")
                keys.add(json.loads(raw)["hostKeyId"])
            check(len(keys) == 2, "Agents share a notification key")
        self.native("board/list", {"agentId": "default"}, etag='"stale"', status=412)
        check(self.native("board/list", {"agentId": "default"})["items"] == [], "Default board not empty")
        print(f"Context, authorization and board checks passed, features={len(legacy)}/{len(features)}",
              flush=True)


def check_operator(client, gateway, home, env, deny):
    """Create the same kind of chat as the app. No prompt, agent turn or external service."""
    intent = str(uuid.uuid4())
    key = "agent:main:bighelp:" + intent
    params = {"key": key, "agentId": "main", "idempotencyKey": intent, "displayName": "Local test"}
    reply = subprocess.run([gateway, "gateway", "call", "sessions.create", "--params", json.dumps(params),
                            "--timeout", "90000", "--expect-url", f"ws://{LOOPBACK}:{client.port}", "--json"],
                           env=env, cwd=home, capture_output=True, timeout=180)
    check(reply.returncode == 0, "Could not create the test operator chat")
    chat = json.loads(reply.stdout)
    check(chat["ok"] and chat["key"] == key and chat["entry"]["sessionId"] == chat["sessionId"]
          and not chat.get("runStarted"), "Unexpected operator chat")
    speaking = {"agentId": "default", "sessionId": chat["sessionId"], "name": "Rain", "personId": str(uuid.uuid4())}
    client.native("people/speaking", speaking)
    client.native("people/speaking", {**speaking, "agentId": "other"}, status=404)
    client.native("people/speaking", {**speaking, "sessionId": str(uuid.uuid4())}, status=404)

    def invoke(name, args):
        code, _, raw = client.request("/tools/invoke", {
            "tool": name, "args": args, "sessionKey": key, "agentId": "main"})
        if deny:
            check(code == 404, f"Denied tool {name} returned HTTP {code}")
        else:
            check(code == 200 and json.loads(raw)["ok"], f"Tool {name} failed with HTTP {code}")
        return raw

    summary = invoke("bighelp_render_summary", {"schema": "bighelp.generative_ui", "version": 1,
                                                "component": "summary", "title": "Today", "body": "Sky."})
    check(deny or b"loopdy-card" in summary, "Missing native card")
    invoke("bighelp_board", {"action": "idea", "title": "Local", "body": "An idea"})
    items = client.native("board/list", {"agentId": "default"})["items"]
    check([item["title"] for item in items] == ([] if deny else ["Local"]), "Unexpected board contents")
    check(client.native("board/list", {"agentId": "other"})["items"] == [], "Idea reached the wrong agent")
    print("Operator session, speaker binding, card and board policy checks passed", flush=True)


def configure_gateway(args, home, client, gateway, stock):
    config = {"gateway": {"mode": "local", "port": client.port, "bind": "loopback",
                          "auth": {"mode": "token", "token": client.token}, "controlUi": {"enabled": False}},
              "update": {"checkOnStart": False}, "discovery": {"mdns": {"mode": "off"}}}
    agents = {}
    for name in ("main", "other"):
        workspace = home / ("agent-" + name)
        workspace.mkdir()
        agents[name] = {"workspace": str(workspace)}
    config["agents"] = {"entries": agents}
    if not stock:
        entry = {"enabled": True, "hooks": {"allowConversationAccess": True},
                 "config": {"companionPath": str(args.plugin), "python": str(args.python)}}
        config["plugins"] = {"load": {"paths": [str(args.app / "openclaw")]}, "entries": {"bighelp": entry}}
        config["tools"] = {"alsoAllow": ["bighelp"]}
        if args.deny:
            config["tools"]["deny"] = ["bighelp"]
    (home / "state").mkdir()
    (home / "state/openclaw.json").write_text(json.dumps(config))
    package = json.loads((gateway.parent / "package.json").read_text())
    check(package["name"] == "openclaw", "Expected an npm OpenClaw executable")
    print(f"OpenClaw {package['version']}, stock={stock}, deny={args.deny and not stock}", flush=True)
    return [gateway, "gateway", "run"]


def configure_hermes(args, home, client, env):
    print("Starting a disposable Hermes dashboard", flush=True)
    env["HERMES_DASHBOARD_SESSION_TOKEN"] = client.token
    profile = home / "hermes"
    destination = profile / "plugins/loopdy"
    destination.mkdir(parents=True)
    for entry in (ROOT / "release-files.txt").read_text().splitlines():
        if not entry or entry.startswith(("#", "!")):
            continue
        if entry.endswith("/"):
            shutil.copytree(args.plugin / entry, destination / entry, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copyfile(args.plugin / entry, destination / entry)
    # The dashboard can start a detached, on-demand Gateway. Let it exit as soon as the client leaves.
    config = {"plugins": {"enabled": ["loopdy"]}, "gateway": {"unmanaged_idle_exit_seconds": 1},
              "dashboard": {"public_url": f"http://{LOOPBACK}:{client.port}"}}
    (profile / "config.yaml").write_text(json.dumps(config))
    return [args.hermes / ".venv/bin/hermes", "serve", "--host", LOOPBACK, "--port", str(client.port),
            "--isolated", "--skip-build"]


@contextmanager
def launch(args, gateway=None, stock=False):
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        client = Client(hermes=gateway is None)
        env = environment(home)
        cmd = (configure_hermes(args, home, client, env) if client.hermes else
               configure_gateway(args, home, client, gateway, stock))
        # Host logs can contain temporary credentials. Keep them inside this private home.
        with (home / "host.log").open("w") as log:
            proc = subprocess.Popen(cmd, env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                client.ready(proc, stock)
                if not stock:
                    client.verify(args.deny)
                    if args.operator and gateway:
                        check_operator(client, gateway, home, env, args.deny)
                yield client
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                if client.hermes:
                    pid_file = home / "hermes/gateway.pid"
                    deadline = time.monotonic() + 60
                    while pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(0.5)
                    check(not pid_file.exists(), "Disposable dashboard Gateway did not idle-exit")


def verify_mixed(hermes, gateway):
    check(hermes.context["runtimeId"] != gateway.context["runtimeId"], "Shared runtime identity")
    person, device = str(uuid.uuid4()), str(uuid.uuid4())
    choices = [(hermes, "goals"), (gateway, "ideas")]
    for host, other in ((hermes, gateway), (gateway, hermes)):
        code, _, raw = host.request(CONTEXT, auth=host.auth(other.token))
        check(code in (401, 403), "Cross-host credential accepted")
        check(other.token.encode() not in raw, "Rejected credential echoed")
        host.native("board/list", {"agentId": "default"}, etag=other.etag, status=412)
    for host, value in choices:
        host.native("app-state/write", {"person": person, "device": device, "keys": {
            "today.layout": {"value": [value], "revision": 1, "baseRevision": 0}}})
    for host, value in choices:
        result = host.native("app-state/read", {"person": person})
        check(result["keys"]["today.layout"]["value"] == [value], "Cross-host state mismatch")
    print("Separate credentials, ETags and layouts for the same person and device passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path, help="Bighelp app checkout")
    parser.add_argument("--python", required=True, type=Path, help="Companion venv interpreter")
    parser.add_argument("--openclaw", type=Path, action="append", required=True, help="npm executable, repeatable")
    parser.add_argument("--plugin", type=Path, default=ROOT, help="Candidate checkout or unpacked release")
    parser.add_argument("--baseline", type=Path, help="Unpacked release for byte-for-byte worker schema comparison")
    parser.add_argument("--hermes", type=Path, help="Disposable Hermes checkout with a synced .venv")
    parser.add_argument("--with-hermes", action="store_true", help="Expect Hermes in the worker interpreter too")
    parser.add_argument("--stock", action="store_true", help="Also run a Gateway without the plugin")
    parser.add_argument("--deny", action="store_true", help="Exercise an explicit deny despite tools.alsoAllow")
    parser.add_argument("--operator", action="store_true", help="Create a local operator chat and invoke two tools")
    args = parser.parse_args()
    os.umask(0o077)
    args.app, args.plugin = args.app.resolve(), args.plugin.resolve()
    args.python = args.python.absolute()  # Following the symlink would escape the venv.
    if args.baseline:
        args.baseline = args.baseline.resolve()
    if args.hermes:
        args.hermes = args.hermes.resolve()
    check_library(args)
    with launch(args) if args.hermes else nullcontext() as hermes:
        for executable in args.openclaw:
            gateway = executable.resolve(strict=True)
            if args.stock:
                with launch(args, gateway, stock=True):
                    pass
            with launch(args, gateway) as client:
                if hermes:
                    verify_mixed(hermes, client)


if __name__ == "__main__":
    main()
