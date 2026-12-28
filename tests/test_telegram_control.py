import concurrent.futures
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import URLError

from local_secrets import load_control_bot_config, save_control_bot_config
from telegram_control import TelegramControlBot


class TelegramControlBotTests(unittest.TestCase):
    def make_bot(self, authorized_user_id=None, pairing_code=None, on_paired=None):
        return TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=on_paired or (lambda _token, _user_id: None),
            authorized_user_id=authorized_user_id,
            pairing_code=pairing_code,
        )

    def test_only_the_paired_private_chat_is_authorized(self):
        bot = self.make_bot(authorized_user_id=123)

        self.assertTrue(bot._is_authorized(123, 123))
        self.assertFalse(bot._is_authorized(456, 456))
        self.assertFalse(bot._is_authorized(123, -100123))
        self.assertFalse(bot._is_authorized(None, 123))

    def test_visionarios_reentry_be_notification_shows_its_100_pip_target(self):
        lines = TelegramControlBot._format_visionarios_level_block(
            {"side": "BUY", "currency": "USD"},
            {
                "stage": "reentry",
                "entry_price": 3980,
                "signal_tp": 4000,
                "reentry_tp": 3990,
                "tp": 3990,
                "tp_active": True,
                "be_done": True,
            },
        )

        self.assertTrue(any("TP reentrada" in line and "3990" in line for line in lines))
        self.assertTrue(any("(+100)" in line for line in lines))
        self.assertFalse(any("4000" in line for line in lines))

    def test_pairing_binds_the_private_user_after_valid_code(self):
        import asyncio

        paired = []
        bot = self.make_bot(pairing_code="one-time-code", on_paired=lambda token, user_id: paired.append((token, user_id)))
        bot._send_menu = AsyncMock()
        bot._send_message = AsyncMock()

        asyncio.run(bot._handle_pairing(123, 123, "/pair one-time-code"))

        self.assertEqual(bot.authorized_user_id, 123)
        self.assertEqual(paired[0][1], 123)
        bot._send_menu.assert_awaited_once()

    def test_wrong_accounts_cannot_exhaust_the_owner_pairing_attempts(self):
        import asyncio

        paired = []
        bot = self.make_bot(pairing_code="one-time-code", on_paired=lambda token, user_id: paired.append(user_id))
        bot._send_menu = AsyncMock()
        bot._send_message = AsyncMock()

        async def attempt():
            for _ in range(6):
                await bot._handle_pairing(456, 456, "/pair incorrect")
            await bot._handle_pairing(123, 123, "/pair one-time-code")

        asyncio.run(attempt())

        self.assertEqual(paired, [123])
        self.assertEqual(bot.authorized_user_id, 123)

    def test_network_error_does_not_expose_the_bot_token(self):
        token = "12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO"
        bot = self.make_bot()

        with patch("telegram_control.urlopen", side_effect=URLError(token)):
            with self.assertRaises(RuntimeError) as error:
                bot._api_call("getMe")

        self.assertNotIn(token, str(error.exception))

    def test_remote_confirmation_is_one_time_and_expires(self):
        bot = self.make_bot()
        confirmation = bot._new_confirmation("arm_copy")

        self.assertFalse(bot._consume_confirmation("arm_copy", "wrong"))
        self.assertTrue(bot._consume_confirmation("arm_copy", confirmation))
        self.assertFalse(bot._consume_confirmation("arm_copy", confirmation))

        confirmation = bot._new_confirmation("stop_listener")
        with patch("telegram_control.time.monotonic", return_value=time.monotonic() + 61):
            self.assertFalse(bot._consume_confirmation("stop_listener", confirmation))


class ControlBotPollingHealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_tracks_poll_health_and_callback_receipt(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        statuses = []
        bot.on_status = statuses.append

        async def fake_api(method, payload=None):
            if method == "getMe":
                return {}
            if payload.get("timeout") == 0:
                return []
            bot.running = False
            return [{
                "update_id": 1,
                "callback_query": {"id": "callback-1"},
            }]

        async def no_op():
            return None

        bot._api = fake_api
        bot._daily_report_loop = no_op
        bot._live_update_loop = no_op
        bot._handle_update = AsyncMock()

        with patch("telegram_control.log_event") as log_event:
            await bot.run()

        self.assertIsNotNone(bot.last_poll_at)
        self.assertIsNotNone(bot.last_update_at)
        self.assertTrue(any("sondeo" in status for status in statuses))
        self.assertTrue(any("botón del menú" in status for status in statuses))
        log_event.assert_any_call("telegram_control_poll", updates_count=1)
        log_event.assert_any_call(
            "telegram_control_update_received",
            update_type="callback_query",
            update_id=1,
        )


class TelegramControlFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_entry_pips_panel_shows_value_and_supported_command(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(return_value={
            "ok": True, "max_immediate_entry_pips": 10.5,
        })
        bot._send_message = AsyncMock()

        await bot._show_entry_pips(123)

        text, keyboard = bot._send_message.call_args.args[1:]
        self.assertIn("10.5 pips", text)
        self.assertIn("/entry_pips 10.5", text)
        self.assertEqual(
            keyboard["inline_keyboard"][0][0]["callback_data"],
            "entry_pips:set:10.0",
        )
        self.assertEqual(
            keyboard["inline_keyboard"][0][1]["callback_data"],
            "entry_pips:set:11.0",
        )

    async def test_entry_pips_command_persists_requested_value(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(side_effect=[
            {"ok": True, "text": "Máximo actualizado a 14.0 pips."},
            {"ok": True, "max_immediate_entry_pips": 14.0},
        ])
        bot._send_message = AsyncMock()

        await bot._handle_message({
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123},
            "text": "/entry_pips 14",
        })

        bot._dispatch.assert_any_await(
            "set_entry_pips", {"value": "14"},
        )
        self.assertIn("Máximo actualizado", bot._send_message.await_args.args[1])

    async def test_pending_expiration_panel_shows_default_and_supported_command(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(return_value={
            "ok": True, "pending_expiration_pips": 40.0,
        })
        bot._send_message = AsyncMock()

        await bot._show_pending_expiration_pips(123)

        text, keyboard = bot._send_message.call_args.args[1:]
        self.assertIn("40.0 pips", text)
        self.assertIn("/pending_pips 40", text)
        self.assertEqual(
            keyboard["inline_keyboard"][0][0]["callback_data"],
            "pending_pips:set:35.0",
        )
        self.assertEqual(
            keyboard["inline_keyboard"][0][1]["callback_data"],
            "pending_pips:set:45.0",
        )

    async def test_pending_expiration_command_persists_requested_value(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(side_effect=[
            {"ok": True, "text": "Vencimiento actualizado a 55.0 pips."},
            {"ok": True, "pending_expiration_pips": 55.0},
        ])
        bot._send_message = AsyncMock()

        await bot._handle_message({
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123},
            "text": "/pending_pips 55",
        })

        bot._dispatch.assert_any_await(
            "set_pending_expiration_pips", {"value": "55"},
        )
        self.assertIn("Vencimiento actualizado", bot._send_message.await_args.args[1])

    async def test_cruise_mode_panel_shows_persistent_setting_and_toggle_action(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(return_value={
            "ok": True, "cruise_enabled": True,
        })
        bot._send_message = AsyncMock()

        await bot._show_cruise_mode(123)

        text, keyboard = bot._send_message.call_args.args[1:]
        self.assertIn("ACTIVADO", text)
        button = keyboard["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "Desactivar")
        self.assertEqual(button["callback_data"], "cruise_mode:set:0")

    async def test_cruise_mode_callback_updates_shared_preference(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=lambda _action, _data: None,
            on_status=lambda _status: None,
            on_paired=lambda _token, _user_id: None,
            authorized_user_id=123,
        )
        bot._dispatch = AsyncMock(side_effect=[
            {"ok": True, "text": "Modo Crucero desactivado."},
            {"ok": True, "cruise_enabled": False},
        ])
        bot._send_message = AsyncMock()
        bot._answer_callback = AsyncMock()
        callback = {
            "id": "callback-1",
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": "cruise_mode:set:0",
        }

        await bot._handle_callback(callback)

        bot._dispatch.assert_any_await(
            "set_cruise_mode", {"enabled": False},
        )
        bot._dispatch.assert_any_await("cruise_mode_state")
        self.assertTrue(bot._send_message.await_args.args[1].startswith(
            "Modo Crucero desactivado.",
        ))

    async def test_history_button_displays_trade_outcome_and_pagination(self):
        response = concurrent.futures.Future()
        response.set_result({
            "entries": [{
                "signal_at": "2026-11-25T18:30:00+00:00",
                "group_name": "Gold Signals",
                "side": "SELL",
                "execution_status": "executed",
                "execution_reason": "Operación abierta.",
                "trade_status": "closed",
                "progress": "TP3",
                "close_reason": "TP3",
            }],
            "has_more": True,
        })
        dispatch = Mock(return_value=response)
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._send_message = AsyncMock()

        await bot._show_history(123)

        dispatch.assert_called_once_with("trade_history", {"page": 0})
        chat_id, text, markup = bot._send_message.await_args.args
        self.assertEqual(chat_id, 123)
        self.assertIn("SELL · Ejecutada · Cerrada · TP3", text)
        callback_data = [
            button["callback_data"]
            for row in markup["inline_keyboard"]
            for button in row
        ]
        self.assertIn("history:1", callback_data)

    async def test_control_menu_contains_history_button(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=Mock(),
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._send_message = AsyncMock()

        await bot._send_menu(123)

        keyboard = bot._send_message.await_args.args[2]["inline_keyboard"]
        buttons = [button for row in keyboard for button in row]
        self.assertIn({"text": "Historial", "callback_data": "history"}, buttons)
        self.assertIn({"text": "Saldo", "callback_data": "balance"}, buttons)
        self.assertIn(
            {"text": "Historial saldo", "callback_data": "balance_history"},
            buttons,
        )

    async def test_balance_view_displays_following_balance(self):
        response = concurrent.futures.Future()
        response.set_result({
            "summary": {
                "initial_balance": 1000,
                "balance": 1012.5,
                "cumulative_profit": 12.5,
                "currency": "USD",
            },
        })
        dispatch = Mock(return_value=response)
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._send_message = AsyncMock()

        await bot._show_balance(123)

        self.assertIn("Saldo actual: <b>1,012.50 USD</b>", bot._send_message.await_args.args[1])
        self.assertIn("P&amp;L bruto acumulado: +12.50 USD", bot._send_message.await_args.args[1])

    async def test_balance_history_displays_daily_cutoff(self):
        response = concurrent.futures.Future()
        response.set_result({
            "initialized": True,
            "entries": [{
                "date": "2026-11-26",
                "daily_profit": -4.25,
                "closing_balance": 995.75,
                "currency": "USD",
            }],
            "has_more": True,
        })
        dispatch = Mock(return_value=response)
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._send_message = AsyncMock()

        await bot._show_balance_history(123)

        text = bot._send_message.await_args.args[1]
        self.assertIn("2026-11-26 · corte: 995.75 USD · día: <b>-4.25 USD</b>", text)
        self.assertIn("balance_history:1", str(bot._send_message.await_args.args[2]))

    async def test_trade_notification_is_sent_only_to_the_paired_owner(self):
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=Mock(),
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot.running = True
        bot._send_message = AsyncMock()

        await bot.notify_trade_event({
            "type": "tp_hit",
            "level": 1,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "source": "MT5",
        })

        bot._send_message.assert_awaited_once()
        chat_id, text = bot._send_message.await_args.args
        self.assertEqual(chat_id, 123)
        self.assertEqual(bot._send_message.await_args.kwargs["parse_mode"], "HTML")
        self.assertIn("TP1 alcanzado", text)
        self.assertIn("XAUUSDm", text)
        self.assertIn("Origen: precio alcanzado en MT5", text)

    def test_tp_notification_identifies_sticker_source(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "tp_hit",
            "level": 2,
            "side": "SELL",
            "symbol": "XAUUSDm",
            "source": "sticker",
        })

        self.assertIn("Origen: sticker de Telegram", text)

    def test_expert_cancel_notification_confirms_positions_and_orders_closed(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "visionarios_expert_cancelled",
            "strategy": "visionarios",
            "side": "BUY",
            "symbol": "XAUUSDm",
            "group_name": "VISIONARIOS VIP",
            "legs": [{"stage": "initial", "position_id": 901}],
        })

        self.assertIn("Señal cancelada por el experto", text)
        self.assertIn("posiciones cerradas y órdenes pendientes canceladas", text)

    def test_expert_cancel_failure_notification_says_it_will_retry(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "visionarios_expert_cancel_failed",
            "strategy": "visionarios",
            "side": "BUY",
            "symbol": "XAUUSDm",
            "group_name": "VISIONARIOS VIP",
        })

        self.assertIn("Cancelación del experto no confirmada", text)
        self.assertIn("volverá a intentarlo", text)

    def test_expert_cancel_notification_distinguishes_pending_only_signal(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "visionarios_expert_cancelled",
            "strategy": "visionarios",
            "side": "BUY",
            "symbol": "XAUUSDm",
            "group_name": "VISIONARIOS VIP",
            "legs": [{"stage": "initial", "exit_reason": "cancelled"}],
        })

        self.assertIn("entrada pendiente cancelada antes de activarse", text)

    async def test_trade_notification_send_failure_is_reported_without_raising(self):
        on_status = Mock()
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=Mock(),
            on_status=on_status,
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot.running = True
        bot._send_message = AsyncMock(side_effect=RuntimeError("Telegram no disponible"))

        await bot.notify_trade_event({
            "type": "sl_hit",
            "side": "SELL",
            "symbol": "XAUUSDm",
            "tickets": [11],
            "remaining": [],
            "stop_kinds": ["BE"],
        })

        on_status.assert_called_once()
        self.assertIn("no se pudo enviar", on_status.call_args.args[0].lower())

    def test_open_notification_includes_side_lot_and_targets(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "opened",
            "side": "SELL",
            "symbol": "XAUUSDm",
            "volume": 0.01,
            "tickets": [1, 2, 3],
            "stop": 3574,
            "targets": [3554, 3546, 3538],
        })

        self.assertIn("SELL · XAUUSDm", text)
        self.assertIn("0.03 total", text)
        self.assertIn("TP1/TP2/TP3: 3554 / 3546 / 3538", text)

    def test_open_notification_identifies_fallback_stop(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "opened",
            "side": "BUY",
            "symbol": "XAUUSDm",
            "volume": 0.01,
            "tickets": [1, 2, 3],
            "fallback_sl": True,
            "sl_distance": 10,
            "original_stop": 3560,
            "stops": [3540, 3540.1, 3539.9],
            "targets": [3565, 3570, 3575],
        })

        self.assertIn("SL respaldo: 10 desde cada entrada", text)
        self.assertIn("SL original: 3560", text)

    def test_final_tp_notification_displays_profit_and_updated_balance(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "tp_hit",
            "level": 3,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "source": "MT5",
            "closed_order_profit": 12.5,
            "sequence_closed": True,
            "balance_update": {
                "gross_profit": 12.5,
                "balance_after": 1012.5,
                "currency": "USD",
            },
        })

        self.assertIn("P&amp;L bruto total: <b>+12.50 USD</b>", text)
        self.assertIn("Saldo de seguimiento: <b>1,012.50 USD</b>", text)

    def test_tp1_notification_confirms_level_specific_floors_and_escapes_group(self):
        text = TelegramControlBot.format_trade_notification({
            "type": "tp_hit",
            "level": 1,
            "side": "BUY",
            "symbol": "XAUUSDm",
            "source": "MT5",
            "group_name": "Gold <Signals>",
            "protection_applied": 2,
            "protection_expected": 2,
            "protection_errors": [],
            "protection_floors": ["TP2:BE", "TP3:TP1"],
        })

        self.assertIn("Grupo: <b>Gold &lt;Signals&gt;</b>", text)
        self.assertIn("Protección de SL confirmada: 2/2", text)
        self.assertIn("TP2:BE · TP3:TP1", text)

    async def test_authorized_lot_command_is_forwarded_to_the_app(self):
        response = concurrent.futures.Future()
        response.set_result({"text": "Lote actualizado"})
        dispatch = Mock(return_value=response)
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._api = AsyncMock(return_value=True)

        await bot._handle_message({
            "from": {"id": 123},
            "chat": {"id": 123, "type": "private"},
            "text": "/lot 0.02",
        })

        dispatch.assert_called_once_with("set_volume", {"value": "0.02"})
        bot._api.assert_awaited_once()

    async def test_authorized_status_button_dispatches_to_the_app(self):
        response = concurrent.futures.Future()
        response.set_result({"text": "Lectura activa"})
        dispatch = Mock(return_value=response)
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._api = AsyncMock(return_value=True)

        await bot._handle_callback({
            "id": "callback-id",
            "from": {"id": 123},
            "data": "status",
            "message": {"chat": {"id": 123, "type": "private"}},
        })

        dispatch.assert_called_once_with("status", {})
        self.assertEqual(bot._api.await_count, 2)
        self.assertEqual(bot._api.await_args_list[1].args[0], "sendMessage")

    async def test_unauthorized_callback_cannot_dispatch_control_actions(self):
        dispatch = Mock()
        bot = TelegramControlBot(
            token="12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO",
            dispatch=dispatch,
            on_status=Mock(),
            on_paired=Mock(),
            authorized_user_id=123,
        )
        bot._api = AsyncMock(return_value=True)

        await bot._handle_callback({
            "id": "callback-id",
            "from": {"id": 456},
            "data": "copy:confirm_arm",
            "message": {"chat": {"id": 456, "type": "private"}},
        })

        dispatch.assert_not_called()
        bot._api.assert_awaited_once_with("answerCallbackQuery", {
            "callback_query_id": "callback-id",
            "text": "No autorizado.",
        })


class ControlBotSecretTests(unittest.TestCase):
    def test_control_bot_config_round_trips_through_encrypted_storage(self):
        token = "12345:abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNO"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "telegram_control.dpapi"
            with patch("local_secrets.CONTROL_BOT_CONFIG", config_path), \
                    patch("local_secrets.APP_DIR", root), \
                    patch("local_secrets._crypt", side_effect=lambda value, protect: value):
                save_control_bot_config(token, None)
                self.assertEqual(load_control_bot_config(), {
                    "token": token,
                    "authorized_user_id": None,
                })
                save_control_bot_config(token, 99887766)
                self.assertEqual(load_control_bot_config(), {
                    "token": token,
                    "authorized_user_id": 99887766,
                })


if __name__ == "__main__":
    unittest.main()
