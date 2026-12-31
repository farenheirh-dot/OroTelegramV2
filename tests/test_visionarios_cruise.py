import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from visionarios import (
    VisionariosTradeManager,
    cruise_action_at_100,
    entry_action,
    pending_expired,
)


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
                self.assertEqual(
                    VisionariosTradeManager._load_settings()["pending_expiration_pips"],
                    40.0,
                )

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
                    {
                        "cruise_enabled": False,
                        "max_immediate_entry_pips": 9.0,
                        "pending_expiration_pips": 40.0,
                    },
                )
                self.assertTrue(manager.set_cruise_enabled(True))

    def test_immediate_entry_limit_persists_and_preserves_cruise_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_file = Path(directory) / "visionarios_settings.json"
            manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
            manager.lock = threading.RLock()
            manager.cruise_enabled = False
            manager.max_immediate_entry_pips = 9.0
            with patch("visionarios.CRUISE_SETTINGS_FILE", settings_file):
                self.assertEqual(
                    manager.set_max_immediate_entry_pips("10,5"), 10.5,
                )
                settings = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(settings["max_immediate_entry_pips"], 10.5)
                self.assertEqual(settings["pending_expiration_pips"], 40.0)
                self.assertFalse(settings["cruise_enabled"])
                with self.assertRaises(ValueError):
                    manager.set_max_immediate_entry_pips(15.1)
                with self.assertRaises(ValueError):
                    manager.set_max_immediate_entry_pips(10.55)
                self.assertEqual(manager.max_immediate_entry_pips, 10.5)

    def test_pending_expiration_limit_persists_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_file = Path(directory) / "visionarios_settings.json"
            manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
            manager.lock = threading.RLock()
            manager.cruise_enabled = True
            manager.max_immediate_entry_pips = 9.0
            manager.pending_expiration_pips = 40.0
            with patch("visionarios.CRUISE_SETTINGS_FILE", settings_file):
                self.assertEqual(
                    manager.set_pending_expiration_pips("52,5"), 52.5,
                )
                settings = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(settings["pending_expiration_pips"], 52.5)
                self.assertEqual(settings["max_immediate_entry_pips"], 9.0)
                self.assertTrue(settings["cruise_enabled"])
                with self.assertRaises(ValueError):
                    manager.set_pending_expiration_pips(1000.1)
                with self.assertRaises(ValueError):
                    manager.set_pending_expiration_pips(52.55)
                self.assertEqual(manager.pending_expiration_pips, 52.5)

    def test_entry_action_uses_configured_threshold_and_original_signal_price(self):
        self.assertEqual(
            entry_action("BUY", 2000, 2001.05, 10.5)["kind"], "market",
        )
        pending = entry_action("BUY", 2000, 2001.06, 10.5)
        self.assertEqual(pending["kind"], "limit")
        self.assertEqual(pending["price"], 2000)
        self.assertNotIn("market_relative", pending)
        self.assertEqual(
            entry_action("SELL", 2000, 1998.5, 15)["kind"], "market",
        )
        self.assertEqual(
            entry_action("SELL", 2000, 1998.49, 15)["price"], 2000,
        )

    def test_pending_expiration_remains_40_favorable_pips(self):
        self.assertTrue(pending_expired("BUY", 2000, 2004))
        self.assertTrue(pending_expired("SELL", 2000, 1996))
        self.assertFalse(pending_expired("BUY", 2000, 2003.99))
        self.assertTrue(pending_expired("BUY", 2000, 2005, 50))
        self.assertFalse(pending_expired("BUY", 2000, 2004.99, 50))
        self.assertTrue(pending_expired("SELL", 2000, 1995, 50))
        self.assertFalse(pending_expired("SELL", 2000, 1995.01, 50))

    def test_disabled_cruise_uses_signal_tp_only_at_100_pips_or_more(self):
        self.assertEqual(cruise_action_at_100(True, 80), "cruise")
        self.assertEqual(cruise_action_at_100(False, 100), "signal_tp")
        self.assertEqual(cruise_action_at_100(False, 120), "signal_tp")
        self.assertEqual(cruise_action_at_100(False, 99), "close_at_100")
        self.assertEqual(cruise_action_at_100(False, None), "close_at_100")

    def manage_trade(
        self, *, cruise_enabled, target, market, position_tp=0,
        side="BUY", entry=2000, stage="initial", be_done=True,
        entry_be_published=None, reentry_be_published=None,
        tp_index=1, targets=None,
    ):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.cruise_enabled = cruise_enabled
        manager._promote_filled = Mock()
        manager._modify_leg = Mock(return_value=True)
        manager._close_position_leg = Mock(return_value=True)
        manager._emit = Mock()
        leg = {
            "stage": stage, "ticket": 1, "tp_index": tp_index,
            "signal_tp": target, "tp": target if position_tp else None,
            "sl": entry - 10 if side == "BUY" else entry + 10,
            "be_done": be_done, "cruise": False,
        }
        nowquote = (market, market + 0.02) if side == "BUY" else (market - 0.02, market)
        session = {
            "side": side, "entry": entry,
            "targets": targets if targets is not None else [target] if target is not None else [],
            "symbol": "XAUUSD",
            "initial": [leg] if stage == "initial" else [],
            "reentry_orders": [leg] if stage == "reentry" else [],
            "entry_be_published": entry_be_published,
            "reentry_be_published": reentry_be_published,
        }
        position = SimpleNamespace(
            price_open=entry, identifier=1, ticket=1,
            tp=position_tp, sl=leg["sl"],
        )
        fake_mt5 = SimpleNamespace(
            positions_get=Mock(return_value=[position]),
            symbol_info=Mock(return_value=SimpleNamespace(
                point=0.01, digits=2, trade_stops_level=0, trade_freeze_level=0,
            )),
        )
        with patch("visionarios.mt5", fake_mt5):
            manager._manage_leg(session, leg, nowquote, 0)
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
            leg, ANY, sl=2008.0, tp=0,
        )
        self.assertTrue(leg["cruise"])
        self.assertEqual(leg["cruise_floor"], 2008.0)
        manager._close_position_leg.assert_not_called()

    def test_tp_is_removed_at_ten_pips_before_signal_target(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=2012, market=2011, position_tp=2012,
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, tp=0)
        self.assertTrue(leg["cruise_tp_removed"])
        self.assertEqual(leg["signal_tp"], 2012)
        self.assertFalse(leg["cruise"])

    def test_tp_remains_until_ten_pips_before_signal_target(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=2012, market=2010.89,
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, tp=2012.0)
        self.assertFalse(leg.get("cruise_tp_removed", False))
        self.assertFalse(leg["cruise"])

    def test_sell_uses_ask_and_reentry_uses_its_own_tp(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=2022, market=2023, position_tp=2022,
            side="SELL", entry=2040, stage="reentry",
            reentry_be_published=2030, tp_index=2, targets=[2012, 2022],
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, tp=0)
        self.assertEqual(leg["signal_tp"], 2022)
        self.assertTrue(leg["cruise_tp_removed"])
        self.assertFalse(leg["cruise"])

    def test_no_signal_tp_activates_at_one_hundred_pips_from_fill(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=None, market=2010,
        )

        manager._modify_leg.assert_called_once_with(
            leg, ANY, sl=2010.0, tp=0,
        )
        self.assertEqual(leg["cruise_floor"], 2010.0)
        self.assertTrue(leg["cruise"])

    def test_published_be_moves_sl_to_entry_without_removing_signal_tp(self):
        manager, leg, _session = self.manage_trade(
            cruise_enabled=True, target=2012, market=2002.1,
            position_tp=2012, be_done=False, entry_be_published=2002,
        )

        manager._modify_leg.assert_called_once_with(leg, ANY, sl=2000, tp=None)
        self.assertTrue(leg["be_done"])
        self.assertFalse(leg.get("cruise_tp_removed", False))

    def test_rejected_cruise_sl_retries_only_the_affected_leg_close(self):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.cruise_enabled = True
        manager._promote_filled = Mock()
        manager._modify_leg = Mock(return_value=False)
        manager._close_position_leg = Mock(side_effect=[False, True])
        manager._emit = Mock()
        leg = {
            "stage": "initial", "ticket": 1, "tp_index": 1,
            "signal_tp": 2012, "tp": None, "sl": 1990,
            "be_done": True, "cruise": False,
        }
        other_leg = {
            "stage": "initial", "ticket": 2, "tp_index": 2,
            "signal_tp": 2020, "tp": None, "sl": 1990,
            "be_done": True, "cruise": False,
        }
        session = {
            "side": "BUY", "entry": 2000, "targets": [2012, 2020],
            "symbol": "XAUUSD", "initial": [leg, other_leg],
            "reentry_orders": [], "entry_be_published": 2020,
        }
        position = SimpleNamespace(
            price_open=2000, identifier=1, ticket=1, tp=0, sl=1990,
        )
        lookup = Mock(side_effect=[[position], [position], [position], []])
        fake_mt5 = SimpleNamespace(
            positions_get=lookup,
            symbol_info=Mock(return_value=SimpleNamespace(
                point=0.01, digits=2, trade_stops_level=0, trade_freeze_level=0,
            )),
        )
        with patch("visionarios.mt5", fake_mt5):
            manager._manage_leg(session, leg, (2012, 2012.02), 0)
            manager._manage_leg(session, leg, (2012, 2012.02), 0)
            manager._manage_leg(session, leg, (2012, 2012.02), 0)

        self.assertEqual(manager._modify_leg.call_count, 1)
        self.assertEqual(manager._close_position_leg.call_count, 2)
        self.assertEqual(manager._close_position_leg.call_args_list[0].args[1], leg)
        self.assertEqual(manager._close_position_leg.call_args_list[1].args[1], leg)
        self.assertEqual(leg["exit_reason"], "cruise_protection_failed")
        self.assertNotIn("cruise_force_close_reason", leg)
        self.assertFalse(other_leg.get("cruise_force_close_reason"))


if __name__ == "__main__":
    unittest.main()
