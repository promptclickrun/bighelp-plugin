"""Browser previews: one chat's running turn sees its own tab, and a saved result stays with its answer."""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_native_api as native
from loopdy_plugin import browser_previews as previews, card_objects, html_apps
from loopdy_plugin.loopdy_cards import BighelpCardError, browser_result_fallback, render_card

NOW = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
CHAT, OTHER = "20261228_100000_aaaaaa", "20261228_100000_bbbbbb"
JPEG = b"\xff\xd8\xff" + b"page" * 40 + b"\xff\xd9"
PAGE = {"url": "https://hotels.example/kyoto/gion?guests=2#rooms", "title": "\N{HORSE FACE} Gion House", "x": 0, "y": 0, "w": 1280,
        "h": 720, "fields": False}


class Browser:
    """Hermes' supervisor registry over a made-up browser that several tasks share."""

    def __init__(self):
        self.pages = {"tab-a": dict(PAGE), "tab-b": {**PAGE, "url": "https://shoes.example/run", "title": "Run"}}
        self.driven = {"task-a": "tab-a", "task-b": "tab-b"}
        self.sent: list[tuple[str, dict]] = []
        self.on_picture = lambda: None

    def get(self, task_id):
        return types.SimpleNamespace(_driven_target_id=self.driven.get(task_id)) if task_id in self.driven else None

    def capture(self, task_id, timeout=10.0):
        return self

    def call(self, method, params=None, *, session_id=None, timeout=None):
        self.sent.append((method, params or {}))
        if method == "Target.attachToTarget":
            return {"result": {"sessionId": params["targetId"]}}
        if method == "Target.detachFromTarget":
            return {"result": {}}
        if session_id not in self.pages:
            raise RuntimeError("No target with given id found")
        if method == "Runtime.evaluate":
            return {"result": {"result": {"value": dict(self.pages[session_id])}}}
        if method == "Page.captureScreenshot":
            self.on_picture()
            return {"result": {"data": base64.b64encode(JPEG + session_id.encode()).decode()}}
        raise AssertionError(method)


class FixtureWatcher(previews.Watcher):
    """Let the real polling threads release SQLite before deleting the temporary profile."""

    def __init__(self):
        super().__init__(seconds=0.01)
        self.workers = []

    def _watch(self, *args):
        self.workers.append(threading.current_thread())
        super()._watch(*args)

    def close(self):
        super().close()
        for worker in self.workers:
            worker.join(timeout=5)
            if worker.is_alive():
                raise AssertionError("Preview watcher outlived its profile")


class PreviewTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.browser = Browser()
        module = types.ModuleType("browser.supervisor")
        module.SUPERVISOR_REGISTRY = self.browser
        package = types.ModuleType("browser")
        package.supervisor = module
        for patcher in (patch.dict(sys.modules, {"browser": package, "browser.supervisor": module}),
                        patch.object(html_apps, "current_home", return_value=self.home),
                        patch.object(html_apps, "_declared", return_value=frozenset({"browser_result"}))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.watcher = FixtureWatcher()
        self.addCleanup(self.watcher.close)
        self.store = previews.store_for_home(self.home)

    def ids(self, chat=CHAT, turn="turn-1", task="task-a", call="call-1", tool="browser_exec"):
        return dict(tool_name=tool, args={}, session_id=chat, turn_id=turn, task_id=task, tool_call_id=call)

    def run_tool(self, **ids):
        self.watcher.tool_began(**self.ids(**ids))
        self.watcher.tool_ended(**self.ids(**ids))

    def live(self, chat=CHAT, call="call-1", until=lambda value: value.get("frameId"), seconds=3.0, known=None):
        deadline = time.monotonic() + seconds
        while True:
            value = self.store.live(chat, call, known)
            if until(value) or time.monotonic() > deadline:
                return value
            time.sleep(0.01)

    @contextmanager
    def settled(self):
        """Let the watcher look a few more times."""
        yield
        time.sleep(0.08)


class LiveTests(PreviewTestCase):
    def test_a_running_turn_shows_the_tab_its_own_tool_drove(self):
        self.run_tool()
        value = self.live()
        self.assertEqual(("live", "Gion House", "hotels.example"), (value["state"], value["title"], value["host"]))
        self.assertTrue(base64.b64decode(value["jpeg"]).endswith(b"tab-a"))
        # Looking never drives the browser.
        self.assertEqual({"Target.attachToTarget", "Runtime.evaluate", "Page.captureScreenshot"},
                         {method for method, _ in self.browser.sent})
        self.assertTrue(all(params["throwOnSideEffect"] for method, params in self.browser.sent
                            if method == "Runtime.evaluate"))

    def test_nothing_is_captured_until_the_app_asks(self):
        with self.settled():
            self.run_tool()
        self.assertEqual([], self.browser.sent)

    def test_another_chat_of_the_same_agent_sees_nothing(self):
        self.run_tool()
        self.run_tool(chat=OTHER, turn="turn-9", task="task-b", call="call-9")
        self.assertTrue(base64.b64decode(self.live()["jpeg"]).endswith(b"tab-a"))
        self.assertEqual({"state": "ended"}, self.store.live(OTHER, "call-1"))
        self.assertEqual({"state": "ended"}, self.store.live(CHAT, "call-9"))
        self.assertTrue(base64.b64decode(self.live(OTHER, "call-9")["jpeg"]).endswith(b"tab-b"))

    def test_a_tab_another_chat_took_over_is_not_shown(self):
        self.run_tool()
        self.assertIsNotNone(self.live()["frameId"])
        # Both chats' tools end up on one tab of a shared browser: the last to drive it has it.
        self.browser.driven["task-b"] = "tab-a"
        self.run_tool(chat=OTHER, turn="turn-9", task="task-b", call="call-9")
        value = self.live(until=lambda value: value["frameId"] is None)
        self.assertEqual((None, "", ""), (value["frameId"], value["title"], value["host"]))
        self.assertNotIn("jpeg", value)

    def test_a_tab_taken_during_the_picture_is_not_shown(self):
        self.run_tool()
        self.browser.on_picture = lambda: self.watcher._drivers.update({"tab-a": OTHER})
        value = self.live(until=lambda _value: False, seconds=0.15)
        self.assertIsNone(value["frameId"])

    def test_an_unknown_tab_is_text(self):
        self.browser.driven["task-a"] = None
        self.run_tool()
        value = self.live(until=lambda _value: False, seconds=0.1)
        self.assertEqual({"state": "live", "title": "", "host": "", "frameId": None}, value)
        self.assertEqual([], self.browser.sent)

    def test_a_private_page_is_text_and_takes_the_last_picture_away(self):
        self.run_tool()
        self.assertIsNotNone(self.live()["frameId"])
        for change in ({"fields": True}, {"url": "https://hotels.example/account/orders"}, {"url": "http://10.0.0.4/admin"},
                       {"url": "https://shop.example/checkout/step-2"}, {"url": "chrome://settings/passwords"}):
            with self.subTest(change):
                self.browser.pages["tab-a"] = {**PAGE, "title": "Secret", **change}
                value = self.live(until=lambda value: value["frameId"] is None)
                self.assertIsNone(value["frameId"])
                self.assertEqual("", value["title"])
                self.browser.pages["tab-a"] = dict(PAGE)
                self.assertIsNotNone(self.live()["frameId"])

    def test_a_page_that_moves_on_during_its_picture_is_not_shown(self):
        self.run_tool()
        self.browser.on_picture = lambda: self.browser.pages["tab-a"].update(url="https://hotels.example/login")
        value = self.live(until=lambda value: value["host"] != "", seconds=1)
        self.assertIsNone(value["frameId"])

    def test_a_closed_tab_is_text(self):
        self.run_tool()
        self.assertIsNotNone(self.live()["frameId"])
        del self.browser.pages["tab-a"]
        self.assertIsNone(self.live(until=lambda value: value["frameId"] is None)["frameId"])

    def test_the_turns_end_takes_its_picture_and_a_new_turn_starts_clean(self):
        self.run_tool()
        self.assertIsNotNone(self.live()["frameId"])
        self.watcher.turn_ended(session_id=CHAT, turn_id="turn-1")
        self.assertEqual({"state": "ended"}, self.store.live(CHAT, "call-1"))
        self.assertNotIn(b"pagepagepage", self.store.path.read_bytes())
        self.run_tool(turn="turn-2", call="call-2")
        self.assertEqual({"state": "ended"}, self.store.live(CHAT, "call-1"))
        self.assertIsNotNone(self.live(call="call-2")["frameId"])

    def test_a_turn_whose_end_nobody_saw_is_over_when_the_next_one_browses(self):
        self.store.began(CHAT, "turn-0", "call-0")
        self.assertEqual("live", self.store.live(CHAT, "call-0")["state"])
        self.store.began(CHAT, "turn-1", "call-1")
        self.assertEqual("ended", self.store.live(CHAT, "call-0")["state"])

    def test_a_picture_the_app_has_is_not_sent_again_and_an_old_one_never(self):
        clock = [1_000.0]
        store = previews.PreviewStore(self.home / "clock", now=lambda: clock[0])
        store.began(CHAT, "turn-1", "call-1")
        store.live(CHAT, "call-1")
        store.show(CHAT, "turn-1", previews.Look(PAGE["url"], "Gion House", False, JPEG))
        first = store.live(CHAT, "call-1")
        self.assertIn("jpeg", first)
        self.assertNotIn("jpeg", store.live(CHAT, "call-1", first["frameId"]))
        clock[0] += previews.WANTED_SECONDS + 1
        self.assertIsNone(store.live(CHAT, "call-1")["frameId"], "From before anyone was watching")

    def test_saved_logins_never_start_a_preview(self):
        self.run_tool(tool="browser_vault")
        self.assertEqual({"state": "ended"}, self.store.live(CHAT, "call-1"))

    def test_the_file_is_the_host_users_only(self):
        self.assertEqual(0o600, self.store.path.stat().st_mode & 0o777)


class ResultTests(PreviewTestCase):
    def show(self, chat=CHAT, **args):
        return previews.show_result({"title": "Gion House", **args}, {"session_id": chat}, now=lambda: NOW, watcher=self.watcher)

    def reply(self, text="Gion House is the best fit.", chat=CHAT, turn="turn-1"):
        return previews.reply_cards(response_text=text, platform="bighelp", session_id=chat, turn_id=turn)

    def card(self, reply):
        return json.loads(reply.split("```loopdy-card\n", 1)[1].split("\n```", 1)[0]) if "```loopdy-card" in reply else None

    def setUp(self):
        super().setUp()
        context = patch.object(html_apps.tool_session, "session_id", side_effect=lambda context, _name: context["session_id"])
        context.start()
        self.addCleanup(context.stop)
        self.run_tool()

    def test_a_result_goes_under_its_own_turns_answer_once(self):
        value = self.show(summary="Quiet, near the river. ¥18,000 a night.")
        self.assertTrue(value["picture"])
        self.assertIsNone(self.reply(turn="turn-0"), "Another turn's answer")
        self.assertIsNone(self.reply(chat=OTHER))
        text = "**Gion House** is the best fit.\n\n- Breakfast costs extra."
        reply = self.reply(text)
        self.assertTrue(reply.startswith(text + "\n\n"), "The answer's words stay as they are")
        self.assertIn(value["result_id"], reply)
        self.assertNotIn(base64.b64encode(JPEG).decode()[:40], reply, "The picture isn't in the chat")
        self.assertIsNone(self.reply(), "Once")

    def test_the_picture_outlives_the_tab_and_the_turn(self):
        value = self.show()
        self.browser.pages.clear()
        self.watcher.turn_ended(session_id=CHAT, turn_id="turn-1")
        self.assertTrue(self.store.picture(value["result_id"]).endswith(b"tab-a"))

    def test_two_results_of_one_turn_are_two_cards(self):
        first, second = self.show(), self.show(title="Pontocho Inn", url="https://hotels.example/pontocho")
        self.assertNotEqual(first["result_id"], second["result_id"])
        self.assertFalse(second["picture"], "The page that's open isn't the page this card opens")
        reply = self.reply()
        self.assertIn(first["result_id"], reply)
        self.assertIn(second["result_id"], reply)

    def test_a_private_page_keeps_no_link_and_no_picture(self):
        self.browser.pages["tab-a"] = {**PAGE, "url": "https://hotels.example/account/bookings/991"}
        value = self.show(title="Your booking")
        self.assertFalse(value["picture"])
        reply = self.reply()
        self.assertNotIn("bookings/991", reply)
        self.assertIn("hotels.example", reply)

    def test_another_chats_tab_is_never_saved(self):
        self.browser.driven["task-b"] = "tab-a"
        self.run_tool(chat=OTHER, turn="turn-9", task="task-b", call="call-9")
        with self.assertRaises(previews.PreviewError) as refused:
            self.show()
        self.assertEqual("no_page", refused.exception.code)

    def test_a_closed_tab_still_keeps_a_text_result(self):
        self.browser.pages.clear()
        value = self.show(url="https://hotels.example/kyoto/gion")
        self.assertFalse(value["picture"])

    def test_an_app_that_cannot_draw_results_gets_none(self):
        with patch.object(html_apps, "_declared", return_value=frozenset({"html_app"})):
            with self.assertRaises(previews.PreviewError):
                self.show()

    def test_bad_arguments_are_refused(self):
        for args in ({"title": ""}, {"url": "http://hotels.example"}, {"url": "https://127.0.0.1/x"}, {"picture": "yes"},
                     {"items": []}, {"items": [{"title": "One", "url": "https://localhost/x"}]}, {"extra": 1},
                     {"items": [{"title": "One", "url": "https://hotels.example/1"}] * 2}):
            with self.subTest(args), self.assertRaises((previews.PreviewError, BighelpCardError)):
                self.show(**args)

    def test_shopping_rows_and_results_share_the_one_rewrite(self):
        self.show()
        offer = "- [Canvas bag](https://shop.example/products/canvas) — £39"
        with patch.object(html_apps, "_declared", return_value=frozenset({"html_app", "html_app_products", "browser_result"})):
            reply = self.reply(offer)
        self.assertTrue(reply.startswith(offer))
        self.assertIn('"products"', reply)
        self.assertIn('"browser_result"', reply)

    def test_only_the_newest_results_keep_their_pictures(self):
        with patch.object(previews, "MAX_RESULTS", 2):
            ids = []
            for number in range(3):
                self.run_tool(turn=f"turn-{number + 1}", call=f"call-{number}")
                ids.append(self.show()["result_id"])
        with self.assertRaises(html_apps.AppError):
            self.store.picture(ids[0])
        self.assertTrue(self.store.picture(ids[2]))


class CardTests(unittest.TestCase):
    RESULT = {"result_id": "r_" + "1" * 32, "title": "Kyoto stays", "host": "hotels.example", "picture": False,
              "saved_at": "2026-12-28T10:00:00Z", "items": [
                  {"title": "Gion House", "url": "https://hotels.example/gion", "detail": "¥18,000"},
                  {"title": "Pontocho Inn", "url": "https://hotels.example/pontocho"}]}

    def document(self, **changes):
        element = {"type": "text", "children": [], "browser_result": self.RESULT,
                   "props": {"value": {"literal": browser_result_fallback(self.RESULT)}}, **changes}
        return {"schema": "loopdy.card", "version": 1, "title": "Kyoto stays", "spoken_summary": "Kyoto stays",
                "data_sources": [], "root": "browser_result", "elements": {"browser_result": element}}

    def test_older_apps_read_the_same_facts_as_text(self):
        self.assertEqual("Kyoto stays\nhotels.example\nGion House — ¥18,000\nPontocho Inn", browser_result_fallback(self.RESULT))
        render_card(self.document(), now=NOW, allow_apps=True)

    def test_an_agents_own_card_cannot_hold_one(self):
        with self.assertRaises(BighelpCardError):
            render_card(self.document(), now=NOW)

    def test_the_text_must_say_what_the_card_says(self):
        with self.assertRaises(BighelpCardError):
            render_card(self.document(props={"value": {"literal": "Something else"}}), now=NOW, allow_apps=True)


class RouteTests(unittest.TestCase):
    context, headers = native.NativeAPITests.context, native.NativeAPITests.headers

    def setUp(self):
        native.NativeAPITests.setUp(self)
        self.store = previews.store_for_home(self.home / "profiles" / "research")

    def route(self, operation, body, agent="research", **options):
        return self.client.post(native.PREFIX + "/browser-previews/" + operation, headers=self.headers(),
                                json={"agentId": agent, **body}, **options)

    def test_live_needs_the_chat_and_its_own_tool_call(self):
        self.assertIn(previews.CAPABILITY, self.context().json()["features"])
        self.store.began(CHAT, "turn-1", "call-1")
        self.route("live", {"sessionId": CHAT, "toolCallId": "call-1"})
        self.store.show(CHAT, "turn-1", previews.Look(PAGE["url"], "Gion House", False, JPEG))
        value = self.route("live", {"sessionId": CHAT, "toolCallId": "call-1"}).json()
        self.assertEqual(JPEG, base64.b64decode(value["jpeg"]))
        for body in ({"sessionId": OTHER, "toolCallId": "call-1"}, {"sessionId": CHAT, "toolCallId": "call-2"}):
            self.assertEqual({"state": "ended"}, self.route("live", body).json())
        self.assertEqual({"state": "ended"},
                         self.route("live", {"sessionId": CHAT, "toolCallId": "call-1"}, agent="default").json())
        self.assertGreaterEqual(self.route("live", {"toolCallId": "call-1"}).status_code, 400)

    def test_a_chat_can_say_it_draws_everything(self):
        names = sorted(card_objects.DECLARABLE)
        self.assertGreater(len(names), 8)
        response = self.client.post(native.PREFIX + "/people/speaking", headers=self.headers(), json={
            "agentId": "research", "sessionId": CHAT, "personId": "11111111-1111-4111-8111-111111111111",
            "name": "Sam", "renders": names})
        self.assertEqual(200, response.status_code, response.text)
        from loopdy_plugin.people import store_for_profile
        self.assertEqual(frozenset(names), frozenset(store_for_profile("research").renders(CHAT)))

    def test_a_picture_by_its_id(self):
        card = {"result_id": "r_" + "2" * 32}
        self.store.save(CHAT, "turn-1", card, JPEG)
        response = self.route("picture", {"resultId": card["result_id"]})
        self.assertEqual(JPEG, base64.b64decode(response.json()["jpeg"]))
        self.assertEqual("no-store", response.headers["cache-control"])
        missing = self.route("picture", {"resultId": "r_" + "3" * 32})
        self.assertEqual((404, "result_not_found"), (missing.status_code, missing.json()["error"]["code"]))
        self.assertEqual(404, self.route("picture", {"resultId": card["result_id"]}, agent="default").status_code)


if __name__ == "__main__":
    unittest.main()
