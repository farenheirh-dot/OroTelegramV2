import tempfile
import unittest
from pathlib import Path

from group_rules import (
    create_rule,
    empty_store,
    load_group_rules,
    normalize_rule_text,
    resolve_rules,
    save_group_rules,
)


class GroupRuleTests(unittest.TestCase):
    def test_exact_text_ignores_case_whitespace_and_emojis_but_keeps_prices(self):
        rule = create_rule(
            "text", "message", "BUY_IMMEDIATE",
            "🔥 BUY   GOLD at 3500 🚀",
        )

        self.assertEqual(normalize_rule_text("buy\n gold at 3500"), rule["text_key"])
        self.assertEqual(
            normalize_rule_text("BUY\u200d GOLD\u2764\ufe0f"),
            normalize_rule_text("BUY GOLD"),
        )
        self.assertTrue(resolve_rules(
            {"active": True, "rules": [rule]},
            "✨ BUY GOLD AT 3500 🔥",
        )["action"] == "BUY_IMMEDIATE")
        self.assertEqual(
            resolve_rules(
                {"active": True, "rules": [rule]},
                "BUY GOLD AT 3501",
            )["status"],
            "unconfigured",
        )

    def test_reusable_text_rule_matches_variable_prices_and_emoji_noise(self):
        rule = create_rule(
            "text", "group", "BUY_PROGRAMMED",
            "🔥 BUY GOLD\nENTRY: 3500\nSL: 3490\nTP1: 3510\nTP2: 3520\nTP3: Open",
        )
        incoming = (
            "BUY ✨ GOLD\nENTRY: 3512\nSL: 3502\nTP1: 3522\n"
            "TP2: 3532\nTP3: Open"
        )

        result = resolve_rules({"active": True, "rules": [rule]}, incoming)

        self.assertEqual(result["status"], "group_rule")
        self.assertEqual(result["action"], "BUY_PROGRAMMED")

    def test_reusable_text_keeps_non_price_numbers_literal(self):
        rule = create_rule(
            "text", "group", "BUY_PROGRAMMED",
            "SIGNAL 2026-11-27\nBUY GOLD\nSL: 3490\nTP1: 3510\n"
            "TP2: 3520\nTP3: 3530",
        )

        self.assertEqual(
            resolve_rules(
                {"active": True, "rules": [rule]},
                "SIGNAL 2026-11-27\nBUY GOLD\nSL: 3590\nTP1: 3610\n"
                "TP2: 3620\nTP3: 3630",
            )["status"],
            "group_rule",
        )
        self.assertEqual(
            resolve_rules(
                {"active": True, "rules": [rule]},
                "SIGNAL 2026-11-28\nBUY GOLD\nSL: 3590\nTP1: 3610\n"
                "TP2: 3620\nTP3: 3630",
            )["status"],
            "unconfigured",
        )

    def test_conflicting_matches_are_not_resolved_by_rule_order(self):
        first = create_rule("text", "message", "BUY_IMMEDIATE", "BUY GOLD")
        second = create_rule("text", "group", "SELL_IMMEDIATE", "BUY GOLD")

        result = resolve_rules(
            {"active": True, "rules": [first, second]},
            "BUY GOLD",
        )

        self.assertEqual(result["status"], "conflict")
        self.assertIsNone(result["action"])

    def test_matching_rule_in_disabled_profile_is_reported_but_not_activated(self):
        rule = create_rule("text", "message", "BUY_IMMEDIATE", "BUY GOLD")

        result = resolve_rules(
            {"active": False, "rules": [rule]},
            "BUY GOLD",
        )

        self.assertEqual(result["status"], "profile_disabled")
        self.assertEqual(result["action"], "BUY_IMMEDIATE")

    def test_sticker_rule_matches_its_image_content(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "message.webp"
            copy = Path(directory) / "same-sticker.webp"
            different = Path(directory) / "other.webp"
            original.write_bytes(b"sticker bytes")
            copy.write_bytes(b"sticker bytes")
            different.write_bytes(b"different sticker")
            rule = create_rule(
                "sticker", "message", "TP2", sticker_path=original,
            )

            self.assertEqual(
                resolve_rules(
                    {"active": True, "rules": [rule]},
                    sticker_path=copy,
                )["action"],
                "TP2",
            )
            self.assertEqual(
                resolve_rules(
                    {"active": True, "rules": [rule]},
                    sticker_path=different,
                )["status"],
                "unconfigured",
            )

    def test_group_rule_store_round_trips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "group_rules.json"
            store = empty_store()
            rule = create_rule("text", "message", "SELL_IMMEDIATE", "SELL GOLD")
            store["groups"]["-100123"] = {
                "name": "Gold Signals",
                "active": False,
                "rules": [rule],
            }

            save_group_rules(store, path)

            self.assertEqual(load_group_rules(path), store)

    def test_group_rule_store_persists_corrected_signal_capture_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "group_rules.json"
            rule = create_rule(
                "text", "group", "BUY_PROGRAMMED",
                "BUY GOLD SL 3490 TP1 3510 TP2 3520 TP3 3530",
            )
            rule["signal_field_captures"] = {
                "indices": {"sl": 0, "tp1": 1, "tp2": 2, "tp3": 3},
                "tp3_open": False,
            }
            store = empty_store()
            store["groups"]["-100123"] = {
                "name": "Gold Signals",
                "active": True,
                "rules": [rule],
            }

            save_group_rules(store, path)

            self.assertEqual(load_group_rules(path), store)


if __name__ == "__main__":
    unittest.main()

