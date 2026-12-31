"""Exercise a candidate's dashboard and chat routes on a throwaway Hermes install.

Run with that clone's Python, never the Python of a working Hermes installation.
The model and authentication helper are the app repo's integration fixtures.
The phone is a protocol client. This does not run iOS or contact any provider.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager, suppress
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import httpx
import websockets


def report(check, **fields):
    print(json.dumps({"check": check, **fields}, sort_keys=True), flush=True)


def uid():
    return str(uuid.uuid4())


@contextmanager
def serve(args, root, model_port, screen_port):
    """Create all profiles, credentials and the loopback service under one temporary home."""
    home = root / "home"
    project = root / "project"
    project.mkdir()
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    public_url = f"http://127.0.0.1:{port}" if args.dashboard_token else "http://fixture.invalid"
    config = {
        "dashboard": {"public_url": public_url, "sessions": args.sessions},
        "plugins": {"enabled": ["loopdy"], "isolation": args.isolation},
        "model": {"provider": "custom", "default": "fixture-model", "api_key": "local-fixture",
                  "base_url": f"http://127.0.0.1:{model_port}/v1"},
        "terminal": {"backend": "local", "cwd": str(project)},
        "agent": {"max_turns": 3},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "gateway": {"unmanaged_idle_exit_seconds": 10},
    }
    if args.webapp:
        config["webapp"] = {"enabled": True, "host": "127.0.0.1", "port": port, "public_url": public_url}
    shipped = {line.strip().rstrip("/") for line in
               (Path(__file__).resolve().parents[1] / "release-files.txt").read_text().splitlines()
               if line.strip() and not line.startswith(("#", "!"))}
    for profile in ("default", "writer"):
        base = home if profile == "default" else home / "profiles" / profile
        base.mkdir(mode=0o700, parents=True)
        (base / "config.yaml").write_text(json.dumps(config))
        (base / "SOUL.md").write_text(f"Fixture {profile}\n")
        plugin = base / "plugins" / "loopdy"
        plugin.mkdir(parents=True)
        for name in shipped:
            source = args.plugin / name
            if source.is_dir():
                shutil.copytree(source, plugin / name, ignore=shutil.ignore_patterns("__pycache__", ".env"))
            elif source.is_file():
                shutil.copy2(source, plugin / name)
    password = secrets.token_urlsafe(32)
    env = dict(PATH=os.environ["PATH"], HOME=str(home), HERMES_HOME=str(home), TMPDIR=str(root),
               BIGHELP_COMPUTER_SCREEN_PORT=str(screen_port), HERMES_DISABLE_LAZY_INSTALLS="1", BIGHELP_TELEMETRY="0",
               HERMES_DASHBOARD_SESSION_TOKEN=secrets.token_urlsafe(32),
               HERMES_DASHBOARD_BASIC_AUTH_USERNAME="fixture", HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=password,
               HERMES_DASHBOARD_BASIC_AUTH_SECRET=secrets.token_urlsafe(48),
               HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost")
    # Seed the same item IDs in different stores. All subsequent operations
    # use the HTTP endpoints an app sees, with the actual context guard.
    seed = """
from pathlib import Path
from loopdy_plugin.agent_board import BoardStore
for name in ("default", "writer"):
    home = Path.home()
    if name != "default":
        home = home / "profiles" / name
    store = BoardStore(home / "plugin-data" / "loopdy")
    for kind in ("feed", "idea", "goal"):
        store.publish(kind, title=f"{name} {kind}", item_id=f"fixture-{kind}")
