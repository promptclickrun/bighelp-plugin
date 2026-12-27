"""Shopping rows from the current reply only, without an app or browser session."""
import json
from unittest.mock import patch

from test_html_apps import CHAT, OTHER_CHAT, ToolCase
from loopdy_plugin import html_apps, people


class ShoppingReplyTests(ToolCase):
    reply = ("- [Bag](https://shop.example/products/bag) — **£39**\n"
             "2. **[Étui](https://store.example/products/case)** 19,95 €\n"
             "Delivery costs extra.")

    def setUp(self):
        super().setUp()
        self.host.people.set_renders(CHAT, ["html_app", "html_app_products"])

    def finish(self, text, **changes):
        args = dict(platform="bighelp", session_id=CHAT, turn_id="turn-1", response_text=text)
        args.update(changes)
        with patch.object(people, "current_store", lambda: self.host.people), \
                patch.object(html_apps, "current_store") as store, patch("socket.getaddrinfo") as dns:
            result = html_apps.shopping_reply(**args)
            store.assert_not_called()
            dns.assert_not_called()
            return result

    def comparison(self, text, **kwargs):
        result = self.finish(text, **kwargs)
        self.assertTrue(result and result.startswith(text + "\n\n```loopdy-card\n"))
        self.assertIsNone(self.finish(result))
        return json.loads(result.split("```loopdy-card\n")[1].split("\n```")[0])["elements"]["comparison"]

    def test_preserves_caveats_and_prices_without_copying_images_or_opening_a_page(self):
        element = self.comparison(self.reply + "\n![photo](https://images.example/file.jpg)")
        self.assertEqual(element["type"], "text")
        self.assertEqual(element["props"], {"value": {"literal": "Bag — £39\nÉtui — 19,95 €"}})
        self.assertEqual(element["products"], [
            dict(title="Bag", url="https://shop.example/products/bag", price="£39"),
            dict(title="Étui", url="https://store.example/products/case", price="19,95 €")])

    def test_unrelated_links_and_billing_documents_are_never_offers(self):
        for text in ("### Laptop — $999\n[Return policy](https://shop.example/returns)",
                     "### Desk – 99 €\n[View](https://shop.example/products/desk)",
                     "- [Invoice](https://shop.example/invoices/123) — £39",
                     "- [Invoice](https://shop.example/products/invoice) — £39",
                     "- [Laptop](https://shop.example/products/returns) — $999",
                     "- [View](https://shop.example/products/bag) — £39",
                     "- [123](https://shop.example/products/bag) — £39",
                     "- [Bag](https://shop.example/help) — £39",
                     "- [Bag](https://shop.example/products/bag.pdf) — £39"):
            with self.subTest(text=text):
                self.assertIsNone(self.finish(text))

    def test_duplicate_links_cancel_the_entire_comparison(self):
        for host in ("shop.example", "SHOP.example", "SHOP.example:443"):
            for name in ("Bag", "Case"):
                text = self.reply + f"\n- [{name}](https://{host}/products/bag) — £19"
                self.assertIsNone(self.finish(text))

    def test_same_agent_two_chats_and_next_turn_never_share_rows(self):
        for change in (dict(session_id=OTHER_CHAT), dict(turn_id=""), dict(session_id=""), dict(platform="tui")):
            self.assertIsNone(self.finish(self.reply, **change))
        self.comparison(self.reply)
        self.host.people.set_renders(OTHER_CHAT, ["html_app", "html_app_products"])
        other = "- [Cup](https://shop.example/products/cup) — CHF 12.50"
        self.assertEqual([r["title"] for r in self.comparison(other, session_id=OTHER_CHAT)["products"]], ["Cup"])
        self.assertIsNone(self.finish("No offers.", turn_id="turn-2"))
        self.host.people.set_renders(CHAT, ["html_app"])
        self.assertIsNone(self.finish(self.reply))

    def test_overlapping_clients_and_replay_after_downgrade(self):
        # The older client starts a turn, then a different device updates this chat.
        self.host.people.set_renders(CHAT, ["html_app"])
        self.assertIsNone(self.finish(self.reply, turn_id="older"))
        self.host.people.set_renders(CHAT, ["html_app", "html_app_products"])
        element = self.comparison(self.reply, turn_id="older")
        self.host.people.set_renders(CHAT, ["html_app"])
        self.assertIsNone(self.finish(self.reply, turn_id="newer"))
        replay = json.loads(json.dumps(element))
        self.assertEqual(replay["type"], "text")
        self.assertEqual(set(replay["props"]), {"value"})
        self.assertIn("Bag — £39", replay["props"]["value"]["literal"])

    def test_hermes_without_turn_id_keeps_markdown(self):
        self.assertIsNone(self.finish(self.reply, turn_id=None))

    def test_skip_private_ambiguous_and_oversized_input(self):
        for url in ("http://shop.example/a", "https://shop.example/account/orders", "https://localhost/a",
                    "https://shop.example/item?ref=x", "https://user@shop.example/item", "https://shop.local/a",
                    "https://shop.example/a#fragment", "https://127.0.0.1/a", "https://shop.example/%61ccount"):
            self.assertIsNone(self.finish(f"- [Bag]({url}) £39"), url)
        for text in ("- [Bag](https://shop.example/a)", "```md\n" + self.reply + "\n```",
                     self.reply * 2, self.reply + "x" * 24000, "> [Bag](https://shop.example/products/bag) £39",
                     "- [Bag](https://shop.example/a) £39–£45",
                     "\n".join(f"- [Cup](https://shop.example/products/{n}) ¥100" for n in range(6))):
            self.assertIsNone(self.finish(text))

    def test_broken_renderer_leaves_original_message(self):
        with patch.object(html_apps, "render_card", side_effect=ValueError):
            self.assertIsNone(self.finish(self.reply))
