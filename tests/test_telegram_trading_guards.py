import threading
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from telegram_trading import TelegramTradeExecutor


class TelegramTradingGuardTests(unittest.TestCase):
    def setUp(self):
        self.executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        self.executor.lock = threading.RLock()
        with self.executor._using_group(1001):
            self.executor.state = {
                "active": True,
                "pending": False,
                "chat_id": 1001,
                "side": "BUY",
                "awaiting_details": False,
            }

    def test_invalid_stop_uses_fallback_when_targets_are_ordered(self):
        info = SimpleNamespace(
            volume_min=0.01, volume_max=1.0, volume_step=0.01, digits=2,
        )
        cases = (
            ("BUY", 3570, [3565, 3570, 3575]),
            ("SELL", 3530, [3535, 3530, 3525]),
        )

        for side, stop, targets in cases:
            with self.subTest(side=side):
                result = self.executor._validate_signal(
                    {"direction": side, "sl": stop, "tp": targets},
                    0.01, info,
                )
                self.assertEqual(result[0], side)
                self.assertEqual(result[1], float(stop))
                self.assertTrue(result[3])

    def test_fallback_stop_is_ten_price_units_from_entry(self):
        info = SimpleNamespace(digits=2)

        self.assertEqual(
            self.executor._fallback_stop("BUY", 3550, info), 3540,
        )
        self.assertEqual(
            self.executor._fallback_stop("SELL", 3550, info), 3560,
        )

    def test_demo_inspection_initializes_balance_snapshot(self):
        account = SimpleNamespace(balance=5000, currency="USD", server="Demo", login=123)
        info = SimpleNamespace()
        self.executor.lock = threading.RLock()
        self.executor.balance_callback = Mock()
        self.executor._demo = Mock(return_value=(account, info))
        self.executor._volume_check = Mock()

        self.executor.inspect_demo("XAUUSDm", 0.01)

        self.executor.balance_callback.assert_called_once_with(5000.0, "USD")

    def test_open_sequence_adjusts_fallback_sl_to_each_actual_fill(self):
        info = SimpleNamespace(digits=2)
        positions = [
            SimpleNamespace(ticket=1, identifier=1, price_open=3550, tp=3565),
            SimpleNamespace(ticket=2, identifier=2, price_open=3550.2, tp=3570),
            SimpleNamespace(ticket=3, identifier=3, price_open=3549.8, tp=3575),
        ]
        self.executor.state = {}
        self.executor.notification_callback = Mock()
        account = SimpleNamespace(currency="USD")
        self.executor._demo = Mock(return_value=(account, info))
        self.executor._volume_check = Mock()
        self.executor._save = Mock()
        self.executor._open_one = Mock(side_effect=[
            (position, 3540) for position in positions
        ])
        self.executor._set_position_stop = Mock()
        fake_mt5 = Mock()
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(ask=3550, bid=3550)
        fake_mt5.positions_get.return_value = ()

        with patch("telegram_trading.mt5", fake_mt5):
            result = self.executor._open_sequence(
                "BUY", 0.01, "XAUUSDm", 55, 1001,
                3560, [3565, 3570, 3575], fallback_sl=True,
            )

        self.assertIn("SL RESPALDO 10", result)
        self.assertEqual(
            [order["sl"] for order in self.executor.state["orders"]],
            [3540, 3540.2, 3539.8],
        )
        self.assertEqual(self.executor._set_position_stop.call_count, 2)

    def test_open_sequence_coexists_with_positions_tracked_to_another_group(self):
        account = SimpleNamespace(currency="USD")
        info = SimpleNamespace(digits=2)
        positions = [
            SimpleNamespace(
                ticket=11, magic=71212417, symbol="XAUUSDm",
                type=0, comment="OTGABCD1", time=1,
            ),
        ]
        self.executor._states = {
            "1001": {"active": True, "chat_id": 1001, "tickets": [11]},
        }
        self.executor._demo = Mock(return_value=(account, info))
        self.executor._volume_check = Mock()
        self.executor._save = Mock()
        self.executor.notification_callback = Mock()
        self.executor._open_one = Mock(side_effect=lambda *args, **kwargs: (
            self._append_test_position(positions, 12 + len(positions)),
            3540,
        ))
        fake_mt5 = Mock()
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(ask=3550, bid=3550)
        fake_mt5.positions_get.side_effect = lambda symbol: tuple(positions)

        with patch("telegram_trading.mt5", fake_mt5):
            with self.executor._using_group(2002):
                result = self.executor._open_sequence(
                    "BUY", 0.01, "XAUUSDm", 55, 2002,
                    3540, [3560, 3570, 3580],
                )

        self.assertIn("DEMO · BUY 3/3", result)
        self.assertEqual(self.executor.state_for_group(1001)["tickets"], [11])
        self.assertEqual(self.executor.state_for_group(2002)["tickets"], [13, 14, 15])
        self.assertEqual(len(positions), 4)

    @staticmethod
    def _append_test_position(positions, ticket):
        position = SimpleNamespace(
            ticket=ticket, identifier=ticket, magic=71212417,
            symbol="XAUUSDm", type=0, comment=f"OTG{ticket}",
            time=ticket, price_open=3550, tp=0,
        )
        positions.append(position)
        return position

    def test_invalid_target_order_is_still_rejected(self):
        info = SimpleNamespace(
            volume_min=0.01, volume_max=1.0, volume_step=0.01, digits=2,
        )

        with self.assertRaisesRegex(RuntimeError, "TP1<TP2<TP3"):
            self.executor._validate_signal(
                {"direction": "BUY", "sl": 3540, "tp": [3570, 3560, 3580]},
                0.01, info,
            )

    def test_tp3_open_is_a_complete_valid_signal_without_a_fixed_tp(self):
        info = SimpleNamespace(
            volume_min=0.01, volume_max=1.0, volume_step=0.01, digits=2,
        )

        side, stop, targets, fallback_sl = self.executor._validate_signal(
            {
                "direction": "BUY", "sl": 3490,
                "tp": [3510, 3520, None], "tp3_open": True,
            },
            0.01, info,
        )

        self.assertEqual(side, "BUY")
        self.assertEqual(stop, 3490)
        self.assertEqual(targets, [3510, 3520, None])
        self.assertFalse(fallback_sl)
        self.assertTrue(self.executor._is_complete_signal({
            "sl": 3490, "tp": [3510, 3520, None], "tp3_open": True,
        }))

    def test_cruise_sl_can_retrace_but_respects_level_specific_floors(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        executor.state = {
            "active": True,
            "stage": 1,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "tp": [3481, 3520, 3530],
            "orders": [
                {"ticket": 2, "tp_level": 2, "sl": 3497, "tp": 3520},
                {"ticket": 3, "tp_level": 3, "sl": 3497, "tp": 3530},
            ],
        }
        positions = (
            SimpleNamespace(ticket=2, price_open=3480, sl=3497, tp=3520),
            SimpleNamespace(ticket=3, price_open=3480, sl=3497, tp=3530),
        )
        executor._positions = Mock(return_value=positions)
        executor._cruise_atr = Mock(return_value=2.0)
        executor._save = Mock()
        fake_mt5 = Mock()
        fake_mt5.TIMEFRAME_M5 = 5
        fake_mt5.TRADE_ACTION_SLTP = 6
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(bid=3482, ask=3482.2)
        fake_mt5.symbol_info.return_value = SimpleNamespace(
            digits=2, point=0.01, trade_stops_level=0,
        )
        fake_mt5.order_send.return_value = SimpleNamespace(
            retcode=10009, comment="ok",
        )

        with patch("telegram_trading.mt5", fake_mt5):
            executor._manage_cruise_locked()

        requests = {
            call.args[0]["position"]: call.args[0]
            for call in fake_mt5.order_send.call_args_list
        }
        self.assertEqual(requests[2]["sl"], 3480.0)
        self.assertEqual(requests[3]["sl"], 3481.0)
        self.assertEqual(requests[2]["tp"], 3520)
        self.assertEqual(requests[3]["tp"], 3530)

    def test_cruise_atr_uses_fourteen_closed_m5_ranges(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        fake_mt5 = Mock()
        fake_mt5.TIMEFRAME_M5 = 5
        fake_mt5.copy_rates_from_pos.return_value = [
            {"close": 100 + index, "high": 101 + index, "low": 99 + index}
            for index in range(15)
        ]

        with patch("telegram_trading.mt5", fake_mt5):
            atr = executor._cruise_atr("XAUUSDm")

        self.assertEqual(atr, 2.0)
        fake_mt5.copy_rates_from_pos.assert_called_once_with("XAUUSDm", 5, 1, 15)

    def test_tp3_open_gets_mobile_tp_after_tp2(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        executor.state = {
            "active": True,
            "stage": 2,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "tp": [3490, 3520, None],
            "tp3_open": True,
            "orders": [
                {"ticket": 3, "tp_level": 3, "sl": 3490, "tp": None},
            ],
        }
        executor._positions = Mock(return_value=(
            SimpleNamespace(ticket=3, price_open=3480, sl=3490, tp=0),
        ))
        executor._cruise_atr = Mock(return_value=2.0)
        executor._save = Mock()
        fake_mt5 = Mock()
        fake_mt5.TRADE_ACTION_SLTP = 6
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(bid=3500, ask=3500.2)
        fake_mt5.symbol_info.return_value = SimpleNamespace(
            digits=2, point=0.01, trade_stops_level=0,
        )
        fake_mt5.order_send.return_value = SimpleNamespace(
            retcode=10009, comment="ok",
        )

        with patch("telegram_trading.mt5", fake_mt5):
            executor._manage_cruise_locked()

        request = fake_mt5.order_send.call_args.args[0]
        self.assertEqual(request["sl"], 3497.0)
        self.assertEqual(request["tp"], 3504.0)

    def test_sell_cruise_keeps_tp1_as_floor_while_sl_retraces(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        executor.state = {
            "active": True,
            "stage": 1,
            "side": "SELL",
            "symbol": "XAUUSDm",
            "tp": [3510, 3500, 3490],
            "orders": [
                {"ticket": 3, "tp_level": 3, "sl": 3503, "tp": 3490},
            ],
        }
        executor._positions = Mock(return_value=(
            SimpleNamespace(ticket=3, price_open=3520, sl=3503, tp=3490),
        ))
        executor._cruise_atr = Mock(return_value=2.0)
        executor._save = Mock()
        fake_mt5 = Mock()
        fake_mt5.TRADE_ACTION_SLTP = 6
        fake_mt5.TRADE_RETCODE_DONE = 10009
        fake_mt5.symbol_info_tick.return_value = SimpleNamespace(bid=3507.8, ask=3508)
        fake_mt5.symbol_info.return_value = SimpleNamespace(
            digits=2, point=0.01, trade_stops_level=0,
        )
        fake_mt5.order_send.return_value = SimpleNamespace(
            retcode=10009, comment="ok",
        )

        with patch("telegram_trading.mt5", fake_mt5):
            executor._manage_cruise_locked()

        request = fake_mt5.order_send.call_args.args[0]
        self.assertEqual(request["sl"], 3510.0)
        self.assertEqual(request["tp"], 3490)

    def test_mt5_profit_reader_sums_exit_profit_without_costs(self):
        fake_mt5 = Mock()
        fake_mt5.DEAL_ENTRY_OUT = 1
        fake_mt5.DEAL_ENTRY_OUT_BY = 2
        fake_mt5.history_deals_get.return_value = [
            SimpleNamespace(entry=0, profit=0, commission=-0.2, swap=-0.1),
            SimpleNamespace(entry=1, profit=7.25, commission=-0.2, swap=-0.1),
            SimpleNamespace(entry=2, profit=2.75, commission=-0.2, swap=-0.1),
        ]

        with patch("telegram_trading.mt5", fake_mt5):
            profit = self.executor._realized_gross_by_position_ids([45])

        self.assertEqual(profit, {45: 10.0})

    def test_mt5_pip_reader_volume_weights_partial_exit_prices(self):
        self.executor.state = {
            "side": "BUY",
            "orders": [{"ticket": 45, "position_id": 45, "entry_price": 3500.0}],
        }
        fake_mt5 = Mock()
        fake_mt5.DEAL_ENTRY_IN = 0
        fake_mt5.DEAL_ENTRY_OUT = 1
        fake_mt5.DEAL_ENTRY_OUT_BY = 2
        fake_mt5.history_deals_get.return_value = [
            SimpleNamespace(entry=0, price=3500.0, volume=0.02),
            SimpleNamespace(entry=1, price=3501.0, volume=0.01),
            SimpleNamespace(entry=1, price=3502.0, volume=0.01),
        ]

        with patch("telegram_trading.mt5", fake_mt5):
            pips = self.executor._realized_pips_by_position_ids([45])

        self.assertAlmostEqual(pips, 15.0)

    def test_breakeven_profit_is_zero_in_the_sequence_total(self):
        self.executor.state = {
            "currency": "USD",
            "orders": [
                {"ticket": 1, "position_id": 1, "exit_kind": "TP"},
                {"ticket": 2, "position_id": 2, "exit_kind": "BE"},
            ],
        }
        self.executor._realized_gross_by_position_ids = Mock(
            return_value={1: 12.5, 2: -0.3},
        )
        event = {}

        self.executor._attach_profit_details(event, [2], sequence_closed=True)

        self.assertEqual(event["closed_order_profit"], 0)
        self.assertEqual(event["gross_profit"], 12.5)

    def test_missing_mt5_does_not_interrupt_profit_event_generation(self):
        event = {}
        with patch("telegram_trading.mt5", None):
            self.executor._attach_profit_details(event, [1], sequence_closed=True)

        self.assertIn("MT5 no está disponible", event["pnl_error"])
        self.assertNotIn("gross_profit", event)

    def test_final_breakeven_stage_requires_all_remaining_orders_at_be(self):
        self.executor.state = {
            "stage": 1,
            "orders": [
                {"tp_level": 1, "exit_kind": "TP"},
                {"tp_level": 2, "exit_kind": "BE"},
                {"tp_level": 3, "exit_kind": "BE"},
            ],
        }

        self.assertEqual(self.executor._final_breakeven_stage(), 1)

        self.executor.state["orders"][2]["exit_kind"] = "SL"
        self.assertEqual(self.executor._final_breakeven_stage(), 0)

    def test_signal_from_another_group_can_start_its_own_sequence(self):
        with patch.object(self.executor, "_refresh_active_sequence_locked"), \
                patch.object(self.executor, "_open_sequence") as open_sequence:
            open_sequence.return_value = "opened"
            result = self.executor.process_signal_message(
                None, "SELL", 0.01, "XAUUSD", 55, 2002,
            )

        self.assertEqual(result, "opened")
        open_sequence.assert_called_once_with(
            "SELL", 0.01, "XAUUSD", 55, 2002,
        )
        self.assertTrue(self.executor.state_for_group(1001)["active"])

    def test_tp_from_another_group_is_rejected(self):
        with patch.object(self.executor, "_demo") as demo:
            result = self.executor.process_tp(1, 2002)

        self.assertIn("no hay una secuencia activa", result)
        demo.assert_not_called()
        self.assertEqual(self.executor.state_for_group(1001).get("stage", 0), 0)

    def test_tp_sticker_advances_only_the_matching_group(self):
        self.executor._states = {
            "1001": {
                "active": True, "stage": 0, "chat_id": 1001,
                "symbol": "XAUUSDm", "tickets": [1, 2, 3],
            },
            "2002": {
                "active": True, "stage": 0, "chat_id": 2002,
                "symbol": "XAUUSDm", "tickets": [4, 5, 6],
            },
        }
        self.executor._demo = Mock()
        self.executor._sync_market_targets_locked = Mock(return_value=None)

        def apply_tp(level, market_closed=False):
            self.executor.state["stage"] = level
            return f"TP{level} aplicado"

        self.executor._apply_tp_locked = Mock(side_effect=apply_tp)

        result = self.executor.process_tp(1, 1001)

        self.assertIn("TP1 aplicado", result)
        self.assertEqual(self.executor.state_for_group(1001)["stage"], 1)
        self.assertEqual(self.executor.state_for_group(2002)["stage"], 0)

    def test_market_poll_processes_each_active_group_state(self):
        self.executor._states = {
            "1001": {"active": True, "chat_id": 1001},
            "2002": {"active": True, "chat_id": 2002},
        }
        processed_groups = []

        def poll_group(_allow_pending_entry):
            group_id = self.executor.state["chat_id"]
            processed_groups.append(group_id)
            return f"TP check {group_id}"

        self.executor._poll_market_tps_for_group = Mock(side_effect=poll_group)

        result = self.executor.poll_market_tps()

        self.assertEqual(processed_groups, [1001, 2002])
        self.assertIn("Grupo 1001: TP check 1001", result)
        self.assertIn("Grupo 2002: TP check 2002", result)

    def test_positions_are_filtered_to_the_selected_groups_tickets(self):
        positions = [
            SimpleNamespace(ticket=1, magic=71212417),
            SimpleNamespace(ticket=2, magic=71212417),
        ]
        fake_mt5 = Mock()
        fake_mt5.positions_get.return_value = positions
        self.executor._states = {
            "1001": {"active": True, "tickets": [1]},
            "2002": {"active": True, "tickets": [2]},
        }

        with patch("telegram_trading.mt5", fake_mt5):
            with self.executor._using_group(1001):
                group_one = self.executor._positions("XAUUSDm")
            with self.executor._using_group(2002):
                group_two = self.executor._positions("XAUUSDm")

        self.assertEqual([position.ticket for position in group_one], [1])
        self.assertEqual([position.ticket for position in group_two], [2])

    def test_group_states_are_saved_and_restored_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            app_dir = Path(directory)
            state_file = app_dir / "trade_state.json"
            with patch("telegram_trading.APP_DIR", app_dir), \
                    patch("telegram_trading.STATE_FILE", state_file):
                executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
                executor._states = {
                    "1001": {"active": True, "chat_id": 1001, "tickets": [11]},
                    "2002": {"active": True, "chat_id": 2002, "tickets": [22]},
                }
                executor._save()
                restored = TelegramTradeExecutor()

            self.assertEqual(restored.state_for_group(1001)["tickets"], [11])
            self.assertEqual(restored.state_for_group(2002)["tickets"], [22])

    def test_tp1_emits_notification_only_after_confirmed_market_close(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        executor.state = {
            "active": True,
            "stage": 0,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "chat_id": 1001,
            "message_id": 55,
            "tp": [3510, 3520, 3530],
            "tickets": [1, 2, 3],
            "orders": [
                {"ticket": 1, "tp_level": 1},
                {"ticket": 2, "tp_level": 2},
                {"ticket": 3, "tp_level": 3},
            ],
        }
        executor._positions = Mock(return_value=(
            SimpleNamespace(ticket=2, price_open=3500, tp=3520),
            SimpleNamespace(ticket=3, price_open=3500, tp=3530),
        ))
        executor._exit_reason = Mock(return_value="TP")
        executor._set_position_stop = Mock()
        executor._save = Mock()
        executor.notification_callback = Mock()
        fake_mt5 = Mock()
        fake_mt5.symbol_info.return_value = SimpleNamespace(digits=2)
        fake_mt5.DEAL_ENTRY_OUT = 1
        fake_mt5.DEAL_ENTRY_OUT_BY = 2
        fake_mt5.history_deals_get.return_value = [
            SimpleNamespace(entry=1, profit=8.5),
        ]

        with patch("telegram_trading.mt5", fake_mt5):
            result = executor._apply_tp_locked(1, market_closed=True)

        self.assertIn("TP1 · orden cerrada", result)
        executor.notification_callback.assert_called_once_with({
            "type": "tp_hit",
            "level": 1,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "chat_id": 1001,
            "message_id": 55,
            "source": "MT5",
            "closed_order_profit": 8.5,
            "currency": "",
            "protection_applied": 2,
            "protection_expected": 2,
            "protection_errors": [],
            "protection_floors": ["TP2:BE", "TP3:TP1"],
        })
        self.assertEqual(
            [call.args[1] for call in executor._set_position_stop.call_args_list],
            [3500, 3510],
        )

    def test_sl_notification_is_deduplicated_for_a_sequence(self):
        executor = TelegramTradeExecutor.__new__(TelegramTradeExecutor)
        executor.state = {
            "active": True,
            "stage": 0,
            "side": "SELL",
            "symbol": "XAUUSDm",
            "chat_id": 1001,
            "message_id": 55,
            "tickets": [1, 2, 3],
            "orders": [
                {"ticket": 1, "tp_level": 1, "stop_kind": "SL"},
                {"ticket": 2, "tp_level": 2, "stop_kind": "SL"},
                {"ticket": 3, "tp_level": 3, "stop_kind": "SL"},
            ],
        }
        executor._exit_reason = Mock(side_effect=lambda ticket: "SL" if ticket == 1 else None)
        executor._positions = Mock(return_value=(SimpleNamespace(ticket=2),))
        executor._save = Mock()
        executor.notification_callback = Mock()
        fake_mt5 = Mock()
        fake_mt5.DEAL_ENTRY_OUT = 1
        fake_mt5.DEAL_ENTRY_OUT_BY = 2
        fake_mt5.history_deals_get.return_value = [
            SimpleNamespace(entry=1, profit=-5),
        ]

        with patch("telegram_trading.mt5", fake_mt5):
            executor._sync_market_targets_locked()
            executor._sync_market_targets_locked()

        executor.notification_callback.assert_called_once_with({
            "type": "sl_hit",
            "side": "SELL",
            "symbol": "XAUUSDm",
            "chat_id": 1001,
            "message_id": 55,
            "tickets": [1],
            "remaining": [2],
            "stop_kinds": ["SL"],
            "stage": 0,
            "closed_order_profit": -5.0,
            "currency": "",
        })


if __name__ == "__main__":
    unittest.main()
