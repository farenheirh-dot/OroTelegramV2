import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from visionarios import VisionariosTradeManager


class ExpertCancellationTests(unittest.TestCase):
    def make_session(self, message_id, *, status="initial_open", initial=None):
        return {
            "chat_id": -100123,
            "group": "VISIONARIOS VIP",
            "message_id": message_id,
            "created_at": float(message_id),
            "status": status,
            "symbol": "XAUUSDm",
            "account_login": 123,
            "account_server": "Demo",
            "key": f"signal-{message_id}",
            "side": "BUY",
            "entry": 2000.0,
            "targets": [],
            "volume": 0.01,
            "initial": initial or [],
            "reentry_orders": [],
            "race_losers": [],
        }

    def make_manager(self, sessions):
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.lock = threading.RLock()
        manager.sessions = {session["key"]: session for session in sessions}
        manager._close_session = Mock(return_value=True)
        manager._emit = Mock()
        manager._save = Mock()
        return manager

    def test_confirmed_cancellation_closes_an_open_position(self):
        position = SimpleNamespace(
            ticket=901,
            symbol="XAUUSDm",
            type=0,
            volume=0.01,
        )
        leg = {
            "ticket": 901,
            "pending": False,
            "position_id": 901,
            "entry_price": 2000.0,
            "symbol": "XAUUSDm",
            "stage": "initial",
        }
        session = self.make_session(51, initial=[leg])
        manager = VisionariosTradeManager.__new__(VisionariosTradeManager)
        manager.lock = threading.RLock()
        manager.sessions = {session["key"]: session}
        manager.executor = SimpleNamespace(_fill_mode=Mock(return_value=0))
        manager._demo = Mock(return_value=(None, None))
        manager._promote_filled = Mock()
        manager._exit_details = Mock(return_value=None)
        manager._save = Mock()
        manager._emit = Mock()
        tick = SimpleNamespace(bid=1999.9, ask=2000.1)
        info = SimpleNamespace(digits=2)
        fake_mt5 = SimpleNamespace(
            positions_get=Mock(side_effect=[[position], []]),
            symbol_info_tick=Mock(return_value=tick),
            symbol_info=Mock(return_value=info),
            order_send=Mock(return_value=SimpleNamespace(
                retcode=10009, comment="done",
            )),
            TRADE_ACTION_DEAL=1,
            ORDER_TYPE_BUY=0,
            ORDER_TYPE_SELL=1,
            ORDER_TIME_GTC=0,
            POSITION_TYPE_BUY=0,
            TRADE_RETCODE_DONE=10009,
        )

        with patch("visionarios.mt5", fake_mt5), patch("visionarios.log_event"):
            result = manager.cancel_text(
                -100123, "VISIONARIOS VIP", "CANCELEN",
            )

        request = fake_mt5.order_send.call_args.args[0]
        self.assertEqual(request["position"], 901)
        self.assertEqual(request["type"], fake_mt5.ORDER_TYPE_SELL)
        self.assertEqual(request["comment"], "Cancelación del experto")
        self.assertEqual(session["status"], "cancelled")
        self.assertEqual(session["final_cause"], "Cancelación del experto")
        self.assertNotIn("expert_cancel_pending", session)
        self.assertIn("cerré las posiciones", result)
        manager._emit.assert_called_once_with(
            "visionarios_expert_cancelled", session,
            outcome="Cancelación del experto",
        )

    def test_reply_targets_only_the_matching_active_signal(self):
        first = self.make_session(51)
        second = self.make_session(52)
        manager = self.make_manager([first, second])

        result = manager.cancel_text(
            -100123, "VISIONARIOS VIP", "CANCELADA", reply_to=52,
        )

        manager._close_session.assert_called_once_with(
            second, "Cancelación del experto", notify_closures=False,
        )
        self.assertTrue(second["cancel_reentry"])
        self.assertIn("cerré las posiciones", result)

    def test_ambiguous_or_unmatched_reply_does_not_close_another_signal(self):
        first = self.make_session(51)
        second = self.make_session(52)
        manager = self.make_manager([first, second])

        ambiguous = manager.cancel_text(
            -100123, "VISIONARIOS VIP", "CANCELEN",
        )
        unmatched = manager.cancel_text(
            -100123, "VISIONARIOS VIP", "CANCELEN", reply_to=99,
        )

        manager._close_session.assert_not_called()
        self.assertIn("ambigua", ambiguous)
        self.assertIn("no cerré ninguna otra", unmatched)

    def test_expert_cancellation_is_ignored_after_a_leg_reaches_breakeven(self):
        session = self.make_session(
            51,
            initial=[{"pending": False, "be_done": True}],
        )
        manager = self.make_manager([session])

        with patch("visionarios.log_event"):
            result = manager.cancel_text(
                -100123, "VISIONARIOS VIP", "CANCELEN",
            )

        manager._close_session.assert_not_called()
        self.assertNotIn("expert_cancel_pending", session)
        self.assertIn("protegida en BE", result)
        self.assertEqual(
            manager.cancellation_target_message_id(
                -100123, "VISIONARIOS VIP",
            ),
            51,
        )
        self.assertTrue(manager.signal_is_protected(-100123, 51))

    def test_confirmed_cancel_cannot_switch_to_a_different_signal(self):
        original = self.make_session(51)
        manager = self.make_manager([original])
        target_message_id = manager.cancellation_target_message_id(
            -100123, "VISIONARIOS VIP",
        )
        replacement = self.make_session(52)
        manager.sessions = {replacement["key"]: replacement}

        result = manager.cancel_text(
            -100123,
            "VISIONARIOS VIP",
            "CANCELEN",
            expected_message_id=target_message_id,
            require_expected_message_id=True,
        )

        manager._close_session.assert_not_called()
        self.assertIn("ya no está activa", result)

    def test_failed_expert_cancel_retry_is_abandoned_if_signal_reaches_be(self):
        session = self.make_session(
            51,
            initial=[{"pending": False, "be_done": True}],
        )
        session["expert_cancel_pending"] = True
        manager = self.make_manager([session])

        with patch("visionarios.log_event"):
            self.assertTrue(manager._retry_expert_cancellation(session))

        manager._close_session.assert_not_called()
        manager._save.assert_called_once()
        self.assertNotIn("expert_cancel_pending", session)

    def test_failed_cancel_is_persisted_and_retried(self):
        session = self.make_session(51)
        manager = self.make_manager([session])
        manager._close_session.side_effect = [False, True]

        result = manager.cancel_text(
            -100123, "VISIONARIOS VIP", "CANCELADA",
        )

        self.assertTrue(session["cancel_reentry"])
        self.assertTrue(session["expert_cancel_pending"])
        self.assertIn("volveré a intentarlo", result)
        manager._save.assert_called_once()

        self.assertTrue(manager._retry_expert_cancellation(session))
        self.assertEqual(
            manager._emit.call_args,
            (("visionarios_expert_cancelled", session),
             {"outcome": "Cancelación del experto"}),
        )


if __name__ == "__main__":
    unittest.main()