"""
    subprocess.run([sys.executable, "-c", seed], cwd=home / "plugins" / "loopdy", env=env, check=True, timeout=90)
    command = [str(args.hermes), "serve", "--host", "127.0.0.1", "--port", str(port), "--isolated", "--skip-build"]
    if args.webapp:
        command = [str(args.hermes), "gateway", "run", "--quiet", "--sessions-only"]
    process = subprocess.Popen(command, cwd=project, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        origin = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("Hermes exited before serving HTTP")
            try:
                ready = httpx.get(origin + "/api/health", timeout=4, trust_env=False).status_code == 200
            except httpx.TransportError:
                ready = False
            if ready:
                yield origin, password, home, env["HERMES_DASHBOARD_SESSION_TOKEN"]
                return
            time.sleep(.2)
        raise TimeoutError("Hermes startup")
    finally:
        process.terminate()
        try:
            process.wait(timeout=45)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        from DirectHermesAuthenticationProbe import wait_for_fixture_gateway
        wait_for_fixture_gateway(home)


class Screen(socketserver.BaseRequestHandler):
    banner = b"RFB 003.008\n"

    def handle(self):
        # No real VNC server, screen data, keyboard or pointer events.
        self.request.settimeout(10)
        self.request.sendall(self.banner)
        if self.request.recv(8) == b"echo":
            self.request.sendall(b"echo")


async def screen(native, origin):
    probe = native.post("computer-screen/observe", {})
    path = "/api/plugins/loopdy/native/computer-screen/ws"
    assert probe["path"] == path
    endpoint = origin.replace("http:", "ws:") + path
    header = probe.get("ticketHeader")
    if "ticketHeader" in probe:
        assert header == "X-Bighelp-Screen-Ticket"
    ticket = probe["ticket"]
    assert len(ticket) == 43 and ticket.isascii() and all(ch.isalnum() or ch in "-_" for ch in ticket)
    url = endpoint if header else endpoint + "?ticket=" + ticket
    headers = {header: ticket} if header else {}
    assert not header or "?" not in url
    route = origin + "/api/webapp/socket-ticket?socket=plugin&plugin=loopdy"
    reply = native.http.post(route)
    if reply.status_code == 200:
        assert reply.json()["plugin"] == "loopdy"
        scheme = "plugin"
    elif reply.status_code == 404 and reply.json().get("detail") == "Webapp plugin tickets are unavailable on this surface":
        reply = native.http.post(origin + "/api/auth/ws-ticket", json={})
        assert reply.status_code == 200, ("native socket ticket", reply.status_code)
        scheme = "gateway"
    else:
        assert (reply.status_code, reply.json().get("detail")) in ((404, "Not Found"), (405, "Method Not Allowed"))
        scheme = None
    if scheme == "plugin" and not header:
        raise RuntimeError("Webapp requires a plugin with screen header support")

    def protocols(minted):
        if not scheme:
            return None
        assert minted.status_code == 200
        value = minted.json()
        if scheme == "plugin":
            assert value["plugin"] == "loopdy"
        assert 0 < value["ttl_seconds"] <= 300
        return [f"hermes-{scheme}-v1", f"hermes-{scheme}-ticket." + value["ticket"]]

    def fresh():
        if not scheme:
            return None
        return protocols(native.http.post(route) if scheme == "plugin"
                         else native.http.post(origin + "/api/auth/ws-ticket", json={}))

    def dial(protocol, screen_headers=headers, address=url):
        return websockets.connect(address, subprotocols=protocol, additional_headers=screen_headers, proxy=None)

    async def reject_host(protocol):
        try:
            async with dial(protocol):
                raise AssertionError("screen accepted without a fresh host ticket")
        except websockets.exceptions.InvalidStatus as exc:
            assert exc.response.status_code == 403

    async def reject_screen(protocol, supplied, address):
        async with dial(protocol, supplied, address) as ws:
            try:
                await asyncio.wait_for(ws.recv(), timeout=10)
                raise AssertionError("invalid or spent screen ticket accepted")
            except websockets.exceptions.ConnectionClosed as exc:
                assert exc.rcvd is not None and exc.rcvd.code == 1008

    if scheme:
        await reject_host(None)
        await reject_host([f"hermes-{scheme}-v1", f"hermes-{scheme}-ticket.invalid"])
    await reject_screen(fresh(), {header: "x" * 43} if header else {},
                        endpoint if header else endpoint + "?ticket=invalid")
    signed = protocols(reply)
    async with dial(signed) as ws:
        if scheme == "plugin":
            assert ws.subprotocol == "hermes-plugin-v1"
        assert await asyncio.wait_for(ws.recv(), timeout=10) == Screen.banner
        await ws.send(b"echo")
        assert await asyncio.wait_for(ws.recv(), timeout=10) == b"echo"
    if scheme:
        await reject_host(signed)
    await reject_screen(fresh(), headers, url)
    report("screen", protocol=scheme or "legacy", header=header, echo=True, wrong_screen_rejected=True,
           screen_replay_rejected=True, host_replay_rejected=True if scheme else None,
           wrong_host_rejected=True if scheme else None)


class Native:
    def __init__(self, http, user="fixture"):
        self.http = http
        full = self.http.get("native/context", headers={"X-Bighelp-Features": "all"})
        assert full.status_code == 200, ("native/context", full.status_code)
        self.tag = full.headers["etag"]
        self.features = full.json()["features"]
        assert full.headers["cache-control"] == "no-store"
        principal = full.json()["principal"]
        if user is None:
            assert principal is None
        else:
            assert principal["userId"] == user
        assert full.json()["servingProfileId"] == "default"
        old = self.http.get("native/context")
        assert old.headers["etag"] == self.tag and old.json()["features"] == self.features[:64]
        report("context", legacy=len(old.json()["features"]), full=len(self.features))

    def post(self, route, body, status=200, tag=None):
        request = uid()
        headers = {"If-Match": self.tag if tag is None else tag, "X-Loopdy-Request-ID": request}
        response = self.http.post("native/" + route, headers=headers, json=body)
        result = response.json()
        assert response.status_code == status, (route, response.status_code, result.get("error", {}).get("code"))
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-loopdy-request-id"] == request
        return result

    def profiles(self):
        missing = self.http.post("native/board/list", json={"agentId": "default"},
                                 headers={"X-Loopdy-Request-ID": uid()})
        assert missing.status_code == 428
        self.post("board/list", {"agentId": "default"}, 412, '"stale"')
        self.post("board/list", {"agentId": "absent"}, 404)
        for profile in ("default", "writer"):
            agent = {"agentId": profile}
            assert self.post("cards/templates/list", agent)["agentId"] == profile
            items = self.post("board/list", agent)["items"]
            assert {row["title"] for row in items} == {f"{profile} {kind}" for kind in ("feed", "idea", "goal")}
            self.post("board/activity", agent)
            self.post("board/approvals", agent)
            body = {"profile": profile, "kind": "soul"}
            assert self.post("core-files/read", body)["text"] == f"Fixture {profile}\n"
        self.post("board/read", {"agentId": "writer", "itemIds": ["fixture-feed"]})
        goal = self.post("board/promote", {"agentId": "writer", "itemId": "fixture-idea"})["item"]
        assert goal["kind"] == "goal"
        read = self.post("board/list", {"agentId": "writer", "kinds": ["feed"]})["items"]
        assert read[0]["read"]
        unchanged = self.post("board/list", {"agentId": "default"})["items"]
        assert len(unchanged) == 3 and all(not item["read"] for item in unchanged)
        writer = {"profile": "writer", "kind": "soul"}
        sha = self.post("core-files/read", writer)["sha256"]
        change = dict(writer, expectedSha256=sha, text="Writer update\n")
        self.post("core-files/write", change)
        self.post("core-files/write", change, 409)
        assert self.post("core-files/read", writer)["text"] == change["text"]
        assert self.post("core-files/read", dict(writer, profile="default"))["text"] == "Fixture default\n"
        self.post("agents/activity", {"agentIds": ["default", "writer"]})
        self.post("agents/today", {"agentId": "writer", "since": time.time() - 60})
        person = {"person": uid()}
        data = dict(person, device=uid(), keys={"bots.layout": {"value": ["writer"], "revision": 1, "baseRevision": 0}})
        self.post("app-state/write", data)
        self.post("app-state/write", data, 409)
        assert self.post("app-state/read", person)["keys"]["bots.layout"]["value"] == ["writer"]
        assert not self.post("app-state/read", {"person": uid()})["keys"]
        one = self.http.get("notifications/capabilities").json()
        two = self.http.get("notifications/capabilities?profile=writer")
        assert two.status_code == 200, ("writer notifications", two.status_code)
        assert one["hostKeyId"] != two.json()["hostKeyId"]
        report("profiles", board=True, files=True, app_state=True, distinct_notification_keys=True)


class Chat:
    def __init__(self, ws):
        self.ws = ws
        self.number = 0
        self.inbox = []

    async def receive(self):
        if not self.inbox:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=90)
            self.inbox.extend(json.loads(line) for line in raw.splitlines() if line.strip())
        return self.inbox.pop(0)

    async def rpc(self, method, params):
        self.number += 1
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.number, "method": method, "params": params}))
        while True:
            msg = await self.receive()
            if msg.get("id") == self.number and "method" not in msg:
                if "error" in msg:
                    raise ValueError(method, msg["error"].get("code"), msg["error"].get("message", "")[:90])
                return msg["result"]

    async def create(self, profile):
        intent = uid()
        try:
            data = await self.rpc("session.create", {"source": "bighelp", "profile": profile,
                                  "idempotency_key": intent, "close_on_disconnect": False})
        except ValueError as error:
            _, code, message = error.args
            if code != 4000 and not (code == 4001 and message.lower().startswith(("invalid_params", "invalid params"))):
                raise
            data = await self.rpc("session.create", {"source": "gui", "profile": profile, "request_id": intent})
        assert data["info"].get("profile_name", profile) == profile
        stored = data.get("stored_session_id") or data["session_key"]
        return {"session_id": data["session_id"], "profile": profile}, stored

    async def turn(self, scope, text, fake=None):
        try:
            await self.rpc("prompt.submit", dict(scope, text=text, submission_id=uid()))
        except ValueError as error:
            _, code, message = error.args
            if code not in (4000, 4001) or "submission_id" not in message:
                raise
            await self.rpc("prompt.submit", dict(scope, text=text))
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            msg = await self.receive()
            params = msg.get("params", {})
            kind = params.get("type", msg.get("method"))
            if kind == "secret.request":
                assert fake and params["session_id"] == scope["session_id"]
                await self.rpc("secret.respond", {"request_id": params["payload"]["request_id"], "value": fake})
            if kind == "secret":
                assert fake and params["session_id"] == scope["session_id"]
                await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"value": fake}}))
            if kind == "message.complete" and params["session_id"] == scope["session_id"]:
                return params.get("payload", {})
        raise TimeoutError("scripted turn")


async def exercise(http, origin, home):
    native = Native(http)
    failed = []

    @contextmanager
    def check(name):
        try:
            yield
        except Exception as error:
            # Report which assertion failed without printing any frames, URLs,
            # secrets or server error text from the profile.
            trace = error.__traceback__
            while trace.tb_next and trace.tb_next.tb_frame.f_code.co_filename == __file__:
                trace = trace.tb_next
            failed.append(name)
            report(name, error=type(error).__name__, line=trace.tb_lineno)

    with check("profiles"):
        native.profiles()
    with check("screen"):
        await screen(native, origin)
    ticket = http.post(origin + "/api/auth/ws-ticket", json={}).json()["ticket"]
    async with websockets.connect(origin.replace("http:", "ws:") + "/api/ws",
                                  subprotocols=["hermes-gateway-v1", "hermes-gateway-ticket." + ticket],
                                  max_size=8_000_000) as ws:
        chat = Chat(ws)
        ready = await chat.receive()
        assert ready.get("params", {}).get("type") == "gateway.ready"
        try:
            await chat.rpc("client.capabilities", {"server_requests": True})
        except ValueError as error:
            if error.args[1] != -32601:  # Older Hermes sends secret.request.
                raise
        with check("secure_input"):
            session, _ = await chat.create("default")
            value = secrets.token_urlsafe(24)
            result = await chat.turn(session, "secure input test", value)
            saved = (home / ".env").is_file() and value in (home / ".env").read_text()
            report("secure_input", saved=saved, unavailable="secure_input_unavailable" in str(result))
            assert saved and result.get("text") == "Secure input fixture: saved."
            assert value not in str(result)
            for database in home.rglob("state.db"):
                with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as db:
                    assert not db.execute("SELECT 1 FROM messages WHERE instr(content, ?) > 0", (value,)).fetchone()
        for profile in ("writer", "default"):
            with check(f"phone_{profile}"):
                assert "native-device-tools-v1" in native.features
                session, stored = await chat.create(profile)
                await phone(native, chat, session, stored)
    if failed:
        raise SystemExit("Failed checks: " + ", ".join(failed))


async def phone(native, chat, scope, stored):
    await chat.turn(scope, "hi")
    channel = {"channelId": uid()}
    fields = dict(channel, agentId=scope["profile"], sessionId=stored, hostId="fixture", deviceId=uid(),
                  authorizationEpoch=1, enabled=["reminders"])
    other = "default" if scope["profile"] == "writer" else "writer"
    native.post("device-tools/connect", dict(fields, agentId=other), 404)
    native.post("device-tools/connect", fields)
    native.post("device-tools/connect", dict(fields, channelId=uid(), deviceId=uid()), 409)
    task = asyncio.create_task(chat.turn(scope, "device access test reminders"))
    answered = False
    try:
        while not task.done():
            await asyncio.sleep(.3)
            feed = native.post("device-tools/poll", dict(channel, after=0))
            if not feed["requests"]:
                continue
            request = feed["requests"][0]["request"]
            assert request["operation"] == "reminders.list"
            assert request["sessionId"] == stored and request["agentId"] == scope["profile"]
            result = {k: request[k] for k in ("version", "requestId", "deviceId", "hostId", "authorizationEpoch",
                                              "sessionId", "agentId", "turnId", "operation")}
            result.update(type="device.tool.result", sentAt=int(time.time()), status="completed", payload={"items": []})
            native.post("device-tools/result", dict(channel, result=dict(result, agentId=other)), 409)
            native.post("device-tools/result", dict(channel, result=result))
            native.post("device-tools/result", dict(channel, result=result), 409)
            answered = True
            break
        response = await task
        report("phone", profile=scope["profile"], answered=answered, unavailable="phone_unavailable" in str(response))
        assert answered and response.get("text") == "Device access fixture: completed, 0 items."
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        native.post("device-tools/close", channel)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes", type=Path, required=True)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--plugin", type=Path, required=True)
    parser.add_argument("--webapp", action="store_true")
    parser.add_argument("--screen-only", action="store_true", help="Check only sign-in, context and screen")
    parser.add_argument("--dashboard-token", action="store_true",
                        help="Only check the screen on a loopback dashboard using a generated session token")
    parser.add_argument("--sessions", choices=["legacy", "gateway"], default="gateway")
    parser.add_argument("--isolation", choices=["in_process", "host"], default="in_process")
    args = parser.parse_args()
    args.hermes = args.hermes.absolute()
    if not __debug__:
        parser.error("Assertions must be enabled")
    if not (args.plugin / "plugin.yaml").is_file() or not (args.app / "Scripts/HostSignInMatrixProbe.py").is_file():
        parser.error("Pass a Bighelp plugin checkout or release and the corresponding app checkout")
    report("fixture", sessions=args.sessions, isolation=args.isolation, webapp=args.webapp,
           screen_only=args.dashboard_token or args.screen_only)
    sys.path.insert(0, str(args.app.resolve() / "Scripts"))
    from HostSignInMatrixProbe import ToolTurnModel
    from DirectHermesAuthenticationProbe import exercise_http
    with ThreadingHTTPServer(("127.0.0.1", 0), ToolTurnModel) as model, \
            socketserver.ThreadingTCPServer(("127.0.0.1", 0), Screen) as screen_server:
        threading.Thread(target=screen_server.serve_forever, daemon=True).start()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory(prefix="gateway-") as temp, \
                    serve(args, Path(temp).resolve(), model.server_port, screen_server.server_address[1]) as fixture:
                origin, password, home, dashboard = fixture
                with httpx.Client(base_url=origin + "/api/plugins/loopdy/", timeout=60, trust_env=False) as http:
                    assert http.get("native/context").status_code == 401
                    if args.dashboard_token:
                        http.headers["X-Hermes-Session-Token"] = dashboard
                        asyncio.run(screen(Native(http, user=None), origin))
                        return
                    _, _, tokens = exercise_http(origin, "fixture", password, public_host="fixture.invalid")
                    report("authentication", pkce=True, refresh=True)
                    http.headers["Authorization"] = "Bearer " + tokens["access_token"]
                    if args.screen_only:
                        asyncio.run(screen(Native(http), origin))
                    else:
                        asyncio.run(exercise(http, origin, home))
        finally:
            model.shutdown()
            screen_server.shutdown()


if __name__ == "__main__":
    main()
