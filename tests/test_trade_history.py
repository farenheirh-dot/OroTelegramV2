from datetime import datetime
import tempfile
import unittest
from pathlib import Path

from trade_history import TradeHistory, format_history_timestamp


class TradeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.path = Path(self.temporary_directory.name) / "history.sqlite3"
        self.history = TradeHistory(self.path)

    def record(self, message_id=101, side="BUY"):
        return self.history.record_signal(
            "2026-11-25T18:30:00+00:00",
            "Gold Signals",
            side,
            -10055,
            message_id,
        )

    def test_records_ignored_reason_and_deduplicates_telegram_message(self):
        signal_id = self.record()
        duplicate_id = self.record()
        self.history.update_signal(
            signal_id,
            execution_status="ignored",
            execution_reason="Copia DEMO pausada.",
        )

        entries, total = self.history.list_recent()

        self.assertEqual(total, 1)
        self.assertEqual(duplicate_id, signal_id)
        self.assertEqual(entries[0]["execution_status"], "ignored")
        self.assertEqual(entries[0]["execution_reason"], "Copia DEMO pausada.")
        self.assertEqual(entries[0]["trade_status"], "not_applicable")

    def test_open_tp_and_close_events_update_the_persisted_trade(self):
        signal_id = self.record()
        event = {
            "chat_id": -10055,
            "message_id": 101,
        }
        self.history.apply_trade_event({"type": "opened", **event})
        self.history.apply_trade_event({"type": "tp_hit", "level": 1, **event})
        entries, _ = self.history.list_recent()
        self.assertEqual(entries[0]["trade_status"], "in_progress")
        self.assertEqual(entries[0]["progress"], "TP1")

        self.history.apply_trade_event({"type": "tp_hit", "level": 3, **event})
        reopened = TradeHistory(self.path)
        entries, _ = reopened.list_recent()

        self.assertEqual(entries[0]["id"], signal_id)
        self.assertEqual(entries[0]["execution_status"], "executed")
        self.assertEqual(entries[0]["trade_status"], "closed")
        self.assertEqual(entries[0]["close_reason"], "TP3")
        self.assertIsNone(entries[0]["progress"])

    def test_expert_cancellation_closes_executed_trades_and_ignores_pending_only(self):
        executed_id = self.record(message_id=108)
        self.history.apply_trade_event({
            "type": "visionarios_expert_cancelled",
            "chat_id": -10055,
            "message_id": 108,
            "outcome": "Cancelación del experto",
            "legs": [{
                "stage": "initial",
                "position_id": 901,
                "exit_reason": "signal_closed",
                "realized_profit": 4.5,
                "realized_pips": 12.0,
            }],
        })
        pending_id = self.record(message_id=109)
        self.history.apply_trade_event({
            "type": "visionarios_expert_cancelled",
            "chat_id": -10055,
            "message_id": 109,
            "legs": [{
                "stage": "initial",
                "exit_reason": "cancelled",
            }],
        })

        entries, _ = self.history.list_recent()
        by_id = {entry["id"]: entry for entry in entries}
        executed = by_id[executed_id]
        pending = by_id[pending_id]
        self.assertEqual(executed["execution_status"], "executed")
        self.assertEqual(executed["trade_status"], "closed")
        self.assertEqual(executed["close_reason"], "Cancelación del experto")
        self.assertEqual(pending["execution_status"], "ignored")
        self.assertEqual(pending["trade_status"], "not_applicable")

    def test_partial_sl_then_external_close_is_recorded_as_closed(self):
        signal_id = self.record(message_id=102, side="SELL")
        event = {"chat_id": -10055, "message_id": 102}
        self.history.apply_trade_event({
            "type": "sl_hit", "remaining": [201, 202], **event,
        })
        self.history.apply_trade_event({
            "type": "trade_closed_unknown", "after_sl": True, **event,
        })

        entries, _ = self.history.list_recent()

        self.assertEqual(entries[0]["id"], signal_id)
        self.assertEqual(entries[0]["trade_status"], "closed")
        self.assertEqual(
            entries[0]["close_reason"],
            "Cerrada tras SL parcial; causa final no confirmada",
        )

    def test_tp1_followed_by_breakeven_close_is_recorded_as_tp1(self):
        signal_id = self.record(message_id=105)
        event = {"chat_id": -10055, "message_id": 105}
        self.history.apply_trade_event({"type": "tp_hit", "level": 1, **event})
        self.history.apply_trade_event({
            "type": "sl_hit",
            "stage": 1,
            "stop_kinds": ["BE", "BE"],
            "remaining": [],
            **event,
        })

        entries, _ = self.history.list_recent()

        self.assertEqual(entries[0]["id"], signal_id)
        self.assertEqual(entries[0]["trade_status"], "closed")
        self.assertEqual(entries[0]["close_reason"], "TP1")

    def test_late_signal_result_does_not_reopen_a_closed_trade(self):
        signal_id = self.record(message_id=103)
        self.history.apply_trade_event({
            "type": "tp_hit",
            "level": 3,
            "chat_id": -10055,
            "message_id": 103,
        })
        self.history.update_signal(
            signal_id,
            execution_status="executed",
            execution_reason="DEMO · BUY 3/3",
            trade_id=TradeHistory.trade_id(-10055, 103),
            trade_status="in_progress",
        )

        entries, _ = self.history.list_recent()

        self.assertEqual(entries[0]["trade_status"], "closed")
        self.assertEqual(entries[0]["close_reason"], "TP3")

    def test_external_close_keeps_the_last_confirmed_tp_milestone(self):
        self.record(message_id=104)
        event = {"chat_id": -10055, "message_id": 104}
        self.history.apply_trade_event({"type": "tp_hit", "level": 1, **event})
        self.history.apply_trade_event({
            "type": "trade_closed_unknown", "stage": 1, **event,
        })

        entries, _ = self.history.list_recent()

        self.assertEqual(entries[0]["trade_status"], "closed")
        self.assertEqual(
            entries[0]["close_reason"],
            "Cierre no confirmado; último TP alcanzado: TP1",
        )

    def test_unknown_close_after_tp_with_all_remaining_at_be_records_tp1_result(self):
        self.history.initialize_balance(1000, "USD")
        self.record(message_id=107)
        event = {
            "type": "trade_closed_unknown",
            "chat_id": -10055,
            "message_id": 107,
            "stage": 1,
            "breakeven_final": True,
            "gross_profit": 6.25,
        }

        self.history.apply_trade_event(event)

        entries, _ = self.history.list_recent()
        self.assertEqual(entries[0]["close_reason"], "TP1")
        self.assertEqual(self.history.get_balance_summary()["balance"], 1006.25)

    def test_timestamp_is_displayed_in_local_time(self):
        displayed = format_history_timestamp("2026-11-25T18:30:00+00:00")

        self.assertEqual(datetime.strptime(displayed, "%Y-%m-%d %H:%M:%S").strftime(
            "%Y-%m-%d %H:%M:%S"
        ), displayed)

    def test_balance_updates_once_after_the_full_sequence_closes(self):
        self.history.initialize_balance(1000, "USD")
        self.history.initialize_balance(2500, "USD")
        self.record(message_id=106)
        event = {"chat_id": -10055, "message_id": 106}

        self.history.apply_trade_event({"type": "tp_hit", "level": 1, **event})
        self.assertEqual(self.history.get_balance_summary()["balance"], 1000)

        closing_event = {
            "type": "sl_hit",
            "stage": 1,
            "stop_kinds": ["BE", "BE"],
            "remaining": [],
            "closed_order_profit": 0,
            "gross_profit": 12.5,
            **event,
        }
        self.history.apply_trade_event(closing_event)
        self.history.apply_trade_event(dict(closing_event))

        summary = self.history.get_balance_summary()
        entries, _ = self.history.list_recent()
        self.assertEqual(summary["initial_balance"], 1000)
        self.assertEqual(summary["balance"], 1012.5)
        self.assertEqual(entries[0]["close_reason"], "TP1")
        self.assertEqual(closing_event["balance_update"]["balance_after"], 1012.5)

    def test_balance_history_reports_daily_result_and_cutoff(self):
        self.history.initialize_balance(1000, "USD")
        self.history.record_balance_result("trade-a", "TP3", 15.75)
        self.history.record_balance_result("trade-b", "SL", -4.25)
        self.history.record_balance_result("trade-a", "TP3", 99)

        rows, total = self.history.list_balance_history()

        self.assertEqual(total, 1)
        self.assertEqual(rows[0]["daily_profit"], 11.5)
        self.assertEqual(rows[0]["closing_balance"], 1011.5)


if __name__ == "__main__":
    unittest.main()
