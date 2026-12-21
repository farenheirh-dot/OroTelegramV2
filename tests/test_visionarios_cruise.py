import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from visionarios import VisionariosTradeManager, cruise_action_at_100


class CruiseModeTests(unittest.TestCase):
    def test_default_and_persisted_preference(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_file = Path(directory) / "visionarios_settings.json"
            with patch("visionarios.CRUISE_SETTINGS_FILE", settings_file):
                self.assertTrue(VisionariosTradeManager._load_cruise_enabled())
                settings_file.write_text(
                    json.dumps({"cruise_enabled": False}), encoding="utf-8",
                )
                self.assertFalse(VisionariosTradeManager._load_cruise_enabled())

    def test_set_preference_persists_and_returns_current_value(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_file = Path(directory) / "visionarios_settings.json"
            manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
            manager.lock = threading.RLock()
            manager.cruise_enabled = True
            with patch("visionarios.CRUISE_SETTINGS_FILE", settings_file):
                self.assertFalse(manager.set_cruise_enabled(False))
                self.assertEqual(
                    json.loads(settings_file.read_text(encoding="utf-8")),
                    {"cruise_enabled": False},
                )
                self.assertTrue(manager.set_cruise_enabled(True))

    def test_disabled_cruise_uses_signal_tp_only_at_100_pips_or_more(self):
        self.assertEqual(cruise_action_at_100(True, 80), "cruise")
        self.assertEqual(cruise_action_at_100(False, 100), "signal_tp")
        self.assertEqual(cruise_action_at_100(False, 120), "signal_tp")
        self.assertEqual(cruise_action_at_100(False, 99), "close_at_100")
        self.assertEqual(cruise_action_at_100(False, None), "close_at_100")

    def manage_trade(self, *, cruise_enabled, target, market, position_tp=0):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.cruise_enabled = cruise_enabled
        manager._promote_filled = Mock()
        manager._modify_leg = Mock(return_value=True)
        manager._close_position_leg = Mock(return_value=True)
        manager._emit = Mock()
        leg = {
            "stage": "initial", "ticket": 1, "tp_index": 1,
            "signal_tp": target, "tp": target if position_tp else None,
            "sl": 1990, "be_done": True, "cruise": False,
        }
        session = {
            "side": "BUY", "entry": 2000, "targets": [target],
            "symbol": "XAUUSD", "initial": [leg], "reentry_orders": [],
        }
        position = SimpleNamespace(
            price_open=2000, identifier=1, ticket=1,
            tp=position_tp, sl=1990,
        )
        fake_mt5 = SimpleNamespace(
            positions_get=Mock(return_value=[position]),
            symbol_info=Mock(return_value=SimpleNamespace(point=0.01)),
        )
        with patch("visionarios.mt5", fake_mt5):
            manager._manage_leg(session, leg, (market, market + 0.02), 0)
        return manager, leg, session

    def test_disabled_cruise_waits_for_signal_tp_of_100_pips_or_more(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=False, target=2012, market=2010,
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, tp=2012.0)
        manager._close_position_leg.assert_not_called()
        self.assertFalse(leg["cruise"])

    def test_disabled_cruise_closes_at_100_when_signal_tp_is_below_100(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=False, target=2008, market=2010,
        )

        manager._close_position_leg.assert_called_once_with(
            ANY, leg, "tp_100",
        )
        self.assertFalse(leg["cruise"])

    def test_disabled_cruise_closes_at_a_signal_tp_above_100(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=False, target=2012, market=2012,
        )

        manager._close_position_leg.assert_called_once_with(
            ANY, leg, "tp",
        )
        self.assertFalse(leg["cruise"])

    def test_disabled_cruise_removes_a_lower_broker_tp_before_100(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=False, target=2008, market=2005,
            position_tp=2008,
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, tp=0)
        manager._close_position_leg.assert_not_called()
        self.assertEqual(leg["signal_tp"], 2008)

    def test_enabled_cruise_still_arms_at_100(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=2008, market=2010,
        )

        manager._modify_leg.assert_called_once_with(
            leg, ANY, sl=2009.0, tp=0,
        )
        self.assertTrue(leg["cruise"])
        manager._close_position_leg.assert_not_called()


if __name__ == "__main__":
    unittest.main()
