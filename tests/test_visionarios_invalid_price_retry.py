import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from visionarios import (
    PROGRAMMED_ENTRY_THRESHOLD_PIPS,
    VisionariosTradeManager,
    entry_action,
)


class InvalidPriceRetryTests(unittest.TestCase):
    def test_fixed_fifteen_pip_entry_rule_is_symmetric(self):
        cases = (
            ("BUY", 2001.5, "market", None),
            ("BUY", 2001.6, "limit", 2001.5),
            ("BUY", 1999.9, "market", None),
            ("SELL", 1998.5, "market", None),
            ("SELL", 1998.4, "limit", 1998.5),
            ("SELL", 2000.1, "market", None),
        )
        for side, quote, expected_kind, expected_price in cases:
            with self.subTest(side=side, quote=quote):
                decision = entry_action(
                    side, 2000.0, quote, 9.0,
                    pending_price_offset_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
                    market_threshold_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
                )
                self.assertEqual(decision["kind"], expected_kind)
                if expected_price is not None:
                    self.assertAlmostEqual(decision["price"], expected_price)

    def make_manager(self):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.lock = threading.RLock()
        manager.sessions = {}
        manager.max_immediate_entry_pips = 9.0
        manager.cruise_enabled = True
        manager.executor = SimpleNamespace(_fill_mode=Mock(return_value=0))
        manager._emit = Mock()
        manager._save = Mock()
        manager._demo = Mock(return_value=(
            SimpleNamespace(login=123, server="Demo"),
            SimpleNamespace(digits=2),
        ))
        manager._volume_check = Mock()
        return manager

    def make_session(self):
        leg = {
            "stage": "initial",
            "tp_index": 1,
            "tp": 3545.0,
            "signal_tp": 3545.0,
            "sl": 3562.5,
        }
        session = {
            "key": "signal-77",
            "chat_id": -100123,
            "group": "VISIONARIOS VIP",
            "message_id": 77,
            "side": "SELL",
            "symbol": "XAUUSDm",
            "volume": 0.01,
            "account_login": 123,
            "account_server": "Demo",
            "entry": 3555.0,
            "entry_sl": 3562.5,
            "reentry": None,
            "targets": [3545.0],
            "status": "initial_pending",
            "initial": [leg],
            "reentry_orders": [],
            "race_active": False,
        }
        return session, leg

    def test_invalid_price_persists_retry_for_ten_seconds(self):
        manager = self.make_manager()
        session, leg = self.make_session()
        tick = SimpleNamespace(bid=3553.28, ask=3553.56)
        fake_mt5 = SimpleNamespace(
            TRADE_ACTION_PENDING=5,
            ORDER_TYPE_SELL_LIMIT=3,
            ORDER_TYPE_SELL_STOP=5,
            ORDER_TIME_GTC=0,
            ORDER_FILLING_RETURN=2,
            TRADE_RETCODE_DONE=10009,
            TRADE_RETCODE_PLACED=10008,
            TRADE_RETCODE_INVALID_PRICE=10015,
            symbol_info_tick=Mock(return_value=tick),
            last_error=Mock(return_value=(0, "")),
            order_send=Mock(return_value=SimpleNamespace(
                retcode=10015, comment="Invalid price",
            )),
        )

        with patch("visionarios.mt5", fake_mt5), patch("visionarios.log_event"), \
                patch("visionarios.time.time", return_value=100.0):
            result = manager._send_entry(
                session, leg, "XAUUSDm", 0.01, 3553.5,
                pending_expiration_ref=3555.0,
            )

        self.assertIsNone(result)
        self.assertTrue(leg["pending"])
        self.assertTrue(leg["retry_pending"])
        self.assertEqual(leg["retry_count"], 1)
        self.assertEqual(leg["retry_at"], 110.0)
        self.assertEqual(leg["pending_price"], 3553.5)
        self.assertEqual(leg["pending_expiration_ref"], 3555.0)

        with patch("visionarios.mt5", fake_mt5), patch("visionarios.log_event"), \
                patch("visionarios.time.time", return_value=120.0):
            manager._send_entry(
                session, leg, "XAUUSDm", 0.01, 3553.5,
                pending_expiration_ref=3555.0,
            )

        self.assertEqual(leg["retry_count"], 2)
        self.assertEqual(leg["retry_at"], 130.0)

    def test_submit_keeps_invalid_price_signal_pending(self):
        manager = self.make_manager()
        manager._close_session = Mock()

        def queue_retry(_session, leg, *_args, **_kwargs):
            leg.update({
                "pending": True,
                "retry_pending": True,
                "pending_price": 3553.5,
                "retry_at": 110.0,
                "retry_count": 1,
                "volume": 0.01,
            })

        manager._send_entry = Mock(side_effect=queue_retry)
        fake_mt5 = SimpleNamespace(symbol_info_tick=Mock(return_value=SimpleNamespace(
            bid=3553.28, ask=3553.56,
        )))
        signal = {
            "direction": "SELL",
            "entry": 3555.0,
            "entry_sl": 3562.5,
            "reentry": None,
            "reentry_sl": None,
            "tp": [3545.0],
        }

        with patch("visionarios.mt5", fake_mt5), patch("visionarios.log_event"):
            result = manager.submit(
                -100123, "VISIONARIOS VIP", 77, signal, "XAUUSDm", 0.01,
            )

        self.assertIn("Invalid price", result)
        self.assertIn("cada 10 segundos", result)
        self.assertEqual(manager.history_state_for_message(-100123, 77), "pending")
        manager._close_session.assert_not_called()
        manager._send_entry.assert_called_once()

    def test_retry_waits_for_deadline_and_preserves_expert_limit_price(self):
        manager = self.make_manager()
        session, leg = self.make_session()
        leg.update({
            "pending": True,
            "retry_pending": True,
            "retry_at": 110.0,
            "retry_count": 1,
            "pending_price": 3553.5,
            "volume": 0.01,
        })

        def place_limit(_session, retry_leg, _symbol, _volume, pending_price,
                        **_kwargs):
            retry_leg.update({
                "pending": True,
                "retry_pending": False,
                "pending_price": pending_price,
                "ticket": 901,
            })

        manager._send_entry = Mock(side_effect=place_limit)

        self.assertIsNone(manager._retry_pending_entry_leg(
            session, leg, 3553.2, now=109.0,
        ))
        manager._send_entry.assert_not_called()

        result = manager._retry_pending_entry_leg(
            session, leg, 3553.2, now=110.0,
        )

        self.assertEqual(result, "placed")
        self.assertEqual(manager._send_entry.call_args.args[4], 3553.5)
        self.assertFalse(leg["retry_pending"])
        self.assertEqual(leg["ticket"], 901)

        manager._retry_pending_entry_leg(session, leg, 3553.2, now=130.0)
        manager._send_entry.assert_called_once()

    def test_retry_switches_to_market_when_entry_rule_allows_it(self):
        for quote in (3554.0, 3555.1):
            with self.subTest(quote=quote):
                manager = self.make_manager()
                session, leg = self.make_session()
                leg.update({
                    "pending": True,
                    "retry_pending": True,
                    "retry_at": 110.0,
                    "retry_count": 1,
                    "pending_price": 3553.5,
                    "volume": 0.01,
                })

                def place_market(_session, retry_leg, _symbol, _volume,
                                 pending_price, **_kwargs):
                    retry_leg.update({
                        "pending": False,
                        "retry_pending": False,
                        "pending_price": None,
                        "ticket": 902,
                    })

                manager._send_entry = Mock(side_effect=place_market)

                result = manager._retry_pending_entry_leg(
                    session, leg, quote, now=110.0,
                )

                self.assertEqual(result, "placed")
                self.assertIsNone(manager._send_entry.call_args.args[4])

    def test_mobile_cancellation_clears_retry_without_touching_mt5(self):
        manager = self.make_manager()
        session, leg = self.make_session()
        leg.update({
            "pending": True,
            "retry_pending": True,
            "retry_at": 110.0,
            "retry_count": 1,
        })
        fake_mt5 = SimpleNamespace(order_send=Mock())

        with patch("visionarios.mt5", fake_mt5), patch("visionarios.log_event"):
            cancelled = manager._cancel_order(leg)

        self.assertTrue(cancelled)
        self.assertFalse(leg["pending"])
        self.assertFalse(leg["retry_pending"])
        fake_mt5.order_send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
