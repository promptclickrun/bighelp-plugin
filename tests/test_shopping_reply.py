"""Shopping rows from the current reply only, without an app or browser session."""
import json
from unittest.mock import patch

from test_html_apps import CHAT, OTHER_CHAT, ToolCase
from loopdy_plugin import html_apps, people


class ShoppingReplyTests(ToolCase):
    reply = ("- [Bag](https://shop.example/bag) — **£39**\n"
             "2. **[Étui](https://store.example/case)** 19,95 €\n"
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

    def props(self, text, **kwargs):
        result = self.finish(text, **kwargs)
        self.assertTrue(result and result.startswith(text + "\n\n```loopdy-card\n"))
        self.assertIsNone(self.finish(result))
        return json.loads(result.split("```loopdy-card\n")[1].split("\n```")[0])["elements"]["app"]["props"]

    def test_preserves_caveats_and_prices_without_copying_images_or_opening_a_page(self):
        props = self.props(self.reply + "\n![photo](https://images.example/file.jpg)")
        self.assertTrue(props["products_only"])
        self.assertFalse(props["live"] or props["sends_answers"])
        self.assertEqual(props["products"], [
            dict(title="Bag", url="https://shop.example/bag", price="£39"),
            dict(title="Étui", url="https://store.example/case", price="19,95 €")])

    def test_legacy_heading_needs_an_adjacent_product_link_in_the_same_reply(self):
        heading = "### Desk – 99 €"
        link = "[View](https://shop.example/desk)"
        self.assertIsNone(self.finish(heading))
        self.assertIsNone(self.finish(link, turn_id="turn-2"))
        self.assertEqual(self.props(heading + "\n" + link + "  \nNotes")["products"],
                         [dict(title="Desk", url="https://shop.example/desk", price="99 €")])
        self.assertIsNone(self.finish(heading + "\nOther text\n" + link))

    def test_same_agent_two_chats_and_next_turn_never_share_rows(self):
        for change in (dict(session_id=OTHER_CHAT), dict(turn_id=""), dict(session_id=""), dict(platform="tui")):
            self.assertIsNone(self.finish(self.reply, **change))
        self.props(self.reply)
        self.host.people.set_renders(OTHER_CHAT, ["html_app", "html_app_products"])
        other = "- [Cup](https://shop.example/cup) — CHF 12.50"
        self.assertEqual([r["title"] for r in self.props(other, session_id=OTHER_CHAT)["products"]], ["Cup"])
        self.assertIsNone(self.finish("No offers.", turn_id="turn-2"))
        self.host.people.set_renders(CHAT, ["html_app"])
        self.assertIsNone(self.finish(self.reply))

    def test_skip_private_ambiguous_and_oversized_input(self):
        for url in ("http://shop.example/a", "https://shop.example/account/orders", "https://localhost/a",
                    "https://shop.example/item?ref=x", "https://user@shop.example/item", "https://shop.local/a",
                    "https://shop.example/a#fragment", "https://127.0.0.1/a", "https://shop.example/%61ccount"):
            self.assertIsNone(self.finish(f"- [Bag]({url}) £39"), url)
        for text in ("- [Bag](https://shop.example/a)", "```md\n" + self.reply + "\n```",
                     self.reply * 2, self.reply + "x" * 24000, "> [Bag](https://shop.example/bag) £39",
                     "- [Bag](https://shop.example/a) £39–£45",
                     "\n".join(f"- [Cup](https://shop.example/{n}) ¥100" for n in range(6))):
            self.assertIsNone(self.finish(text))

    def test_broken_renderer_leaves_original_message(self):
        with patch.object(html_apps, "render_card", side_effect=ValueError):
            self.assertIsNone(self.finish(self.reply))
