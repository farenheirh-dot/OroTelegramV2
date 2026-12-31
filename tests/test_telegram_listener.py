import asyncio
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telegram_listener import (
    CANCEL_CONFIRMATION_GRACE_SECONDS,
    _contains_dentro_word,
    TelegramMonitor,
    _is_sticker_media,
    _derive_signal_capture_indices,
    _missing_programmed_fields,
    _apply_rule_signal,
    _route_group_rule,
    _signal_values_from_fields,
    _should_show_in_activity,
    extract_alert_direction,
    extract_signal,
    extract_text_tp_hit,
)
from trade_history import TradeHistory


class CancellationConfirmationTests(unittest.TestCase):
    def test_dentro_matches_as_a_word_in_a_new_message(self):
        self.assertTrue(_contains_dentro_word("Ahora sí estamos DENTRO, activen"))
        self.assertFalse(_contains_dentro_word("quedó adentro"))
        self.assertFalse(_contains_dentro_word("dentrode"))

    def test_inside_confirmation_only_cancels_same_chat_tasks_before_deadline(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        active = Mock()
        active.done.return_value = False
        expired = Mock()
        expired.done.return_value = False
        other_chat = Mock()
        other_chat.done.return_value = False
        active_key = (-1001, 21)
        expired_key = (-1001, 22)
        other_chat_key = (-1002, 23)
        monitor.pending_cancel_message_tasks = {
            active_key: active,
            expired_key: expired,
            other_chat_key: other_chat,
        }
        monitor.pending_cancel_message_deadlines = {
            active_key: 70.0,
            expired_key: 9.0,
            other_chat_key: 70.0,
        }
        monitor.pending_cancel_message_targets = {}

        with patch(
            "telegram_listener.asyncio.get_running_loop",
            return_value=SimpleNamespace(time=lambda: 10.0),
        ):
            canceled = monitor._cancel_pending_cancellations_for_dentro(-1001)

        self.assertEqual(canceled, 1)
        active.cancel.assert_called_once()
        expired.cancel.assert_not_called()
        other_chat.cancel.assert_not_called()
        self.assertNotIn(active_key, monitor.pending_cancel_message_tasks)
        self.assertIn(expired_key, monitor.pending_cancel_message_tasks)
        self.assertIn(other_chat_key, monitor.pending_cancel_message_tasks)


class MobileStatusPayloadTests(unittest.TestCase):
    def make_monitor(self, leg):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.visionarios_manager = SimpleNamespace(
            live_status=lambda: [{
                "side": "BUY",
                "symbol": "XAUUSD",
                "legs": [leg],
            }],
        )
        return monitor

    def payload_for(self, leg):
        monitor = self.make_monitor(leg)
        fake_mt5 = SimpleNamespace(
            terminal_info=lambda: SimpleNamespace(connected=True),
            account_info=lambda: SimpleNamespace(
                login=1, server="demo", currency="USD",
            ),
        )
        with patch("telegram_listener.mt5", fake_mt5):
            return monitor._mobile_status_payload()["trades"][0]

    def test_signal_tp_remains_visible_after_broker_tp_is_removed(self):
        trade = self.payload_for({
            "ticket": 1, "entry": 2000, "market_price": 2011,
            "sl": 2000, "tp": 2012, "be": 2003.5,
            "be_published": True, "be_done": True, "cruise": False,
            "cruise_floor": 2012, "state": "open", "digits": 2,
            "volume": 0.1, "profit": 1,
        })

        self.assertEqual(trade["tp"], 2012)
        self.assertEqual(trade["phase"], "protected")
        self.assertEqual(trade["be_trigger"], 2003.5)
        self.assertEqual(trade["cruise_floor"], 2012)

    def test_cruise_phase_starts_from_manager_state_not_old_floor_threshold(self):
        trade = self.payload_for({
            "ticket": 1, "entry": 2000, "market_price": 2011,
            "sl": 2008, "tp": 2012, "be": 2003.5,
            "be_published": True, "be_done": True, "cruise": True,
            "cruise_floor": 2012, "state": "open", "digits": 2,
            "volume": 0.1, "profit": 1,
        })

        self.assertEqual(trade["phase"], "cruise")
        self.assertEqual(trade["tp"], 0)
        self.assertEqual(trade["cruise_floor"], 2012)


class CancellationConfirmationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_text_is_processed_after_the_full_grace_period(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.pending_cancel_message_tasks = {}
        monitor.pending_cancel_message_deadlines = {}
        monitor.pending_cancel_message_targets = {}
        monitor.telegram_update_lock = asyncio.Lock()
        monitor.events = queue.Queue()
        monitor.visionarios_manager = SimpleNamespace(
            cancel_text=Mock(return_value="cancelled"),
            cancellation_target_message_id=Mock(return_value=15),
            signal_is_protected=Mock(return_value=False),
        )

        with patch(
            "telegram_listener.asyncio.sleep",
            new=AsyncMock(),
        ) as sleep:
            monitor._stage_pending_cancellation(
                -1001, "VISIONARIOS VIP", 21, "CANCELEN", 15,
            )
            task = monitor.pending_cancel_message_tasks[(-1001, 21)]
            await task

        sleep.assert_awaited_once_with(CANCEL_CONFIRMATION_GRACE_SECONDS)
        monitor.visionarios_manager.cancel_text.assert_called_once_with(
            -1001, "VISIONARIOS VIP", "CANCELEN", reply_to=15,
            expected_message_id=15, require_expected_message_id=True,
        )
        self.assertEqual(
            monitor.events.get_nowait(),
            ("trade_status", "cancelled"),
        )
        self.assertNotIn((-1001, 21), monitor.pending_cancel_message_tasks)
        self.assertNotIn((-1001, 21), monitor.pending_cancel_message_deadlines)

    async def test_protection_event_immediately_cancels_only_its_staged_expert_cancel(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.loop = asyncio.get_running_loop()
        monitor.events = queue.Queue()
        first = Mock()
        first.done.return_value = False
        other_signal = Mock()
        other_signal.done.return_value = False
        monitor.pending_cancel_message_tasks = {
            (-1001, 31): first,
            (-1001, 32): other_signal,
        }
        monitor.pending_cancel_message_deadlines = {
            (-1001, 31): 100.0,
            (-1001, 32): 100.0,
        }
        monitor.pending_cancel_message_targets = {
            (-1001, 31): 15,
            (-1001, 32): 16,
        }

        monitor._on_visionarios_notification({
            "type": "visionarios_be",
            "chat_id": -1001,
            "message_id": 15,
        })
        await asyncio.sleep(0)

        first.cancel.assert_called_once()
        other_signal.cancel.assert_not_called()
        self.assertNotIn((-1001, 31), monitor.pending_cancel_message_tasks)
        self.assertIn((-1001, 32), monitor.pending_cancel_message_tasks)
        self.assertEqual(monitor.events.get_nowait()[0], "trade_notification")
        status = monitor.events.get_nowait()
        self.assertEqual(status[0], "trade_status")
        self.assertIn("anulada", status[1])

    async def test_expert_cancel_is_not_staged_if_target_signal_is_already_protected(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.pending_cancel_message_tasks = {}
        monitor.pending_cancel_message_deadlines = {}
        monitor.pending_cancel_message_targets = {}
        monitor.events = queue.Queue()
        monitor.visionarios_manager = SimpleNamespace(
            cancellation_target_message_id=Mock(return_value=15),
            signal_is_protected=Mock(return_value=True),
        )

        monitor._stage_pending_cancellation(
            -1001, "VISIONARIOS VIP", 21, "CANCELEN", 15,
        )

        self.assertEqual(monitor.pending_cancel_message_tasks, {})
        self.assertEqual(monitor.pending_cancel_message_deadlines, {})
        self.assertEqual(monitor.pending_cancel_message_targets, {})
        self.assertIn("protegida en BE", monitor.events.get_nowait()[1])


class ListenerStartupTests(unittest.IsolatedAsyncioTestCase):
    class FakeClient:
        def __init__(self, fail=False):
            self.fail = fail
            self.handlers = []
            self.update_requests = []
            self.latest_message_id = 1
            self.connected = True

        def add_event_handler(self, handler, builder):
            self.handlers.append((handler, builder))

        def remove_event_handler(self, handler):
            self.handlers = [
                entry for entry in self.handlers if entry[0] is not handler
            ]

        async def set_receive_updates(self, enabled):
            self.update_requests.append(enabled)
            if self.fail:
                raise OSError("connection lost")

        def is_connected(self):
            return self.connected

        async def get_messages(self, _dialog, limit):
            assert limit == 1
            return [SimpleNamespace(id=self.latest_message_id)]

    def create_monitor(self, client):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.listener_active = False
        monitor.selected_dialogs = [SimpleNamespace(id=-1001, name="Test group")]
        monitor.client = client
        monitor.message_handlers = {}
        monitor.pending_cancel_message_tasks = {}
        monitor.pending_cancel_message_deadlines = {}
        monitor.pending_cancel_message_targets = {}
        monitor.edited_handlers = {}
        monitor.deletion_handler = None
        monitor.listener_health_task = None
        monitor.last_received_message_ids = {}
        monitor.listener_health_errors = {}
        monitor.mt5_monitor_task = None
        monitor.events = queue.Queue()
        monitor._poll_market_tp_loop = lambda: asyncio.sleep(0)
        return monitor

    async def test_listener_explicitly_enables_telegram_updates(self):
        client = self.FakeClient()
        monitor = self.create_monitor(client)

        await monitor._start_listener()

        self.assertEqual(client.update_requests, [True])
        self.assertTrue(monitor.listener_active)
        self.assertEqual(monitor.events.get_nowait(), ("listening", ["Test group"]))

    async def test_health_check_warns_when_a_new_message_was_not_delivered(self):
        client = self.FakeClient()
        client.latest_message_id = 2
        monitor = self.create_monitor(client)
        monitor.last_received_message_ids[-1001] = 1

        with (
            patch("telegram_listener.asyncio.sleep", new=AsyncMock()),
            patch("telegram_listener.log_event"),
        ):
            await monitor._check_listener_health()

        kind, message = monitor.events.get_nowait()
        self.assertEqual(kind, "listener_warning")
        self.assertIn("no lo recibió", message)
        self.assertEqual(monitor.last_received_message_ids[-1001], 2)

    async def test_listener_reports_update_subscription_failure(self):
        client = self.FakeClient(fail=True)
        monitor = self.create_monitor(client)

        await monitor._start_listener()

        self.assertFalse(monitor.listener_active)
        self.assertEqual(client.handlers, [])
        kind, message = monitor.events.get_nowait()
        self.assertEqual(kind, "error")
        self.assertIn("actualizaciones de Telegram", message)


class ActivityRenderingTests(unittest.TestCase):
    class FakeLog:
        def __init__(self):
            self.items = []

        def insert(self, parent, index, iid, **options):
            self.items.append((iid, options))

        def see(self, item_id):
            pass

        def get_children(self, parent):
            return [item_id for item_id, _options in self.items]

    def create_monitor(self, message):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.events = queue.Queue()
        monitor.events.put(("message", message))
        monitor.log = self.FakeLog()
        monitor._activity_messages = {}
        monitor._activity_images = {}
        monitor.message_data = []
        monitor.root = SimpleNamespace(after=lambda *_args: None)
        return monitor

    def test_listener_warning_is_shown_in_the_status(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.events = queue.Queue()
        monitor.events.put(("listener_warning", "Telegram no está entregando mensajes"))
        monitor.status = Mock()
        monitor.root = SimpleNamespace(after=lambda *_args: None)

        monitor._drain_events()

        monitor.status.configure.assert_called_once_with(
            text="Telegram no está entregando mensajes",
            fg="#ff7777",
        )

    def test_control_bot_stale_poll_is_shown_in_red(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.control_config = {"authorized_user_id": 123}
        monitor.control_bot = SimpleNamespace(
            created_at=10.0,
            started_at=10.0,
            last_poll_at=10.0,
            last_poll_error_at=None,
        )
        monitor.control_task = Mock()
        monitor.control_task.done.return_value = False
        monitor.control_status = Mock()
        monitor.control_health_alert_marker = None

        with (
            patch("telegram_listener.time.monotonic", return_value=61.0),
            patch("telegram_listener.log_event") as log_event,
        ):
            monitor._refresh_control_bot_health()

        monitor.control_status.configure.assert_called_once()
        args = monitor.control_status.configure.call_args.kwargs
        self.assertIn("sondeo del bot de control", args["text"])
        self.assertEqual(args["fg"], "#ff7777")
        log_event.assert_called_once_with(
            "telegram_control_poll_stale",
            stale_seconds=51,
        )

    def test_missing_control_bot_config_is_not_left_blank(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.control_status = Mock()

        with patch("telegram_listener.load_control_bot_config", return_value=None):
            monitor._restore_control_bot_config()

        monitor.control_status.configure.assert_called_once_with(
            text="Bot de control no vinculado.",
            fg="#e0a34a",
        )

    def test_text_activity_omits_empty_image_option(self):
        monitor = self.create_monitor({
            "date": "12:00:00",
            "text": "BUY GOLD",
            "media": "",
            "path": "",
            "is_sticker": False,
            "sticker_error": None,
            "tp_hit": None,
            "signal": None,
            "id": 101,
            "chat_id": -1001,
            "chat_name": "Test group",
            "configuration_status": "unconfigured",
            "configuration_conflict": False,
        })

        monitor._drain_events()

        self.assertEqual(len(monitor.log.items), 1)
        _item_id, options = monitor.log.items[0]
        self.assertNotIn("image", options)
        self.assertIn("BUY GOLD", options["text"])
        self.assertEqual(options["tags"], ("message",))

    def test_event_drain_is_rescheduled_after_rendering_error(self):
        monitor = self.create_monitor({
            "date": "12:00:00",
            "text": "BUY GOLD",
            "media": "",
            "path": "",
            "is_sticker": False,
            "sticker_error": None,
            "tp_hit": None,
            "signal": None,
            "id": 101,
            "chat_id": -1001,
            "chat_name": "Test group",
            "configuration_status": "unconfigured",
            "configuration_conflict": False,
        })
        scheduled = []

        def fail_insert(*_args, **_kwargs):
            raise RuntimeError("insert failed")

        monitor.log.insert = fail_insert
        monitor.root.after = lambda delay, callback: scheduled.append((delay, callback))

        with self.assertRaisesRegex(RuntimeError, "insert failed"):
            monitor._drain_events()

        self.assertEqual(scheduled, [(150, monitor._drain_events)])


class SignalRecognitionTests(unittest.TestCase):
    def test_short_alerts_recognize_both_word_orders(self):
        cases = (
            ("GOLD BUY", "BUY"),
            ("BUY GOLD", "BUY"),
            ("GOLD SELL", "SELL"),
            ("SELL GOLD", "SELL"),
            ("XAUUSD BUY", "BUY"),
            ("BUY XAUUSD", "BUY"),
            ("XAUUSD SELL", "SELL"),
            ("SELL XAUUSD", "SELL"),
        )

        for phrase, direction in cases:
            with self.subTest(phrase=phrase):
                decorated = f"🔥 {phrase.replace(' ', ' ✨ ')} 🚀"
                self.assertEqual(extract_alert_direction(decorated), direction)

    def test_complete_signals_recognize_both_word_orders(self):
        cases = (
            ("GOLD BUY", "BUY"),
            ("BUY GOLD", "BUY"),
            ("GOLD SELL", "SELL"),
            ("SELL GOLD", "SELL"),
            ("XAUUSD BUY", "BUY"),
            ("BUY XAUUSD", "BUY"),
            ("XAUUSD SELL", "SELL"),
            ("SELL XAUUSD", "SELL"),
        )

        for phrase, direction in cases:
            with self.subTest(phrase=phrase):
                decorated = (
                    f"🔥 {phrase.replace(' ', ' ✨ ')} 🚀\n"
                    "ENTRY PRICE: 2000\nSL: 1990\nTP1: 2010\nTP2: 2020\nTP3: 2030"
                )
                signal = extract_signal(decorated)
                self.assertIsNotNone(signal)
                self.assertEqual(signal["direction"], direction)
                self.assertEqual(extract_alert_direction(decorated), direction)

    def test_complete_signal_with_stylized_text_and_ordinal_tp_labels(self):
        message = """𝗦𝗘𝗟𝗟 𝗚𝗢𝗟𝗗 𝗡𝗢𝗪

𝖤𝗇𝗍𝗋𝗒: 3568 - 3564

🎯 1𝗌𝗍 𝖳𝖯: 3554
🎯 2𝗇𝖽 𝖳𝖯: 3546
🎯 3𝚛𝚍 𝖳𝖯: 3538

🛑𝖲𝗍𝗈𝗉 𝖫𝗈𝗌𝗌: 3574

Use proper risk management."""

        signal = extract_signal(message)

        self.assertEqual(extract_alert_direction(message), "SELL")
        self.assertEqual(signal, {
            "direction": "SELL",
            "entry_low": 3568.0,
            "entry_high": 3564.0,
            "sl": 3574.0,
            "tp": [3554.0, 3546.0, 3538.0],
        })

    def test_complete_signal_accepts_open_tp3(self):
        signal = extract_signal(
            "BUY GOLD\nENTRY: 3500\nSL: 3490\nTP1: 3510\n"
            "TP2: 3520\nTP3: Open"
        )

        self.assertEqual(signal["tp"], [3510.0, 3520.0, None])
        self.assertTrue(signal["tp3_open"])

    def test_programmed_rule_requires_stop_and_all_targets_except_open_tp3(self):
        complete = {
            "direction": "BUY",
            "sl": 3490,
            "tp": [3510, 3520, None],
            "tp3_open": True,
        }

        self.assertEqual(_missing_programmed_fields(complete), [])
        self.assertEqual(
            _missing_programmed_fields({
                "direction": "BUY", "sl": None, "tp": [3510, None, None],
            }),
            ["SL", "TP2", "TP3"],
        )

    def test_active_custom_profile_blocks_unmatched_legacy_signals(self):
        routed = _route_group_rule(
            True,
            {"status": "unconfigured", "action": None},
            {"direction": "BUY"},
            "BUY GOLD",
            "BUY",
            None,
            "BUY",
            False,
            None,
        )

        self.assertIsNone(routed["signal"])
        self.assertIsNone(routed["alert_direction"])
        self.assertIsNone(routed["history_direction"])

    def test_disabled_custom_profile_preserves_legacy_routing(self):
        legacy_signal = {"direction": "BUY"}
        routed = _route_group_rule(
            False,
            {"status": "profile_disabled", "action": None},
            legacy_signal,
            "BUY GOLD",
            "BUY",
            None,
            "BUY",
            False,
            None,
        )

        self.assertIs(routed["signal"], legacy_signal)
        self.assertEqual(routed["alert_direction"], "BUY")
        self.assertEqual(routed["history_direction"], "BUY")

    def test_custom_source_and_action_override_legacy_classification(self):
        immediate = _route_group_rule(
            True,
            {
                "status": "one_off",
                "action": "BUY_IMMEDIATE",
                "rule": {"source": "text"},
            },
            {"direction": "SELL"},
            "BUY GOLD",
            None,
            None,
            "SELL",
            True,
            "legacy conflict",
        )
        sticker_programmed = _route_group_rule(
            True,
            {
                "status": "one_off",
                "action": "SELL_PROGRAMMED",
                "rule": {"source": "sticker"},
            },
            {"direction": "BUY", "sl": 3490, "tp": [3510, 3520, 3530]},
            "BUY GOLD",
            None,
            None,
            "BUY",
            False,
            None,
        )

        self.assertEqual(immediate["alert_direction"], "BUY")
        self.assertIsNone(immediate["signal"])
        self.assertIsNone(immediate["sticker_error"])
        self.assertIsNone(sticker_programmed["signal"])
        self.assertEqual(sticker_programmed["history_direction"], "SELL")

    def test_programmed_rule_uses_corrected_fields_and_variable_captures(self):
        sample_text = "BUY GOLD ENTRY 3500 SL 3490 TP1 3510 TP2 3520 TP3 3530"
        sample = extract_signal(sample_text)
        configured = _signal_values_from_fields({
            "entry_low": "3500",
            "entry_high": "3500",
            "sl": "3495",
            "tp1": "3510",
            "tp2": "3520",
            "tp3": "3530",
        }, "BUY")
        derived_captures = _derive_signal_capture_indices(
            sample_text, sample, configured,
        )
        captures = {
            "source": "text",
            "scope": "group",
            "signal_field_captures": derived_captures,
        }
        routed = _route_group_rule(
            True,
            {
                "status": "group_rule",
                "action": "SELL_PROGRAMMED",
                "rule": captures,
            },
            sample,
            "SELL GOLD ENTRY 3600 SL 3590 TP1 3610 TP2 3620 TP3 3630",
            None,
            None,
            "BUY",
            False,
            None,
        )

        self.assertEqual(routed["signal"]["direction"], "SELL")
        self.assertEqual(routed["signal"]["entry_low"], 3600)
        self.assertEqual(routed["signal"]["sl"], 3590)
        self.assertEqual(routed["signal"]["tp"], [3610, 3620, 3630])

    def test_message_specific_rule_keeps_manual_level_corrections(self):
        corrected = _signal_values_from_fields({
            "entry_low": "3501",
            "entry_high": "3502",
            "sl": "3491",
            "tp1": "3511",
            "tp2": "3521",
            "tp3": "Open",
        }, "BUY")
        routed = _route_group_rule(
            True,
            {
                "status": "one_off",
                "action": "BUY_PROGRAMMED",
                "rule": {
                    "source": "text",
                    "scope": "message",
                    "signal_override": corrected,
                },
            },
            {"direction": "SELL"},
            "BUY GOLD",
            None,
            None,
            "BUY",
            False,
            None,
        )

        self.assertEqual(routed["signal"]["direction"], "BUY")
        self.assertEqual(routed["signal"]["entry_low"], 3501)
        self.assertEqual(routed["signal"]["sl"], 3491)
        self.assertEqual(routed["signal"]["tp"], [3511, 3521, None])
        self.assertTrue(routed["signal"]["tp3_open"])


    def test_activity_identifies_webp_stickers_and_omits_regular_images(self):
        self.assertTrue(_is_sticker_media(None, "sticker.webp"))
        self.assertFalse(_is_sticker_media(None, "photo.jpg"))
        sticker_attribute = type("DocumentAttributeSticker", (), {})()
        self.assertTrue(_is_sticker_media(
            SimpleNamespace(attributes=[sticker_attribute]), "sticker.jpg",
        ))

        self.assertFalse(_should_show_in_activity({
            "text": "", "is_sticker": False, "tp_hit": None,
        }))
        self.assertTrue(_should_show_in_activity({
            "text": "BUY GOLD", "is_sticker": False, "tp_hit": None,
        }))
        self.assertTrue(_should_show_in_activity({
            "text": "", "is_sticker": True, "tp_hit": None,
        }))

    def test_text_tp_hits_are_recognized_in_message_text_or_caption(self):
        for level in (1, 2, 3):
            message = f"TP{level} Hit 🎯"
            with self.subTest(message=message):
                self.assertEqual(extract_text_tp_hit(message), level)

        self.assertIsNone(extract_text_tp_hit("TP4 Hit 🎯"))
        self.assertIsNone(extract_text_tp_hit("TP1 alcanzado"))


class SignalHistoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.history = TradeHistory(Path(self.temporary_directory.name) / "history.sqlite3")

    def test_desktop_control_request_returns_a_history_page(self):
        history_id = self.history.record_signal(
            "2026-11-25T18:30:00+00:00", "Gold Signals", "BUY", -10055, 101,
        )
        self.history.update_signal(
            history_id,
            execution_status="ignored",
            execution_reason="Copia DEMO pausada.",
        )
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.trade_history = self.history

        result = monitor._handle_control_request("trade_history", {"page": 0})

        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(result["entries"][0]["side"], "BUY")
        self.assertFalse(result["has_more"])

    def test_mobile_history_returns_closed_trades_in_pages_without_telegram_ids(self):
        for message_id in range(101):
            signal_id = self.history.record_signal(
                "2026-11-25T18:30:00+00:00",
                "Gold Signals",
                "BUY",
                -10055,
                message_id,
            )
            self.history.update_signal(
                signal_id,
                execution_status="executed",
                execution_reason="Operación cerrada.",
                trade_status="closed",
            )
        ignored_id = self.history.record_signal(
            "2026-11-25T18:30:00+00:00",
            "Gold Signals",
            "SELL",
            -10055,
            102,
        )
        self.history.update_signal(
            ignored_id,
            execution_status="ignored",
            execution_reason="Señal ignorada.",
        )
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.trade_history = self.history

        first_page = monitor._mobile_history_payload(0)
        second_page = monitor._mobile_history_payload(1)

        self.assertEqual(first_page["total"], 101)
        self.assertEqual(len(first_page["entries"]), 100)
        self.assertTrue(first_page["has_more"])
        self.assertEqual(second_page["page"], 1)
        self.assertEqual(len(second_page["entries"]), 1)
        self.assertFalse(second_page["has_more"])
        self.assertNotIn("chat_id", first_page["entries"][0])
        self.assertNotIn("message_id", first_page["entries"][0])
        self.assertIn("details", first_page["entries"][0])
        self.assertIn("events", first_page["entries"][0])
        self.assertIn("summary", first_page)

    def test_control_requests_return_balance_and_daily_history(self):
        self.history.initialize_balance(2000, "USD")
        self.history.record_balance_result("trade-a", "TP1", 25)
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.trade_history = self.history

        balance = monitor._handle_control_request("balance", {})
        history = monitor._handle_control_request("balance_history", {"page": 0})

        self.assertEqual(balance["summary"]["balance"], 2025)
        self.assertTrue(history["initialized"])
        self.assertEqual(history["entries"][0]["daily_profit"], 25)

    def test_accepted_signal_is_linked_to_the_active_trade(self):
        history_id = self.history.record_signal(
            "2026-11-25T18:30:00+00:00", "Gold Signals", "BUY", -10055, 101,
        )
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.events = queue.Queue()
        monitor.trade_history = self.history
        active_group_state = {
                "active": True,
                "pending": False,
                "chat_id": -10055,
                "message_id": 101,
            }
        monitor.trade_executor = SimpleNamespace(
            lock=threading.RLock(),
            state_for_group=lambda chat_id: (
                active_group_state if int(chat_id) == -10055 else {"active": False}
            ),
        )

        monitor._finalize_signal_history(
            history_id, "DEMO · BUY 3/3", -10055, 101,
        )
        entries, _ = self.history.list_recent()

        self.assertEqual(entries[0]["execution_status"], "executed")
        self.assertEqual(entries[0]["trade_status"], "in_progress")
        self.assertEqual(entries[0]["trade_id"], "-10055:101")


if __name__ == "__main__":
    unittest.main()
