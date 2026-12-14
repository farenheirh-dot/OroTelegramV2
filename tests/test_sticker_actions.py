import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sticker_actions import find_sticker_action, save_sticker_action
from telegram_listener import recognize_sticker_action


class StickerActionPersistenceTests(unittest.TestCase):
    def test_action_persists_by_document_id_and_file_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sticker = root / "sticker.webp"
            copy = root / "sticker-copy.webp"
            store = root / "actions.json"
            sticker.write_bytes(b"telegram sticker bytes")
            copy.write_bytes(sticker.read_bytes())

            save_sticker_action(str(sticker), 12345, "BUY", store)

            self.assertEqual(find_sticker_action(str(sticker), 12345, store), "BUY")
            self.assertEqual(find_sticker_action(str(copy), None, store), "BUY")

    def test_invalid_action_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            sticker = Path(directory) / "sticker.webp"
            sticker.write_bytes(b"sticker")
            with self.assertRaises(ValueError):
                save_sticker_action(str(sticker), 12345, "HOLD", Path(directory) / "actions.json")

    def test_custom_label_precedes_builtin_tp_recognition(self):
        with patch("telegram_listener.find_sticker_action", return_value="SELL"), \
                patch("telegram_listener.recognize_tp_sticker") as recognize_tp:
            self.assertEqual(recognize_sticker_action("sticker.webp", 1), "SELL")
            recognize_tp.assert_not_called()

    def test_builtin_tp_recognition_remains_a_fallback(self):
        with patch("telegram_listener.find_sticker_action", return_value=None), \
                patch("telegram_listener.recognize_tp_sticker", return_value=2):
            self.assertEqual(recognize_sticker_action("sticker.webp", 1), "TP2")


if __name__ == "__main__":
    unittest.main()

