import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from visionarios import VisionariosTradeManager


class ReentryTakeProfitTests(unittest.TestCase):
    def make_trade(self, side, entry, cruise_enabled):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.cruise_enabled = cruise_enabled
        manager._promote_filled = Mock()
        manager._modify_leg = Mock(return_value=True)
        manager._close_position_leg = Mock(return_value=True)
        manager._emit = Mock()

        signal_tp = entry + 20 if side == "BUY" else entry - 20
        leg = {
            "stage": "reentry",
            "ticket": 1,
            "tp_index": 1,
            "signal_tp": signal_tp,
            "tp": signal_tp,
            "sl": entry - 10 if side == "BUY" else entry + 10,
            "be_done": False,
            "cruise": False,
        }
        session = {
            "side": side,
            "entry": entry,
            "reentry": entry,
            "targets": [signal_tp],
            "symbol": "XAUUSD",
            "initial": [],
            "reentry_orders": [leg],
        }
        position = SimpleNamespace(
            price_open=entry,
            identifier=1,
            ticket=1,
            tp=signal_tp,
            sl=leg["sl"],
        )
        fake_mt5 = SimpleNamespace(
            positions_get=Mock(return_value=[position]),
            symbol_info=Mock(return_value=SimpleNamespace(point=0.01, digits=2)),
        )
        return manager, session, leg, position, fake_mt5

    def manage_at_quote(self, manager, session, leg, fake_mt5, quote):
        if session["side"] == "BUY":
            quotes = (quote, quote + 0.02)
        else:
            quotes = (quote - 0.02, quote)
        with patch("visionarios.mt5", fake_mt5):
            manager._manage_leg(session, leg, quotes, 0)

    def test_be_sets_fixed_reentry_target_with_cruise_disabled(self):
        cases = (
            ("BUY", 3980.0, 3984.5, 3990.0, 3980.0),
            ("SELL", 3980.0, 3975.5, 3970.0, 3980.0),
        )
        for side, entry, quote, target, stop in cases:
            with self.subTest(side=side):
                manager, session, leg, _position, fake_mt5 = self.make_trade(
                    side, entry, False,
                )

                self.manage_at_quote(manager, session, leg, fake_mt5, quote)

                manager._modify_leg.assert_called_once_with(
                    leg, session, sl=stop, tp=target,
                )
                self.assertEqual(leg["reentry_tp"], target)
                self.assertEqual(leg["tp"], target)
                self.assertTrue(leg["be_done"])

    def test_cruise_mode_keeps_reentry_tp_open_at_be(self):
        manager, session, leg, _position, fake_mt5 = self.make_trade(
            "BUY", 3980.0, True,
        )

        self.manage_at_quote(manager, session, leg, fake_mt5, 3984.5)

        manager._modify_leg.assert_called_once_with(
            leg, session, sl=3980.0, tp=None,
        )
        self.assertNotIn("reentry_tp", leg)
        self.assertEqual(leg["tp"], leg["signal_tp"])
        self.assertTrue(leg["be_done"])

    def test_reentry_closes_at_its_100_pip_target_with_cruise_disabled(self):
        manager, session, leg, position, fake_mt5 = self.make_trade(
            "BUY", 3980.0, False,
        )
        leg.update({"be_done": True, "reentry_tp": 3990.0, "tp": 3990.0})
        position.tp = 3990.0

        self.manage_at_quote(manager, session, leg, fake_mt5, 3990.0)

        manager._close_position_leg.assert_called_once_with(
            session, leg, "tp",
        )
        self.assertFalse(leg["cruise"])

    def test_cruise_mode_keeps_reentry_tp_until_its_own_buffer(self):
        manager, session, leg, position, fake_mt5 = self.make_trade(
            "BUY", 3980.0, True,
        )
        leg.update({"be_done": True, "tp": None})
        position.tp = 0

        self.manage_at_quote(manager, session, leg, fake_mt5, 3990.0)

        manager._modify_leg.assert_called_once_with(
            leg, session, tp=4000.0,
        )
        manager._close_position_leg.assert_not_called()
        self.assertFalse(leg["cruise"])
        self.assertEqual(leg["tp"], 4000.0)
        self.assertNotIn("reentry_tp", leg)


class VisionariosSequenceOutcomeTests(unittest.TestCase):
    def test_profitable_manual_reentry_is_reported_as_close_after_initial_sl(self):
        legs = [
            {
                "stage": "initial",
                "exit_reason": "sl",
                "realized_profit": -3.0,
                "realized_pips": -30,
            },
            {
                "stage": "reentry",
                "exit_reason": "manual",
                "realized_profit": 2.52,
                "realized_pips": 25,
            },
        ]

        self.assertEqual(
            VisionariosTradeManager._sequence_outcome({}, legs),
            "Cierre",
        )

    def test_manual_reentry_without_profit_does_not_override_initial_sl(self):
        legs = [
            {"stage": "initial", "exit_reason": "sl", "realized_pips": -30},
            {
                "stage": "reentry",
                "exit_reason": "manual",
                "realized_profit": -1.0,
                "realized_pips": -10,
            },
        ]

        self.assertEqual(
            VisionariosTradeManager._sequence_outcome({}, legs),
            "SL",
        )

    def test_mt5_client_closure_is_detected_as_manual(self):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        deal = SimpleNamespace(entry=1, reason=0, time_msc=10)
        fake_mt5 = SimpleNamespace(
            history_deals_get=Mock(return_value=[deal]),
            DEAL_ENTRY_OUT=1,
            DEAL_REASON_SL=5,
            DEAL_REASON_TP=6,
            DEAL_REASON_CLIENT=0,
            DEAL_REASON_MOBILE=1,
            DEAL_REASON_WEB=2,
        )

        with patch("visionarios.mt5", fake_mt5):
            reason = manager._history_reason({"ticket": 123})

        self.assertEqual(reason, "manual")


if __name__ == "__main__":
    unittest.main()
