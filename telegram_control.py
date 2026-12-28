"""Private Telegram Bot API control panel for OroTelegram."""

from __future__ import annotations

import asyncio
import concurrent.futures
from datetime import date, datetime, timedelta, timezone
from html import escape
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
import uuid

from diagnostics import log_event
from sticker_actions import save_sticker_action
from trade_history import format_history_timestamp


APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
MEDIA_DIR = APP_DIR / "media"
MAX_STICKER_BYTES = 20 * 1024 * 1024
GROUPS_PER_PAGE = 10
CONTROL_POLL_STALE_SECONDS = 50.0
DAILY_REPORT_STATE_FILE = APP_DIR / "daily_report_state.json"
LIVE_TRACKING_SETTINGS_FILE = APP_DIR / "live_tracking_settings.json"
LIVE_TRACKERS_FILE = APP_DIR / "live_tracking_messages.json"
BOGOTA_TZ = timezone(timedelta(hours=-5))


class TelegramControlBot:
    def __init__(
        self,
        token: str,
        dispatch: Callable[[str, dict], concurrent.futures.Future],
        on_status: Callable[[str], None],
        on_paired: Callable[[str, int], None],
        authorized_user_id: int | None = None,
        pairing_code: str | None = None,
    ) -> None:
        self.token = token
        self.dispatch_callback = dispatch
        self.on_status = on_status
        self.on_paired = on_paired
        self.authorized_user_id = authorized_user_id
        self.pairing_code = pairing_code
        self.pairing_expires_at = time.monotonic() + 600 if pairing_code else None
        self.pairing_attempts: dict[int, int] = {}
        self.offset: int | None = None
        self.pending_stickers: dict[str, Path] = {}
        self.pending_confirmations: dict[str, tuple[str, float]] = {}
        self._pending_sl_notifications: dict[tuple[str, str], dict] = {}
        self._notification_lock = asyncio.Lock()
        self._live_trackers: dict[str, dict] = self._load_live_trackers()
        self._live_update_interval = self._load_live_update_interval()
        self._live_update_task: asyncio.Task | None = None
        self.running = False
        self.created_at = time.monotonic()
        self.started_at: float | None = None
        self.last_poll_at: float | None = None
        self.last_poll_error_at: float | None = None
        self.last_poll_error: str | None = None
        self.last_update_at: float | None = None

    @staticmethod
    def _load_live_update_interval() -> int:
        try:
            data = json.loads(LIVE_TRACKING_SETTINGS_FILE.read_text(encoding="utf-8"))
            return max(1, min(60, int(data.get("interval_seconds", 3))))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return 3

    def _save_live_update_interval(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        LIVE_TRACKING_SETTINGS_FILE.write_text(
            json.dumps({"interval_seconds": self._live_update_interval}, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _load_live_trackers() -> dict[str, dict]:
        try:
            raw = json.loads(LIVE_TRACKERS_FILE.read_text(encoding="utf-8"))
            trackers = {}
            for key, item in raw.items():
                signal_key = item.get("signal_key") or []
                if len(signal_key) != 2:
                    continue
                item["signal_key"] = (int(signal_key[0]), int(signal_key[1]))
                trackers[str(key)] = item
            return trackers
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return {}

    def _save_live_trackers(self) -> None:
        completed = sorted(
            ((float(value.get("completed_at") or 0), key)
             for key, value in self._live_trackers.items() if value.get("completed")),
        )
        for _, key in completed[:-200]:
            self._live_trackers.pop(key, None)
        APP_DIR.mkdir(parents=True, exist_ok=True)
        raw = {
            key: {**value, "signal_key": list(value["signal_key"])}
            for key, value in self._live_trackers.items()
        }
        LIVE_TRACKERS_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    def _api_call(self, method: str, payload: dict | None = None) -> dict:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        request = Request(
            url,
            data=json.dumps(payload or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=35) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(f"Telegram rechazó {method} (HTTP {exc.code}).") from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("No se pudo conectar con Telegram.") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError(f"Telegram devolvió una respuesta inválida para {method}.") from None
        if not isinstance(result, dict) or not result.get("ok"):
            description = result.get("description", "error desconocido") if isinstance(result, dict) else "respuesta inválida"
            raise RuntimeError(f"Telegram rechazó {method}: {description}")
        return result.get("result")

    async def _api(self, method: str, payload: dict | None = None):
        return await asyncio.to_thread(self._api_call, method, payload)

    def _safe_error_text(self, error: Exception) -> str:
        message = str(error)
        return message.replace(self.token, "[token redacted]") if self.token else message

    async def run(self) -> None:
        self.running = True
        self.started_at = time.monotonic()
        daily_report_task = None
        self.on_status("Conectando el control remoto con Telegram…")
        try:
            await self._api("getMe")
            # Discard updates queued before this app session so old buttons cannot
            # unexpectedly start or stop trading after a restart.
            stale = await self._api("getUpdates", {
                "offset": -1,
                "timeout": 0,
                "allowed_updates": ["message", "callback_query"],
            })
            if stale:
                self.offset = max(update["update_id"] for update in stale) + 1
            self.on_status(f"Envía /pair {self.pairing_code} en el chat privado del bot."
                           if self.pairing_code
                           else "Control remoto de Telegram conectado.")
            daily_report_task = asyncio.create_task(self._daily_report_loop())
            self._live_update_task = asyncio.create_task(self._live_update_loop())
            while self.running:
                try:
                    payload = {
                        "timeout": 25,
                        "allowed_updates": ["message", "callback_query"],
                    }
                    if self.offset is not None:
                        payload["offset"] = self.offset
                    updates = await self._api("getUpdates", payload)
                    self.last_poll_at = time.monotonic()
                    self.last_poll_error_at = None
                    self.last_poll_error = None
                    log_event("telegram_control_poll", updates_count=len(updates))
                    poll_time = datetime.now().astimezone().strftime("%H:%M:%S")
                    if self.pairing_code:
                        self.on_status(
                            "Control remoto conectado · sondeo "
                            f"{poll_time} · envía /pair {self.pairing_code} "
                            "en el chat privado del bot."
                        )
                    else:
                        self.on_status(
                            f"Control remoto conectado · último sondeo {poll_time}."
                        )
                    for update in updates:
                        self.offset = int(update["update_id"]) + 1
                        self.last_update_at = time.monotonic()
                        update_type = (
                            "callback_query"
                            if "callback_query" in update
                            else "message"
                        )
                        log_event(
                            "telegram_control_update_received",
                            update_type=update_type,
                            update_id=int(update["update_id"]),
                        )
                        update_kind = (
                            "un botón del menú"
                            if update_type == "callback_query"
                            else "un mensaje"
                        )
                        update_time = datetime.now().astimezone().strftime("%H:%M:%S")
                        self.on_status(
                            "Control remoto conectado · Telegram entregó "
                            f"{update_kind} a las {update_time}."
                        )
                        try:
                            await self._handle_update(update)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            error = self._safe_error_text(exc)
                            log_event(
                                "telegram_control_update_error",
                                update_type=update_type,
                                update_id=int(update["update_id"]),
                                error=error,
                            )
                            self.on_status(
                                f"Error procesando una acción del control remoto: {error}"
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_poll_error_at = time.monotonic()
                    error = self._safe_error_text(exc)
                    if error != self.last_poll_error:
                        log_event("telegram_control_poll_error", error=error)
                    self.last_poll_error = error
                    self.on_status(f"Control remoto: {error}")
                    await asyncio.sleep(4)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_poll_error_at = time.monotonic()
            error = self._safe_error_text(exc)
            if error != self.last_poll_error:
                log_event("telegram_control_poll_error", error=error)
            self.last_poll_error = error
            self.on_status(f"Control remoto detenido: {error}")
        finally:
            self.running = False
            if daily_report_task:
                daily_report_task.cancel()
                try:
                    await daily_report_task
                except asyncio.CancelledError:
                    pass
            if self._live_update_task:
                self._live_update_task.cancel()
                try:
                    await self._live_update_task
                except asyncio.CancelledError:
                    pass
                self._live_update_task = None
            for path in self.pending_stickers.values():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.pending_stickers.clear()

    async def _handle_update(self, update: dict) -> None:
        if "message" in update:
            await self._handle_message(update["message"])
        elif "callback_query" in update:
            await self._handle_callback(update["callback_query"])

    @staticmethod
    def _private_user_id(message: dict) -> int | None:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if chat.get("type") != "private" or not sender.get("id"):
            return None
        if int(chat.get("id", 0)) != int(sender["id"]):
            return None
        return int(sender["id"])

    def _is_authorized(self, user_id: int | None, chat_id: int | None) -> bool:
        return (
            self.authorized_user_id is not None
            and user_id == self.authorized_user_id
            and chat_id == self.authorized_user_id
        )

    async def _handle_message(self, message: dict) -> None:
        user_id = self._private_user_id(message)
        if user_id is None:
            return
        chat_id = int(message["chat"]["id"])
        text = str(message.get("text") or "").strip()
        if self.authorized_user_id is None:
            await self._handle_pairing(chat_id, user_id, text)
            return
        if not self._is_authorized(user_id, chat_id):
            return
        sticker = message.get("sticker")
        if sticker:
            await self._receive_sticker(chat_id, sticker)
            return
        command = text.split(maxsplit=1)
        name = command[0].split("@", 1)[0].lower() if command else ""
        argument = command[1].strip() if len(command) > 1 else ""
        if name in {"/start", "/menu"}:
            await self._send_menu(chat_id)
        elif name == "/status":
            await self._show_status(chat_id)
        elif name == "/entry_pips":
            if argument:
                result = await self._dispatch(
                    "set_entry_pips", {"value": argument},
                )
                await self._show_entry_pips(chat_id, self._result_text(result))
            else:
                await self._show_entry_pips(chat_id)
        elif name == "/pending_pips":
            if argument:
                result = await self._dispatch(
                    "set_pending_expiration_pips", {"value": argument},
                )
                await self._show_pending_expiration_pips(
                    chat_id, self._result_text(result),
                )
            else:
                await self._show_pending_expiration_pips(chat_id)
        elif name == "/history":
            await self._show_history(chat_id)
        elif name == "/scheduled":
            await self._show_scheduled_signals(chat_id)
        elif name == "/balance":
            await self._show_balance(chat_id)
        elif name == "/balance_history":
            await self._show_balance_history(chat_id)
        elif name == "/lot":
            if not argument:
                await self._send_message(chat_id, "Uso: /lot 0.01")
                return
            result = await self._dispatch("set_volume", {"value": argument})
            await self._send_message(chat_id, self._result_text(result))
        elif name == "/symbol":
            if not argument:
                await self._send_message(chat_id, "Uso: /symbol XAUUSDm")
                return
            result = await self._dispatch("set_symbol", {"value": argument})
            await self._send_message(chat_id, self._result_text(result))
        else:
            await self._send_message(chat_id, "Usa /menu para abrir los módulos de control.")

    async def _handle_pairing(self, chat_id: int, user_id: int, text: str) -> None:
        command = text.split(maxsplit=1)
        name = command[0].split("@", 1)[0].lower() if command else ""
        code = command[1].strip() if len(command) > 1 else ""
        if name != "/pair":
            if name in {"/start", "/menu"}:
                await self._send_message(chat_id, "Vincula esta cuenta desde OroTelegram usando el código temporal mostrado en la ventana.")
            return
        if not self.pairing_code or time.monotonic() >= (self.pairing_expires_at or 0):
            await self._send_message(chat_id, "El código venció. Inicia la vinculación de nuevo desde OroTelegram.")
            return
        attempts = self.pairing_attempts.get(user_id, 0)
        if attempts >= 5:
            await self._send_message(chat_id, "Se excedieron los intentos para esta cuenta.")
            return
        if not secrets.compare_digest(code, self.pairing_code):
            self.pairing_attempts[user_id] = attempts + 1
            await self._send_message(chat_id, "Código incorrecto.")
            return
        try:
            self.on_paired(self.token, user_id)
        except Exception as exc:
            await self._send_message(chat_id, f"No se pudo guardar la vinculación en Windows: {exc}")
            self.on_status(f"No se pudo guardar el acceso del control remoto: {exc}")
            return
        self.authorized_user_id = user_id
        self.pairing_code = None
        self.on_status("Control remoto vinculado y cifrado para este usuario de Windows.")
        await self._send_menu(chat_id, "Cuenta vinculada. Este chat privado quedó autorizado.")

    async def _handle_callback(self, callback: dict) -> None:
        query_id = callback.get("id")
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        sender = callback.get("from") or {}
        user_id = int(sender.get("id", 0))
        chat_id = int(chat.get("id", 0))
        if not self._is_authorized(user_id, chat_id) or chat.get("type") != "private":
            if query_id:
                await self._answer_callback(query_id, "No autorizado.")
            return
        data = str(callback.get("data") or "")
        if query_id:
            await self._answer_callback(
                query_id,
                "Consultando estado…" if data.startswith("live:r:") else None,
            )
        if data.startswith("live:r:"):
            tracker_id = data.split(":", 2)[2]
            await self._refresh_live_tracker(tracker_id, force=True)
            return
        if data.startswith("live:f:"):
            tracker_id = data.split(":", 2)[2]
            tracker = self._live_trackers.get(tracker_id)
            if tracker:
                await self._api("editMessageReplyMarkup", {
                    "chat_id": tracker["chat_id"],
                    "message_id": tracker["telegram_message_id"],
                    "reply_markup": self._live_frequency_keyboard(tracker_id),
                })
            return
        if data.startswith("live:b:"):
            tracker_id = data.split(":", 2)[2]
            await self._restore_live_keyboard(tracker_id)
            return
        if data.startswith("live:s:"):
            _, _, interval_text, tracker_id = data.split(":", 3)
            try:
                interval = max(1, min(60, int(interval_text)))
            except ValueError:
                return
            self._live_update_interval = interval
            try:
                self._save_live_update_interval()
            except OSError as exc:
                self.on_status(f"No pude guardar la frecuencia del seguimiento: {exc}")
            await self._restore_live_keyboard(tracker_id)
            await self._refresh_live_tracker(tracker_id, force=True)
            return
        if data == "home":
            await self._send_menu(chat_id)
        elif data == "status":
            await self._show_status(chat_id)
        elif data == "cruise_mode":
            await self._show_cruise_mode(chat_id)
        elif data.startswith("cruise_mode:set:"):
            value = data.rsplit(":", 1)[-1]
            if value not in {"0", "1"}:
                await self._show_cruise_mode(chat_id, "No reconocí esa opción.")
                return
            result = await self._dispatch(
                "set_cruise_mode", {"enabled": value == "1"},
            )
            await self._show_cruise_mode(chat_id, self._result_text(result))
        elif data == "entry_pips":
            await self._show_entry_pips(chat_id)
        elif data.startswith("entry_pips:set:"):
            value = data.split(":", 2)[2]
            result = await self._dispatch(
                "set_entry_pips", {"value": value},
            )
            await self._show_entry_pips(chat_id, self._result_text(result))
        elif data == "pending_pips":
            await self._show_pending_expiration_pips(chat_id)
        elif data.startswith("pending_pips:set:"):
            value = data.split(":", 2)[2]
            result = await self._dispatch(
                "set_pending_expiration_pips", {"value": value},
            )
            await self._show_pending_expiration_pips(
                chat_id, self._result_text(result),
            )
        elif data == "trade":
            result = await self._dispatch("trade_details")
            await self._send_message(chat_id, self._result_text(result), self._keyboard([[("Menú", "home")]]))
        elif data == "scheduled":
            await self._show_scheduled_signals(chat_id)
        elif data.startswith("scheduled:keep:"):
            pending_id = data.rsplit(":", 1)[-1]
            await self._show_scheduled_signals(
                chat_id, "La entrada seleccionada se mantiene esperando el precio exacto de su orden."
            )
        elif data.startswith("scheduled:cancel:"):
            pending_id = data.rsplit(":", 1)[-1]
            confirmation = self._new_confirmation(f"cancel_pending_{pending_id}")
            await self._send_message(
                chat_id,
                "¿Cancelar esta entrada programada? Dejará de esperar su precio en MT5.",
                self._keyboard([[
                    ("Confirmar cancelación", f"scheduled:confirm_cancel:{pending_id}:{confirmation}"),
                    ("Volver", "scheduled"),
                ]]),
            )
        elif data.startswith("scheduled:confirm_cancel:"):
            parts = data.split(":")
            if len(parts) != 4:
                await self._show_scheduled_signals(chat_id, "No pude identificar esa señal programada.")
                return
            pending_id, confirmation = parts[2], parts[3]
            if not self._consume_confirmation(f"cancel_pending_{pending_id}", confirmation):
                await self._show_scheduled_signals(chat_id, "La confirmación venció; revisa la lista antes de cancelar.")
                return
            result = await self._dispatch("cancel_scheduled_signal", {"session_key": pending_id})
            await self._show_scheduled_signals(chat_id, self._result_text(result))
        elif data == "scheduled:cancel_all":
            confirmation = self._new_confirmation("cancel_all_pending")
            await self._send_message(
                chat_id, "¿Cancelar todas las entradas programadas?",
                self._keyboard([[
                    ("Confirmar cancelar todas", f"scheduled:confirm_cancel_all:{confirmation}"),
                    ("Volver", "scheduled"),
                ]]),
            )
        elif data.startswith("scheduled:confirm_cancel_all:"):
            confirmation = data.rsplit(":", 1)[-1]
            if not self._consume_confirmation("cancel_all_pending", confirmation):
                await self._show_scheduled_signals(chat_id, "La confirmación venció; revisa la lista antes de cancelar.")
                return
            result = await self._dispatch("cancel_all_scheduled_signals")
            await self._show_scheduled_signals(chat_id, self._result_text(result))
        elif data == "recent":
            result = await self._dispatch("recent_messages")
            await self._send_message(chat_id, self._result_text(result), self._keyboard([[("Menú", "home")]]))
        elif data == "history":
            await self._show_history(chat_id)
        elif data.startswith("history:"):
            await self._show_history(chat_id, max(0, self._integer_tail(data)))
        elif data == "results":
            await self._show_results(chat_id)
        elif data.startswith("results:"):
            try:
                selected_date = date.fromisoformat(data.split(":", 1)[1])
            except ValueError:
                selected_date = None
            await self._show_results(chat_id, selected_date)
        elif data == "balance":
            await self._show_balance(chat_id)
        elif data == "balance_history":
            await self._show_balance_history(chat_id)
        elif data.startswith("balance_history:"):
            await self._show_balance_history(chat_id, max(0, self._integer_tail(data)))
        elif data == "reading":
            await self._show_reading(chat_id)
        elif data == "reading:toggle":
            result = await self._dispatch("toggle_listener", {})
            if result.get("confirmation") == "stop":
                confirmation = self._new_confirmation("stop_listener")
                await self._send_message(
                    chat_id,
                    result["text"],
                    self._keyboard([[
                        ("Confirmar detener", f"reading:confirm_stop:{confirmation}"),
                        ("Cancelar", "reading"),
                    ]]),
                )
            else:
                await self._show_reading(chat_id, result.get("text"))
        elif data.startswith("reading:confirm_stop:"):
            confirmation = data.rsplit(":", 1)[-1]
            if not self._consume_confirmation("stop_listener", confirmation):
                await self._show_reading(chat_id, "La confirmación venció; revisa el estado antes de detener.")
                return
            result = await self._dispatch("toggle_listener", {"confirmed": True})
            await self._show_reading(chat_id, self._result_text(result))
        elif data == "groups":
            await self._show_groups(chat_id, 0)
        elif data.startswith("groups:"):
            page = self._integer_tail(data)
            await self._show_groups(chat_id, max(0, page))
        elif data.startswith("group:"):
            parts = data.split(":")
            if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                result = await self._dispatch("toggle_group", {"index": int(parts[1])})
                await self._show_groups(chat_id, int(parts[2]), self._result_text(result))
        elif data == "copy":
            await self._show_copy(chat_id)
        elif data == "copy:arm":
            confirmation = self._new_confirmation("arm_copy")
            await self._send_message(
                chat_id,
                "¿Armar la copia en MT5 DEMO? El bot validará la cuenta, símbolo y lote antes de activarla.",
                self._keyboard([[
                    ("Confirmar armado DEMO", f"copy:confirm_arm:{confirmation}"),
                    ("Cancelar", "copy"),
                ]]),
            )
        elif data.startswith("copy:confirm_arm:"):
            confirmation = data.rsplit(":", 1)[-1]
            if not self._consume_confirmation("arm_copy", confirmation):
                await self._show_copy(chat_id, "La confirmación venció; abre el módulo de copia e inténtalo de nuevo.")
                return
            result = await self._dispatch("arm_copy", {})
            await self._show_copy(chat_id, self._result_text(result))
        elif data == "copy:pause":
            self.pending_confirmations.pop("arm_copy", None)
            result = await self._dispatch("pause_copy", {})
            await self._show_copy(chat_id, self._result_text(result))
        elif data == "help":
            await self._send_help(chat_id)
        elif data.startswith("sticker:"):
            await self._classify_sticker(chat_id, data)
        else:
            await self._send_menu(chat_id, "No reconocí esa acción. Usa el menú actualizado.")

    async def _dispatch(self, action: str, data: dict | None = None) -> dict:
        future = self.dispatch_callback(action, data or {})
        try:
            result = await asyncio.wait_for(asyncio.wrap_future(future), timeout=60)
        except asyncio.TimeoutError:
            return {"ok": False, "text": "La aplicación no respondió a tiempo. Comprueba que OroTelegram siga abierto."}
        except Exception as exc:
            return {"ok": False, "text": f"No se pudo completar la acción: {exc}"}
        if isinstance(result, dict):
            return result
        return {"ok": True, "text": str(result)}

    @staticmethod
    def _result_text(result: dict) -> str:
        return str(result.get("text", "Acción completada."))

    def _new_confirmation(self, action: str) -> str:
        nonce = secrets.token_urlsafe(8)
        self.pending_confirmations[action] = (nonce, time.monotonic() + 60)
        return nonce

    def _consume_confirmation(self, action: str, nonce: str) -> bool:
        pending = self.pending_confirmations.get(action)
        if pending is None:
            return False
        expected, expires_at = pending
        if time.monotonic() >= expires_at:
            self.pending_confirmations.pop(action, None)
            return False
        if not secrets.compare_digest(nonce, expected):
            return False
        self.pending_confirmations.pop(action, None)
        return True

    @staticmethod
    def _integer_tail(value: str) -> int:
        tail = value.rsplit(":", 1)[-1]
        return int(tail) if tail.isdigit() else 0

    @staticmethod
    def _bogota_now() -> datetime:
        return datetime.now(BOGOTA_TZ)

    def _load_daily_report_state(self) -> dict:
        today = self._bogota_now().date()
        try:
            state = json.loads(DAILY_REPORT_STATE_FILE.read_text(encoding="utf-8"))
            start_date = date.fromisoformat(str(state["start_date"]))
            last_sent = date.fromisoformat(str(state["last_sent_date"]))
            return {"start_date": start_date, "last_sent_date": last_sent}
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            # Start with the current local day; the first report is sent after
            # that day ends, avoiding an unsolicited catch-up on first launch.
            return {"start_date": today, "last_sent_date": today - timedelta(days=1)}

    @staticmethod
    def _save_daily_report_state(state: dict) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        temp = DAILY_REPORT_STATE_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps({
            "start_date": state["start_date"].isoformat(),
            "last_sent_date": state["last_sent_date"].isoformat(),
        }), encoding="utf-8")
        temp.replace(DAILY_REPORT_STATE_FILE)

    async def _daily_report_loop(self) -> None:
        state = self._load_daily_report_state()
        while self.running:
            try:
                await self._send_due_daily_report(state)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.on_status(f"No se pudo preparar el informe diario: {exc}")
            await asyncio.sleep(20)

    async def _send_due_daily_report(self, state: dict) -> None:
        if not self.authorized_user_id:
            return
        today = self._bogota_now().date()
        report_date = max(state["start_date"], state["last_sent_date"] + timedelta(days=1))
        if report_date >= today:
            return
        data = await self._dispatch("daily_report", {"date": report_date.isoformat()})
        if not data.get("ok", True):
            self.on_status(str(data.get("text") or "No se pudo consultar el historial diario."))
            return
        report = data.get("report") or {}
        if not report.get("ready", False):
            return
        if report.get("stage_reporting"):
            for detail in self.format_daily_stage_report(report):
                await self._send_message(
                    self.authorized_user_id, detail, parse_mode="HTML",
                )
        else:
            await self._send_message(
                self.authorized_user_id, self.format_daily_report(report), parse_mode="HTML",
            )
            for detail in self.format_daily_detail_report(report):
                await self._send_message(
                    self.authorized_user_id, detail, parse_mode="HTML",
                )
        state["last_sent_date"] = report_date
        self._save_daily_report_state(state)

    @classmethod
    def format_daily_report(cls, report: dict) -> str:
        if report.get("stage_reporting"):
            return "\n".join(cls.format_daily_stage_report(report)[:1])
        report_date = date.fromisoformat(str(report["date"]))
        date_text = report_date.strftime("%d/%m/%Y")
        currency = str(report.get("currency") or "USD")
        text = (
            f"📊 <b>Resultado del día · {date_text}</b>\n\n"
            f"🔢 <b>Operaciones realizadas</b>: "
            f"{int(report.get('signals') or 0)} señales · "
            f"{int(report.get('orders') or 0)} órdenes\n"
            f"🟢 <b>Compras</b>: {int(report.get('buys') or 0)} señales\n"
            f"🔴 <b>Ventas</b>: {int(report.get('sells') or 0)} señales\n"
            f"🥉 <b>TP1 alcanzado</b>: {int(report.get('tp1') or 0)}\n"
            f"🥈 <b>TP2 alcanzado</b>: {int(report.get('tp2') or 0)}\n"
            f"🥇 <b>TP3 alcanzado</b>: {int(report.get('tp3') or 0)}\n"
            f"⚪ <b>Breakeven</b>: {int(report.get('breakeven') or 0)}\n"
            f"🛑 <b>Stop Loss</b>: {int(report.get('sl') or 0)}\n"
            f"🟢 <b>Operaciones ganadas</b>: "
            f"{int(report.get('wins') or 0)} señales\n"
            f"🔴 <b>Operaciones perdidas</b>: "
            f"{int(report.get('losses') or 0)} señales"
        )
        if int(report.get("breakeven") or 0):
            text += f"\n⚪ <b>Operaciones en breakeven</b>: {int(report['breakeven'])} señales"
        text += (
            f"\n\n💵 <b>Total Ganado</b>: "
            f"{cls._format_money(report.get('gains') or 0, currency, signed=True)}"
            f"\n💸 <b>Total Perdido</b>: "
            f"{cls._format_money(abs(report.get('losses_amount') or 0), currency)}"
            f"\n📈 <b>Resultado Total</b>: "
            f"{cls._format_money(report.get('total') or 0, currency, signed=True)}"
        )
        missing = int(report.get("missing_results") or 0)
        if missing:
            text += f"\n⚠️ Resultado financiero no disponible para {missing} señal(es)."
        return text

    @classmethod
    def format_daily_stage_report(cls, report: dict) -> list[str]:
        """Format results as separate initial-entry and reentry outcomes."""
        report_date = date.fromisoformat(str(report["date"]))
        weekday = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")[report_date.weekday()]
        month = ("enero", "febrero", "marzo", "abril", "mayo", "junio",
                 "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")[report_date.month - 1]
        lines = [
            "📊 <b>RESULTADOS</b>",
            f"📅 {weekday.capitalize()} {report_date.day} de {month}",
            "",
        ]
        for item in report.get("stage_operations") or []:
            signal_at = datetime.fromisoformat(str(item["signal_at"]))
            if signal_at.tzinfo is None:
                signal_at = signal_at.replace(tzinfo=timezone.utc)
            time_text = signal_at.astimezone(BOGOTA_TZ).strftime("%H:%M")
            side = str(item.get("side") or "").upper()
            is_reentry = str(item.get("stage") or "") == "reentry"
            label = (
                "Recompra" if is_reentry and side == "BUY" else
                "Reventa" if is_reentry else
                "Compra" if side == "BUY" else "Venta"
            )
            icon = "📈" if side == "BUY" else "📉"
            pips = float(item.get("pips") or 0)
            pips_text = f"+{pips:.0f}" if pips >= 0 else f"−{abs(pips):.0f}"
            if item.get("outcome") == "breakeven":
                line = f"{icon} {time_text} {label} (BE) 🔒 {pips_text} pips"
            elif pips > 0:
                line = f"{icon} {time_text} {label} {pips_text} pips ✅"
            else:
                line = f"{icon} {time_text} {label} {pips_text} pips"
            lines.append(line)

        if not report.get("stage_operations"):
            lines.append("No hay resultados por entrada y reentrada registrados para este día.")
        daily_pips = float(report.get("pips_total") or 0)
        weekly_pips = float(report.get("weekly_pips") or 0)
        daily_text = f"+{daily_pips:.0f}" if daily_pips >= 0 else f"−{abs(daily_pips):.0f}"
        weekly_text = f"+{weekly_pips:.0f}" if weekly_pips >= 0 else f"−{abs(weekly_pips):.0f}"
        lines.extend([
            "",
            f"📉 <b>Neto del {weekday}: {daily_text} pips</b>",
            f"📊 <b>Acumulado semanal: {weekly_text} pips</b>",
        ])

        chunks = []
        current = ""
        for line in lines:
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) > 3500 and current:
                chunks.append(current)
                current = line
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks

    @classmethod
    def format_daily_detail_report(cls, report: dict) -> list[str]:
        report_date = date.fromisoformat(str(report["date"]))
        currency = str(report.get("currency") or "USD")
        entries = [
            f"📋 <b>Detalle de operaciones · {report_date:%d/%m/%Y}</b>"
        ]
        operations = report.get("operations") or []
        if not operations:
            entries.append("No hubo operaciones ejecutadas y cerradas ese día.")
        for operation in operations:
            result = operation.get("result")
            if result is None:
                outcome = "Resultado no disponible"
                amount = "sin dato financiero"
            else:
                result = float(result)
                outcome = "Ganadora" if result > 0 else "Perdedora" if result < 0 else "Breakeven"
                amount = cls._format_money(result, operation.get("currency") or currency, signed=True)
            group = escape(str(operation.get("group_name") or "Grupo desconocido"))
            side = escape(str(operation.get("side") or "—").upper())
            reason = escape(str(operation.get("close_reason") or "Cierre sin detalle"))
            entries.append(
                f"\n📡 <b>Grupo</b>: {group}\n"
                f"↕️ <b>Operación</b>: {side}\n"
                f"📊 <b>Resultado</b>: {outcome} · {amount}\n"
                f"🧾 <b>Cierre</b>: {reason}"
            )

        messages = []
        current = ""
        for entry in entries:
            candidate = f"{current}\n\n{entry}" if current else entry
            if len(candidate) > 3500 and current:
                messages.append(current)
                current = entry
            else:
                current = candidate
        if current:
            messages.append(current)
        return messages

    @staticmethod
    def _keyboard(rows: list[list[tuple[str, str]]]) -> dict:
        return {"inline_keyboard": [
            [{"text": title, "callback_data": data} for title, data in row]
            for row in rows
        ]}

    async def _send_menu(self, chat_id: int, text: str = "Panel OroTelegram · solo acceso privado autorizado.") -> None:
        keyboard = self._keyboard([
            [("Estado", "status"), ("Lectura", "reading")],
            [("Grupos", "groups"), ("Señales programadas", "scheduled")],
            [("Copia DEMO", "copy"), ("Operación", "trade")],
            [("Modo Crucero", "cruise_mode")],
            [("Pips entrada", "entry_pips")],
            [("Caducidad pendiente", "pending_pips")],
            [("Resultados", "results"), ("Historial", "history")],
            [("Saldo", "balance"), ("Historial saldo", "balance_history")],
            [("Mensajes recientes", "recent")],
            [("Ayuda", "help")],
        ])
        await self._send_message(chat_id, text, keyboard)

    async def _show_pending_expiration_pips(
        self, chat_id: int, notice: str = "",
    ) -> None:
        result = await self._dispatch("pending_expiration_pips_state")
        if not result.get("ok", True) or "pending_expiration_pips" not in result:
            await self._send_message(
                chat_id, self._result_text(result),
                self._keyboard([[("Menú", "home")]]),
            )
            return
        expiration = float(result["pending_expiration_pips"])
        down = max(0.0, round(expiration - 5.0, 1))
        up = min(1000.0, round(expiration + 5.0, 1))
        prefix = f"{notice}\n\n" if notice else ""
        text = (
            f"{prefix}Caducidad de entradas pendientes: "
            f"<b>{expiration:.1f} pips</b>.\n"
            "Cancela la orden programada si el precio se aleja a favor esa distancia "
            "antes de que se active. Rango permitido: 0–1000 pips.\n\n"
            "Ajusta en pasos de 5 aquí o envía /pending_pips 40 "
            "para indicar un valor con un decimal."
        )
        keyboard = self._keyboard([
            [("−5", f"pending_pips:set:{down:.1f}"),
             ("+5", f"pending_pips:set:{up:.1f}")],
            [("Menú", "home")],
        ])
        await self._send_message(chat_id, text, keyboard)

    async def _show_entry_pips(self, chat_id: int, notice: str = "") -> None:
        result = await self._dispatch("entry_pips_state")
        if not result.get("ok", True) or "max_immediate_entry_pips" not in result:
            await self._send_message(
                chat_id, self._result_text(result),
                self._keyboard([[("Menú", "home")]]),
            )
            return
        maximum = float(result["max_immediate_entry_pips"])
        down = max(0.0, round(maximum - 0.5, 1))
        up = min(15.0, round(maximum + 0.5, 1))
        prefix = f"{notice}\n\n" if notice else ""
        text = (
            f"{prefix}Máximo de entrada inmediata: <b>{maximum:.1f} pips</b>.\n"
            "Hasta ese avance favorable entra a mercado; por encima deja la orden "
            "pendiente en el precio de señal. Máximo permitido: 15.0 pips.\n\n"
            "Puedes ajustarlo en pasos de 0.5 aquí o enviar /entry_pips 10.5 "
            "para indicar un valor con un decimal."
        )
        keyboard = self._keyboard([
            [("−0.5", f"entry_pips:set:{down:.1f}"),
             ("+0.5", f"entry_pips:set:{up:.1f}")],
            [("Menú", "home")],
        ])
        await self._send_message(chat_id, text, keyboard)

    async def _show_cruise_mode(self, chat_id: int, notice: str = "") -> None:
        result = await self._dispatch("cruise_mode_state")
        if not result.get("ok", True) or "cruise_enabled" not in result:
            await self._send_message(
                chat_id, self._result_text(result),
                self._keyboard([[("Menú", "home")]]),
            )
            return
        enabled = bool(result["cruise_enabled"])
        state = "ACTIVADO" if enabled else "DESACTIVADO"
        detail = (
            "Al llegar a +100 pips, continuará el trailing de Crucero."
            if enabled else
            "Al llegar a +100 pips, cerrará en el TP de la señal si es de +100 pips o más; "
            "si es menor, cerrará al llegar a +100."
        )
        prefix = f"{notice}\n\n" if notice else ""
        text = f"{prefix}Modo Crucero: <b>{state}</b>.\n{detail}"
        keyboard = self._keyboard([
            [("Desactivar" if enabled else "Activar",
              f"cruise_mode:set:{0 if enabled else 1}")],
            [("Menú", "home")],
        ])
        await self._send_message(chat_id, text, keyboard)

    async def _show_status(self, chat_id: int) -> None:
        result = await self._dispatch("status")
        text = self._result_text(result)
        await self._send_message(chat_id, text, self._keyboard([[("Menú", "home")]]))

    async def _show_history(self, chat_id: int, page: int = 0) -> None:
        page = max(0, int(page))
        result = await self._dispatch("trade_history", {"page": page})
        if not result.get("ok", True):
            await self._send_message(
                chat_id, self._result_text(result),
                self._keyboard([[("Menú", "home")]]),
            )
            return

        entries = result.get("entries") or []
        if not entries:
            text = "Historial de señales\nTodavía no hay señales detectadas."
        else:
            lines = ["Historial de señales · más recientes primero"]
            for entry in entries:
                decision = {
                    "ignored": "Ignorada",
                    "executed": "Ejecutada",
                    "pending": "Pendiente",
                }.get(entry.get("execution_status"), "Desconocida")
                trade_status = entry.get("trade_status")
                if trade_status == "in_progress":
                    state = "En proceso"
                    if entry.get("progress"):
                        state += f" · {entry['progress']}"
                elif trade_status == "closed":
                    state = f"Cerrada · {entry.get('close_reason') or 'causa no indicada'}"
                elif trade_status == "pending":
                    state = "Esperando entrada"
                else:
                    state = "—"
                lines.append(
                    f"\n{format_history_timestamp(entry['signal_at'])} · {entry['group_name'][:70]}\n"
                    f"{entry['side']} · {decision} · {state}"
                )
                reason = entry.get("execution_reason")
                if reason and entry.get("execution_status") != "executed":
                    lines.append(f"Motivo: {str(reason)[:180]}")
            text = "\n".join(lines)

        navigation = []
        if page > 0:
            navigation.append(("Más recientes", f"history:{page - 1}"))
        if result.get("has_more"):
            navigation.append(("Más antiguos", f"history:{page + 1}"))
        keyboard_rows = [navigation] if navigation else []
        keyboard_rows.append([("Actualizar", "history"), ("Menú", "home")])
        await self._send_message(chat_id, text, self._keyboard(keyboard_rows))

    async def _show_results(self, chat_id: int, report_date: date | None = None) -> None:
        today = self._bogota_now().date()
        selected_date = report_date or (today - timedelta(days=1))
        if selected_date >= today:
            selected_date = today - timedelta(days=1)
        result = await self._dispatch("daily_report", {"date": selected_date.isoformat()})
        if not result.get("ok", True):
            await self._send_message(
                chat_id, self._result_text(result),
                self._keyboard([[ ("Actualizar", f"results:{selected_date.isoformat()}"), ("Menú", "home") ]]),
            )
            return
        report = result.get("report") or {}
        if not report.get("ready", False):
            waiting = int(report.get("waiting") or 0)
            text = (
                f"⏳ El informe del {selected_date:%d/%m/%Y} espera a que cierre "
                f"{waiting} señal(es) activa(s)."
            )
            await self._send_message(
                chat_id, text,
                self._keyboard([[ ("Actualizar", f"results:{selected_date.isoformat()}"), ("Menú", "home") ]]),
            )
            return
        nav = [
            ("Día anterior", f"results:{(selected_date - timedelta(days=1)).isoformat()}"),
            ("Día siguiente", f"results:{min(today - timedelta(days=1), selected_date + timedelta(days=1)).isoformat()}"),
        ]
        keyboard = self._keyboard([
            nav,
            [("Actualizar", f"results:{selected_date.isoformat()}"), ("Menú", "home")],
        ])
        chunks = self.format_daily_stage_report(report)
        for index, chunk in enumerate(chunks):
            await self._send_message(
                chat_id, chunk, keyboard if index == len(chunks) - 1 else None,
                parse_mode="HTML",
            )

    @staticmethod
    def _format_money(value: float, currency: str, *, signed: bool = False) -> str:
        number = abs(float(value))
        localized = f"{number:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
        prefix = "−" if float(value) < 0 else "+" if signed else ""
        return f"{prefix}${localized} {escape(str(currency))}".strip()

    async def _show_balance(self, chat_id: int) -> None:
        result = await self._dispatch("balance")
        summary = result.get("summary")
        if not summary:
            text = "Saldo no inicializado. Activa la copia DEMO para fijar el saldo inicial."
        else:
            currency = str(summary["currency"])
            text = (
                "💰 <b>SALDO DE SEGUIMIENTO</b>\n"
                f"Saldo actual: <b>{self._format_money(summary['balance'], currency)}</b>\n"
                f"Inicial: {self._format_money(summary['initial_balance'], currency)}"
                f" · P&amp;L bruto acumulado: "
                f"{self._format_money(summary['cumulative_profit'], currency, signed=True)}\n"
                "<i>No se actualiza en vivo.</i>"
            )
        await self._send_message(
            chat_id, text,
            self._keyboard([[("Historial saldo", "balance_history"), ("Menú", "home")]]),
            parse_mode="HTML" if summary else None,
        )

    async def _show_balance_history(self, chat_id: int, page: int = 0) -> None:
        page = max(0, int(page))
        result = await self._dispatch("balance_history", {"page": page})
        if not result.get("initialized"):
            text = "Historial de saldo no inicializado. Activa la copia DEMO primero."
        else:
            entries = result.get("entries") or []
            lines = ["🗓 <b>HISTORIAL DIARIO · P&amp;L BRUTO</b>"]
            for entry in entries:
                currency = str(entry["currency"])
                daily = self._format_money(entry["daily_profit"], currency, signed=True)
                closing = self._format_money(entry["closing_balance"], currency)
                lines.append(
                    f"{escape(str(entry['date']))} · corte: {closing} · día: <b>{daily}</b>"
                )
            text = "\n".join(lines)
            if not entries:
                text += "\nTodavía no hay días registrados."

        navigation = []
        if page > 0:
            navigation.append(("Días más recientes", f"balance_history:{page - 1}"))
        if result.get("has_more"):
            navigation.append(("Días anteriores", f"balance_history:{page + 1}"))
        keyboard_rows = [navigation] if navigation else []
        keyboard_rows.append([("Actualizar", "balance_history"), ("Saldo", "balance"), ("Menú", "home")])
        await self._send_message(
            chat_id, text, self._keyboard(keyboard_rows),
            parse_mode="HTML" if result.get("initialized") else None,
        )

    async def _show_reading(self, chat_id: int, notice: str | None = None) -> None:
        state = await self._dispatch("reading_state")
        selected = state.get("selected", [])
        groups = ", ".join(selected[:10]) if selected else "ninguno"
        if len(selected) > 10:
            groups += f" y {len(selected) - 10} más"
        status = "ACTIVA" if state.get("active") else "DETENIDA"
        connection = "conectada" if state.get("connected") else "desconectada"
        action = "Detener lectura" if state.get("active") else "Iniciar lectura"
        rows = [[(action, "reading:toggle")], [("Seleccionar grupos", "groups"), ("Menú", "home")]]
        prefix = f"{notice}\n\n" if notice else ""
        await self._send_message(
            chat_id,
            f"{prefix}Lectura: {status}\nSesión Telegram: {connection}\nGrupos seleccionados: {groups}",
            self._keyboard(rows),
        )

    async def _show_scheduled_signals(self, chat_id: int, notice: str | None = None) -> None:
        result = await self._dispatch("scheduled_signals")
        signals = result.get("signals") or []
        prefix = f"{notice}\n\n" if notice else ""
        if not signals:
            await self._send_message(
                chat_id, prefix + "No hay señales programadas esperando entrada.",
                self._keyboard([[ ("Actualizar", "scheduled"), ("Menú", "home") ]]),
            )
            return
        lines = ["Señales programadas en MT5 · órdenes pendientes de activar"]
        rows = []
        for signal in signals:
            pending_id = str(signal["chat_id"])
            group = str(signal.get("group", "Señal"))[:55]
            lines.append(
                f"\n{group}\n{signal.get('side', '?')} · {signal.get('symbol', '—')} · "
                f"{signal.get('pending_count', 0)} órdenes pendientes\n"
                f"Precio pendiente: {signal.get('entry', '—')} · SL: {signal.get('sl', '—')}\n"
                f"TP: {signal.get('tp', '—')} · desde {signal.get('created', '—')}"
            )
            rows.append([
                (f"Mantener · {group[:22]}", f"scheduled:keep:{pending_id}"),
                (f"Cancelar · {group[:22]}", f"scheduled:cancel:{pending_id}"),
            ])
        rows.append([("Cancelar todas", "scheduled:cancel_all")])
        rows.append([("Actualizar", "scheduled"), ("Menú", "home")])
        await self._send_message(chat_id, prefix + "\n".join(lines), self._keyboard(rows))

    async def _show_groups(self, chat_id: int, page: int, notice: str | None = None) -> None:
        state = await self._dispatch("groups_state")
        groups = state.get("groups", [])
        if not state.get("connected"):
            await self._send_message(chat_id, "Conecta primero la cuenta de Telegram en OroTelegram.", self._keyboard([[("Menú", "home")]]))
            return
        if state.get("active"):
            await self._send_message(chat_id, "Detén la lectura antes de cambiar los grupos.", self._keyboard([[("Lectura", "reading")]]))
            return
        if not groups:
            await self._send_message(chat_id, "No hay grupos disponibles en la sesión de Telegram.", self._keyboard([[("Menú", "home")]]))
            return
        total_pages = max(1, (len(groups) + GROUPS_PER_PAGE - 1) // GROUPS_PER_PAGE)
        page = min(page, total_pages - 1)
        start = page * GROUPS_PER_PAGE
        page_groups = groups[start:start + GROUPS_PER_PAGE]
        rows = []
        for offset, group in enumerate(page_groups, start=start):
            marker = "✅ " if group["selected"] else "▫️ "
            rows.append([(marker + group["name"][:48], f"group:{offset}:{page}")])
        nav = []
        if page > 0:
            nav.append(("◀", f"groups:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(("▶", f"groups:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([("Iniciar / ver lectura", "reading"), ("Menú", "home")])
        selected_count = sum(1 for group in groups if group["selected"])
        prefix = f"{notice}\n\n" if notice else ""
        await self._send_message(
            chat_id,
            f"{prefix}Selecciona varios grupos. Seleccionados: {selected_count} · página {page + 1}/{total_pages}",
            self._keyboard(rows),
        )

    async def _show_copy(self, chat_id: int, notice: str | None = None) -> None:
        state = await self._dispatch("copy_state")
        armed = bool(state.get("armed"))
        status = "ARMADA" if armed else "PAUSADA"
        action = ("Pausar nuevas entradas", "copy:pause") if armed else ("Armar copia DEMO", "copy:arm")
        text = (
            f"Copia: {status}\n"
            f"Modo: DEMO MT5\n"
            f"Símbolo: {state.get('symbol', '—')} · Lote por orden: {state.get('volume', '—')}\n"
            f"Secuencia: {state.get('sequence', '—')}"
        )
        prefix = f"{notice}\n\n" if notice else ""
        await self._send_message(
            chat_id,
            prefix + text,
            self._keyboard([[action], [("Estado", "status"), ("Menú", "home")]]),
        )

    async def _send_help(self, chat_id: int) -> None:
        text = (
            "Comandos disponibles:\n"
            "/menu · abrir módulos\n"
            "/status · consultar estado\n"
            "/entry_pips 10.5 · máximo de entrada inmediata (0–15)\n"
            "/pending_pips 40 · caducidad de pendientes en pips (0–1000)\n"
            "/history · historial de señales\n"
            "/scheduled · señales programadas\n"
            "/balance · consultar saldo de seguimiento\n"
            "/balance_history · historial diario de saldo\n"
            "/lot 0.01 · cambiar lote por orden\n"
            "/symbol XAUUSDm · cambiar símbolo\n\n"
            "También puedes enviarme un sticker para clasificarlo como BUY, SELL o TP1–TP3."
        )
        await self._send_message(chat_id, text, self._keyboard([[("Menú", "home")]]))

    async def _receive_sticker(self, chat_id: int, sticker: dict) -> None:
        file_id = sticker.get("file_id")
        if not file_id:
            await self._send_message(chat_id, "No pude obtener el archivo de ese sticker.")
            return
        try:
            file_info = await self._api("getFile", {"file_id": file_id})
            file_path = str(file_info.get("file_path") or "")
            file_size = int(file_info.get("file_size") or 0)
            if not file_path or file_size > MAX_STICKER_BYTES:
                raise RuntimeError("El archivo está vacío o supera el límite de descarga.")
            content = await asyncio.to_thread(self._download_file, file_path)
            suffix = Path(file_path).suffix.lower()
            local_path = MEDIA_DIR / f"control-sticker-{uuid.uuid4().hex}{suffix or '.webp'}"
            await asyncio.to_thread(self._write_file, local_path, content)
        except Exception as exc:
            await self._send_message(chat_id, f"No pude descargar el sticker: {exc}")
            return
        while len(self.pending_stickers) >= 10:
            oldest_key = next(iter(self.pending_stickers))
            old_path = self.pending_stickers.pop(oldest_key)
            try:
                old_path.unlink(missing_ok=True)
            except OSError:
                pass
        key = secrets.token_hex(5)
        self.pending_stickers[key] = local_path
        rows = [
            [("BUY", f"sticker:{key}:BUY"), ("SELL", f"sticker:{key}:SELL")],
            [("TP1", f"sticker:{key}:TP1"), ("TP2", f"sticker:{key}:TP2"), ("TP3", f"sticker:{key}:TP3")],
        ]
        try:
            await self._send_message(chat_id, "Sticker recibido. Elige la acción que representa:", self._keyboard(rows))
        except Exception:
            self.pending_stickers.pop(key, None)
            local_path.unlink(missing_ok=True)
            raise

    async def _classify_sticker(self, chat_id: int, data: str) -> None:
        parts = data.split(":")
        if len(parts) != 3 or parts[2] not in {"BUY", "SELL", "TP1", "TP2", "TP3"}:
            await self._send_message(chat_id, "Clasificación no válida.")
            return
        path = self.pending_stickers.pop(parts[1], None)
        if path is None or not path.is_file():
            await self._send_message(chat_id, "Ese sticker ya venció. Envíalo de nuevo para clasificarlo.")
            return
        try:
            await asyncio.to_thread(save_sticker_action, str(path), None, parts[2],
                                    APP_DIR / "sticker_actions.json")
        except Exception as exc:
            await self._send_message(chat_id, f"No pude guardar la clasificación: {exc}")
            return
        finally:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        await self._send_message(
            chat_id,
            f"Sticker guardado como {parts[2]}. Se aplicará cuando el lector reciba ese mismo archivo.",
            self._keyboard([[("Menú", "home")]]),
        )

    def _download_file(self, file_path: str) -> bytes:
        url = f"https://api.telegram.org/file/bot{self.token}/{quote(file_path, safe='/')}"
        try:
            with urlopen(url, timeout=35) as response:
                content = response.read(MAX_STICKER_BYTES + 1)
        except (HTTPError, URLError, TimeoutError, OSError):
            raise RuntimeError("falló la descarga desde Telegram.") from None
        if len(content) > MAX_STICKER_BYTES:
            raise RuntimeError("el sticker supera el límite de descarga.")
        if not content:
            raise RuntimeError("Telegram devolvió un archivo vacío.")
        return content

    @staticmethod
    def _write_file(path: Path, content: bytes) -> None:
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    async def _send_message(
        self, chat_id: int, text: str, reply_markup: dict | None = None,
        parse_mode: str | None = None, reply_to_message_id: int | None = None,
    ) -> dict:
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {
                "message_id": int(reply_to_message_id),
                "allow_sending_without_reply": True,
            }
        return await self._api("sendMessage", payload)

    @classmethod
    def _append_closing_details(
        cls, text: str, event: dict, *, partial_amount_label: str | None = None,
        include_balance: bool = True,
    ) -> str:
        currency = str(event.get("currency") or "USD")
        if event.get("sequence_closed"):
            total = event.get("gross_profit")
            if total is not None:
                text += (
                    "\n📈 <b>Resultado Total</b>: "
                    f"{cls._format_money(total, currency, signed=True)}"
                )
            elif event.get("pnl_error"):
                text += (
                    "\n⚠️ <b>Resultado Total</b>: no disponible · "
                    f"{escape(str(event['pnl_error']))}"
                )
            balance_update = event.get("balance_update")
            if include_balance and balance_update:
                text += (
                    "\n💰 <b>Saldo de seguimiento</b>: "
                    f"{cls._format_money(balance_update['balance_after'], balance_update['currency'])}"
                )
        elif partial_amount_label and event.get("closed_order_profit") is not None:
            text += (
                f"\n💵 <b>{escape(partial_amount_label)}</b>: "
                f"{cls._format_money(event['closed_order_profit'], currency, signed=True)}"
            )
        elif event.get("pnl_error"):
            text += f"\n⚠️ No se pudo obtener el resultado: {escape(str(event['pnl_error']))}"
        return text

    @staticmethod
    def _trade_common_lines(event: dict) -> str:
        side = str(event.get("side") or "?").upper()
        icon = "🟢" if side == "BUY" else "🔴" if side == "SELL" else "⚪"
        group_name = event.get("group_name")
        lines = []
        if group_name:
            lines.append(f"📡 <b>Grupo</b>: {escape(str(group_name))}")
        lines.extend([
            f"{icon} <b>Tipo de Operación</b>: {escape(side)}",
            f"💰 <b>Divisa</b>: {escape(str(event.get('symbol') or '?'))}",
            "🖥️ <b>Real/Demo</b>: DEMO",
        ])
        market_price = event.get("market_price")
        if market_price is not None:
            try:
                digits = max(0, min(8, int(event.get("market_price_digits", 2))))
                rendered = f"{float(market_price):.{digits}f}"
                lines.append(f"💹 <b>Precio del mercado</b>: {rendered}")
            except (TypeError, ValueError):
                pass
        return "\n".join(lines)

    @classmethod
    def _format_targets(cls, targets, profits=None, currency: str = "USD") -> list[str]:
        values = list(targets or [])
        profit_values = list(profits or [])
        complete = len(values) >= 3 and values[0] is not None and values[1] is not None
        labels = []
        icons = ("🥉", "🥈", "🥇")
        display_count = len(values) if len(values) in (2, 3) else 3
        for index, icon in enumerate(icons[:display_count]):
            value = values[index] if index < len(values) else None
            value_text = ("OPEN" if complete and index == 2 else "Pendiente") if value is None else f"{float(value):g}"
            profit = profit_values[index] if index < len(profit_values) else None
            if profit is not None:
                money = cls._format_money(float(profit), currency, signed=True)
                money = money.rsplit(" ", 1)[0] if " " in money else money
                value_text += f" ({money})"
            labels.append(f"{icon} <b>TP{index + 1}</b>: {value_text}")
        return labels

    @staticmethod
    def _format_entry_average(value) -> str:
        if value is None:
            return "📍 <b>Entrada Promedio</b>: No disponible"
        return f"📍 <b>Entrada Promedio</b>: {float(value):.0f}"

    @classmethod
    def _format_money_amount(cls, value, currency: str) -> str:
        if value is None:
            return ""
        rendered = cls._format_money(float(value), currency, signed=True)
        return rendered.rsplit(" ", 1)[0] if " " in rendered else rendered

    @classmethod
    def _visionarios_result_suffix(cls, money, pips, currency: str) -> str:
        parts = []
        if money is not None:
            parts.append(cls._format_money_amount(money, currency))
        if pips is not None:
            parts.append(f"({float(pips):+.0f})")
        return " " + " ".join(parts) if parts else ""

    @classmethod
    def _format_visionarios_level_block(cls, event: dict, leg: dict) -> list[str]:
        side = str(event.get("side") or "").upper()
        currency = str(event.get("currency") or "USD")
        multiple_targets = len(event.get("targets") or []) > 1
        tp_name = f"TP{int(leg.get('tp_index') or 1)}" if multiple_targets else "TP"
        entry = leg.get("entry_price") or leg.get("pending_price")
        if entry is None:
            entry = event.get("reentry") if leg.get("stage") == "reentry" else event.get("entry")
        if entry is None:
            return []
        entry = float(entry)
        sign = 1.0 if side == "BUY" else -1.0
        lines = [f"📍 <b>Entrada</b>: {entry:g}"]

        reentry_tp_active = (
            str(leg.get("stage") or "").casefold() == "reentry"
            and leg.get("be_done") and leg.get("reentry_tp") is not None
        )
        target = (
            leg.get("reentry_tp") if reentry_tp_active
            else leg.get("signal_tp", leg.get("tp"))
        )
        if target is not None:
            target = float(target)
            pips = ((target - entry) if side == "BUY" else (entry - target)) * 10
            suffix = cls._visionarios_result_suffix(leg.get("tp_profit_est"), pips, currency)
            label = (
                "TP reentrada" if reentry_tp_active
                else tp_name if leg.get("tp_active", leg.get("tp") is not None)
                else f"{tp_name} señal"
            )
            lines.append(f"├ 🎯 <b>{label}</b>: {target:g}{suffix}")
            if not reentry_tp_active and not leg.get("tp_active", leg.get("tp") is not None):
                lines[-1] += " <i>(retirado de MT5)</i>"
        else:
            lines.append(f"├ 🎯 <b>{tp_name}</b>: Pendiente")

        stop = leg.get("sl")
        if stop is not None:
            stop = float(stop)
            pips = ((stop - entry) if side == "BUY" else (entry - stop)) * 10
            suffix = cls._visionarios_result_suffix(leg.get("sl_profit_est"), pips, currency)
            lines.append(f"├ ❌ <b>SL</b>: {stop:g}{suffix}")
        else:
            lines.append("├ ❌ <b>SL</b>: Pendiente")

        be = leg.get("be_price")
        if be is None:
            be = entry + sign * 0.3
        be = float(be)
        be_pips = ((be - entry) if side == "BUY" else (entry - be)) * 10
        suffix = cls._visionarios_result_suffix(leg.get("be_profit_est"), be_pips, currency)
        be_label = "BE" if leg.get("be_published") else "BE gestión"
        lines.append(f"└ 🔒 <b>{be_label}</b>: {be:g}{suffix}")
        return lines

    @staticmethod
    def format_trade_notification(event: dict) -> str | None:
        event_type = event.get("type")
        side = str(event.get("side") or "?").upper()
        symbol = str(event.get("symbol") or "?")
        common = TelegramControlBot._trade_common_lines(event)
        if event.get("strategy") == "visionarios":
            currency = str(event.get("currency") or "USD")
            direction_emoji = "🟢" if side == "BUY" else "🔴"
            legs = event.get("legs") or []
            single_target = len(event.get("targets") or []) <= 1
            if event.get("volume") is not None:
                common += f"\n⚖️ <b>Lote por orden</b>: {float(event.get('volume') or 0):g}"
            if event_type in {"visionarios_opened", "visionarios_reentry_opened"}:
                if event_type == "visionarios_reentry_opened" or event.get("activation_role") == "reentry":
                    title = "🔄 <b>Reentrada iniciada</b>"
                elif event.get("race_active"):
                    title = "⚖️ <b>Entrada y reentrada programadas</b>"
                else:
                    title = "🚀 <b>Operación iniciada</b>"
                lines = [title, "", common]
                for index, leg in enumerate(legs, 1):
                    tp_name = "TP" if single_target else f"TP{leg.get('tp_index', index)}"
                    stage_name = "Reentrada" if leg.get("stage") == "reentry" else "Entrada inicial"
                    entry = float(leg.get("entry_price") or leg.get("pending_price") or event.get("entry") or 0)
                    show_stage = (event.get("race_active") or event.get("activation_role") == "reentry"
                                  or event_type == "visionarios_reentry_opened")
                    if show_stage:
                        lines.append(f"\n📋 <b>{stage_name}" + (f" · {tp_name}" if not single_target else "") + "</b>")
                    if leg.get("pending"):
                        lines.append(f"⏳ <b>Entrada pendiente</b>: {float(leg.get('pending_price') or entry):g}")
                    lines.extend(TelegramControlBot._format_visionarios_level_block(event, leg))
                return "\n".join(lines)
            if event_type == "visionarios_reentry_pending":
                lines = [f"🔄 <b>Reentrada programada</b>", "", common,
                         f"📍 <b>Entrada inicial</b>: {float(event.get('entry') or 0):g}",
                         f"🔄 <b>Reentrada</b>: {float(event.get('reentry') or 0):g}"]
                for index, leg in enumerate(legs, 1):
                    entry = float(leg.get("pending_price") or event.get("reentry") or 0)
                    target, stop = leg.get("tp"), leg.get("sl")
                    if target is not None:
                        suffix = TelegramControlBot._visionarios_result_suffix(
                            leg.get("tp_profit_est"), abs(float(target) - entry) * 10, currency,
                        )
                        name = "TP" if single_target else f"TP{leg.get('tp_index', index)}"
                        lines.append(f"🎯 <b>{name}</b>: {float(target):g}{suffix}")
                    if stop is not None:
                        suffix = TelegramControlBot._visionarios_result_suffix(
                            leg.get("sl_profit_est"), -abs(float(stop) - entry) * 10, currency,
                        )
                        lines.append(f"🛑 <b>SL</b>: {float(stop):g}{suffix}")
                return "\n".join(lines)
            if event_type == "visionarios_pending_filled":
                leg = event.get("leg") or {}
                entry = float(leg.get("entry_price") or event.get("entry") or 0)
                tp, sl = leg.get("tp"), leg.get("sl")
                title = "Reentrada iniciada" if leg.get("stage") == "reentry" else "Operación iniciada"
                lines = [f"⚡ <b>{title}</b>", "", common,
                         f"📍 <b>Entrada</b>: {entry:g}"]
                if tp is not None:
                    name = "TP" if single_target else f"TP{leg.get('tp_index', 1)}"
                    suffix = TelegramControlBot._visionarios_result_suffix(
                        leg.get("tp_profit_est"), abs(float(tp) - entry) * 10, currency,
                    )
                    lines.append(f"🎯 <b>{name}</b>: {float(tp):g}{suffix}")
                if sl is not None:
                    suffix = TelegramControlBot._visionarios_result_suffix(
                        leg.get("sl_profit_est"), -abs(float(sl) - entry) * 10, currency,
                    )
                    lines.append(f"🛑 <b>SL</b>: {float(sl):g}{suffix}")
                return "\n".join(lines)
            if event_type == "visionarios_race_resolved":
                if event.get("role") == "reentry":
                    return (f"🔄 <b>Reentrada activada primero</b>\n\n{common}\n"
                            "La entrada inicial se descartó. Si esta reentrada alcanza su SL, la secuencia termina.")
                return (f"🚀 <b>Entrada inicial activada primero</b>\n\n{common}\n"
                        "La reentrada se conserva para después de que todas las órdenes iniciales cierren por SL.")
            if event_type == "visionarios_pending_expired":
                leg = event.get("leg") or {}
                title = "Reentrada pendiente cancelada" if leg.get("stage") == "reentry" else "Entrada pendiente cancelada"
                return (f"⌛ <b>{title}</b>\n\n{common}\n"
                        f"📍 <b>Precio pendiente</b>: {float(leg.get('pending_price') or event.get('entry') or 0):g}\n"
                        f"💵 <b>Dinero realizado</b>: $0.00 {currency}")
            if event_type == "visionarios_reentry_cancelled":
                return (f"⌛ <b>Reentrada pendiente cancelada</b>\n\n{common}\n"
                        "📋 <b>Motivo</b>: La entrada inicial terminó sin alcanzar el SL.")
            if event_type == "visionarios_target_before_fill":
                return (f"🎯 <b>Pendiente cancelada antes de activarse</b>\n\n{common}\n"
                        f"🎯 <b>TP alcanzado</b>: {float(event.get('target') or 0):g}\n"
                        f"💵 <b>Dinero realizado</b>: $0.00 {currency}")
            if event_type == "visionarios_deleted":
                return f"🗑️ <b>Señal eliminada</b>\n\n{common}\n⚠️ <b>Causa</b>: Eliminado por Experto"
            if event_type == "visionarios_invalidated":
                return (f"⛔️ <b>Señal invalidada</b>\n\n{common}\n"
                        "📋 <b>Detalle</b>: posiciones cerradas y órdenes pendientes canceladas.")
            if event_type == "visionarios_expert_cancelled":
                executed = any(
                    leg.get("position_id") or leg.get("entry_price")
                    for leg in event.get("legs") or []
                )
                detail = (
                    "posiciones cerradas y órdenes pendientes canceladas."
                    if executed
                    else "entrada pendiente cancelada antes de activarse."
                )
                return (f"⛔️ <b>Señal cancelada por el experto</b>\n\n{common}\n"
                        f"📋 <b>Detalle</b>: {detail}")
            if event_type == "visionarios_expert_cancel_failed":
                return (f"⚠️ <b>Cancelación del experto no confirmada</b>\n\n{common}\n"
                        "MT5 no confirmó todos los cierres; OroTelegramV2 volverá a intentarlo.")
            if event_type == "visionarios_invalidation_failed":
                return (f"⚠️ <b>Señal invalidada</b>\n\n{common}\n"
                        "⚠️ <b>Detalle</b>: MT5 no confirmó todos los cierres o cancelaciones; revisa las órdenes.")
            if event_type == "visionarios_targets":
                lines = [f"🛠️ <b>Niveles de operación actualizados</b>", "", common]
                for index, leg in enumerate(legs, 1):
                    target = leg.get("tp")
                    entry = float(leg.get("entry_price") or leg.get("pending_price") or event.get("entry") or 0)
                    if target is not None:
                        name = "TP" if single_target else f"TP{leg.get('tp_index', index)}"
                        suffix = TelegramControlBot._visionarios_result_suffix(
                            leg.get("tp_profit_est"), abs(float(target) - entry) * 10, currency,
                        )
                        lines.append(f"🎯 <b>{name}</b>: {float(target):g}{suffix}")
                    stop = leg.get("sl")
                    if stop is not None:
                        name = "SL" if single_target else f"SL{leg.get('tp_index', index)}"
                        suffix = TelegramControlBot._visionarios_result_suffix(
                            leg.get("sl_profit_est"), -abs(float(stop) - entry) * 10, currency,
                        )
                        lines.append(f"🛑 <b>{name}</b>: {float(stop):g}{suffix}")
                return "\n".join(lines)
            if event_type == "visionarios_be":
                leg = event.get("leg") or {}
                protected_sl = leg.get("sl")
                lines = [f"🛡️ <b>Protección activada</b>", "", common,
                         f"📋 <b>SL Protegido</b>: {float(protected_sl or 0):g} (+3)"]
                lines.extend(TelegramControlBot._format_visionarios_level_block(event, leg))
                return "\n".join(lines)
            if event_type == "visionarios_cruise":
                leg = event.get("leg") or {}
                gain = TelegramControlBot._visionarios_result_suffix(
                    leg.get("floating_profit_est"), leg.get("floating_pips"), currency,
                ).strip()
                lines = [f"🚢 <b>Crucero activado</b>", "", common,
                         f"📈 <b>Ganancia alcanzada</b>: {gain or '(+100)' }",
                         "🛡️ <b>Piso del SL</b>: (+90)"]
                lines.extend(TelegramControlBot._format_visionarios_level_block(event, leg))
                return "\n".join(lines)
            if event_type == "visionarios_leg_closed":
                leg = event.get("leg") or {}
                reason = str(leg.get("exit_reason") or "Cierre")
                profit = float(event.get("profit") or 0)
                pips = float(event.get("pips") or 0)
                level = int(leg.get("tp_index") or 1)
                level_suffix = "" if single_target else f" · TP{level}"
                if reason == "tp":
                    close_title = "TP alcanzado" if single_target else f"TP{level} alcanzado"
                elif reason == "tp_100":
                    close_title = "Cierre en +100 pips" if single_target else f"TP{level} · +100 pips"
                elif reason in {"cruise", "cruise_floor"}:
                    close_title = "TP por Crucero" if single_target else f"TP por Crucero · TP{level}"
                elif reason == "sl" and pips >= 0:
                    # MT5 records any protective-stop execution as DEAL_REASON_SL,
                    # even when the stop was moved to breakeven/profit. Keep the
                    # per-leg notification aligned with the realized outcome.
                    close_title = "Cierre en breakeven" if single_target else f"Cierre en breakeven · TP{level}"
                elif reason == "sl":
                    close_title = "SL ejecutado" if single_target else f"SL ejecutado · TP{level}"
                else:
                    close_title = "Operación cerrada"
                lines = [
                    f"📊 <b>{close_title}</b>",
                    "", common,
                ]
                if event.get("closure_cause"):
                    lines.append(f"⚠️ <b>Causa de cierre</b>: {escape(str(event['closure_cause']))}")
                lines.extend(TelegramControlBot._format_visionarios_level_block(event, leg))
                result_label = "Dinero Ganado" if profit >= 0 else "Dinero Perdido"
                result = TelegramControlBot._visionarios_result_suffix(profit, pips, currency).strip()
                lines.append(f"💵 <b>{result_label}</b>: {result}")
                return "\n".join(lines)
            if event_type == "visionarios_closed":
                profit = float(event.get("profit") or 0)
                pips = float(event.get("total_pips") or 0)
                outcome = escape(str(event.get("outcome") or "Cierre"))
                return (f"✅ <b>Secuencia finalizada · {outcome}</b>\n\n{common}\n"
                        f"📈 <b>Resultado Total</b>: {TelegramControlBot._visionarios_result_suffix(profit, pips, currency).strip()}")
            if event_type == "visionarios_cancelled":
                cancelled_stages = {
                    str(leg.get("stage") or "initial")
                    for leg in event.get("legs") or []
                    if leg.get("exit_reason") in {"expired_favorable_pips", "cancelled", "target_before_fill"}
                }
                if cancelled_stages >= {"initial", "reentry"}:
                    title = "Entrada y reentrada pendientes canceladas"
                elif "reentry" in cancelled_stages:
                    title = "Reentrada pendiente cancelada"
                else:
                    title = "Entrada pendiente cancelada"
                return f"⌛ <b>{title}</b>\n\n{common}"
            return None
        volume = float(event.get("volume") or 0)
        tickets = event.get("tickets") or []
        order_count = len(tickets)
        total_order_count = int(event.get("total_orders") or order_count)
        lot_line = (
            f"⚖️ <b>Lote Total</b>: {volume * total_order_count:g} ({volume:g} c/u)"
            if volume and order_count else None
        )

        if event_type == "opened":
            title = "Operación Abierta Parcialmente" if event.get("partial") else "Operación Iniciada"
            text = f"🚀 <b>{title}</b>\n\n{common}"
            if lot_line:
                text += f"\n{lot_line}"
            if event.get("entry_average") is not None or order_count:
                text += f"\n{TelegramControlBot._format_entry_average(event.get('entry_average'))}"
            text += "\n\n" + "\n".join(TelegramControlBot._format_targets(
                event.get("targets"), event.get("target_profits"),
                event.get("currency") or "USD",
            ))
            stops = event.get("stops") or []
            stop = event.get("stop")
            if event.get("fallback_sl") and stops:
                stop_text = " / ".join(f"{float(value):g}" for value in stops)
            else:
                stop_text = "Pendiente" if stop is None else f"{float(stop):g}"
            sl_loss = event.get("sl_loss")
            if sl_loss is not None:
                sl_money = TelegramControlBot._format_money(
                    float(sl_loss), event.get("currency") or "USD", signed=True,
                )
                sl_money = sl_money.rsplit(" ", 1)[0] if " " in sl_money else sl_money
                stop_text += f" ({sl_money})"
            text += f"\n⛔ <b>SL</b>: {stop_text}"
            if event.get("partial"):
                text += f"\n\n⚠️ Se abrieron {order_count} de {total_order_count} órdenes. Revisa MT5."
            if event.get("fallback_sl"):
                distance = float(event.get("sl_distance") or 10)
                original_stop = event.get("original_stop")
                if original_stop is not None:
                    text += f"\n🛡️ SL de respaldo: {distance:g} desde cada entrada (SL de señal: {float(original_stop):g})."
            return text

        if event_type == "levels_updated":
            title = "Niveles aplicados parcialmente" if event.get("partial") else "Niveles de operación actualizados"
            text = f"🛠️ <b>{title}</b>\n\n{common}"
            if lot_line:
                text += f"\n{lot_line}"
            if event.get("entry_average") is not None or order_count:
                text += f"\n{TelegramControlBot._format_entry_average(event.get('entry_average'))}"
            text += "\n\n" + "\n".join(TelegramControlBot._format_targets(
                event.get("targets"), event.get("target_profits"),
                event.get("currency") or "USD",
            ))
            stops = event.get("stops") or []
            stop = event.get("stop")
            if stops and any(value is not None for value in stops):
                stop_text = " / ".join("—" if value is None else f"{float(value):g}" for value in stops)
            else:
                stop_text = "Pendiente" if stop is None else f"{float(stop):g}"
            sl_loss = event.get("sl_loss")
            if sl_loss is not None:
                sl_money = TelegramControlBot._format_money(
                    float(sl_loss), event.get("currency") or "USD", signed=True,
                )
                sl_money = sl_money.rsplit(" ", 1)[0] if " " in sl_money else sl_money
                stop_text += f" ({sl_money})"
            text += f"\n⛔ <b>SL</b>: {stop_text}"
            if event.get("partial"):
                text += f"\n\n⚠️ Niveles aplicados a {int(event.get('applied') or 0)}/{total_order_count} órdenes; revisa MT5."
            return text

        if event_type == "tp_hit":
            level = int(event.get("level", 0))
            if level not in (1, 2, 3):
                return None
            medal = {1: "🥉", 2: "🥈", 3: "🥇"}[level]
            title = f"TP{level} alcanzado" + (" · Operación finalizada" if level == 3 else "")
            source_value = str(event.get("source") or "").casefold()
            source = "Sticker" if source_value in {"sticker", "telegram"} else "MT5"
            text = f"{medal} <b>{title}</b>\n\n{common}"
            text += f"\n\n📲 <b>Detectado por</b>: {source}"
            if "protection_applied" in event:
                applied = int(event.get("protection_applied") or 0)
                expected = int(event.get("protection_expected") or 0)
                errors = event.get("protection_errors") or []
                floors = event.get("protection_floors") or []
                if errors:
                    text += (
                        f"\n🛡️ <b>Protección</b>: aplicada a {applied}/{expected}; "
                        f"revisa MT5: {escape(str(errors[0]))}"
                    )
                else:
                    floor_text = ""
                    if level == 1:
                        floor_text = "TP2 Y TP3 en BE"
                    elif level == 2:
                        floor_text = "SL de TP3 a TP1"
                    text += f"\n🛡️ <b>Protección</b>: {floor_text or 'confirmada'}"
            elif "breakeven_applied" in event:
                applied = int(event.get("breakeven_applied") or 0)
                expected = int(event.get("breakeven_expected") or 0)
                errors = event.get("breakeven_errors") or []
                if errors:
                    text += (
                        f"\n⚠️ <b>Breakeven</b>: aplicado a {applied}/{expected}; "
                        f"revisa MT5: {escape(str(errors[0]))}"
                    )
                else:
                    text += (
                        f"\n⚪ <b>Breakeven</b>: confirmado en {applied}/{expected} "
                        "órdenes restantes."
                    )
            closed_profit = event.get("closed_order_profit")
            if closed_profit is not None:
                text += (
                    "\n💵 <b>Dinero Ganado</b>: "
                    f"{TelegramControlBot._format_money(closed_profit, event.get('currency') or 'USD', signed=True)}"
                )
            elif event.get("pnl_error"):
                text += f"\n⚠️ Dinero Ganado no disponible: {escape(str(event['pnl_error']))}"
            text = TelegramControlBot._append_closing_details(
                text, event, include_balance=level != 3,
            )
            return text

        if event_type == "sl_hit":
            stop_kinds = set(event.get("stop_kinds") or ["SL"])
            close_summary = str(event.get("close_summary") or "")
            breakeven_tp_level = int(event.get("breakeven_tp_level") or 0)
            if breakeven_tp_level in (2, 3):
                text = (
                    f"⚪️ <b>TP{breakeven_tp_level} en BreakEven</b>\n\n{common}"
                    "\n\n📋 <b>Detalle</b>: Cierre por breakeven"
                )
                if event.get("closed_order_profit") is not None:
                    text += (
                        "\n💵 <b>Dinero Ganado</b>: "
                        f"{TelegramControlBot._format_money(event['closed_order_profit'], event.get('currency') or 'USD', signed=True)}"
                    )
                elif event.get("pnl_error"):
                    text += f"\n⚠️ Dinero Ganado no disponible: {escape(str(event['pnl_error']))}"
                return text
            protected_tp3 = "por piso tp1" in close_summary.casefold()
            if protected_tp3:
                icon, label = "🛡️", "TP3 Cierre Protegido"
            elif "por crucero" in close_summary.casefold() or any(
                str(kind).upper().startswith("CRUISE_") for kind in stop_kinds
            ):
                cruise_levels = sorted({
                    int(level) for level in re.findall(r"TP([23])\s+por crucero", close_summary, re.IGNORECASE)
                })
                if not cruise_levels:
                    cruise_levels = sorted({
                        int(level) for level in (event.get("closed_levels") or [])
                        if int(level) in (2, 3)
                    })
                level_label = "/".join(f"TP{level}" for level in cruise_levels)
                icon, label = "🛳️", f"{level_label} Crucero" if level_label else "Crucero"
            elif stop_kinds == {"BE"} or "por breakeven" in close_summary.casefold():
                icon, label = "⚪", "Cierre en breakeven"
            elif "BE" in stop_kinds:
                icon, label = "🛑", "Stop Loss / breakeven ejecutado"
            else:
                icon, label = "🛑", "Stop Loss ejecutado"
            is_cruise = "por crucero" in close_summary.casefold() or any(
                str(kind).upper().startswith("CRUISE_") for kind in stop_kinds
            )
            text = f"{icon} <b>{label}</b>\n\n{common}"
            if close_summary and not is_cruise:
                detail = close_summary
                if protected_tp3:
                    detail = detail.replace("TP1 y TP2 alcanzado", "TP1 y TP2 alcanzados")
                    detail = detail.replace("TP3 por piso TP1", "TP3 cerrado por piso TP1")
                    text = text.replace("📡 <b>Grupo</b>", "🛶 <b>Grupo</b>")
                text += f"\n📋 <b>Detalle</b>: {escape(detail)}"
            if not is_cruise and event.get("remaining"):
                text += (
                    f"\n⏳ <b>Órdenes aún abiertas</b>: {len(event['remaining'])}"
                )
            text = TelegramControlBot._append_closing_details(
                text, event,
                partial_amount_label="Dinero Ganado" if is_cruise else "Dinero de órdenes cerradas",
                include_balance=not protected_tp3 and not is_cruise,
            )
            return text

        if event_type == "trade_closed_unknown":
            label = str(event.get("close_summary") or "Cierre sin causa confirmada")
            text = f"📊 <b>Operación cerrada</b>\n\n{common}\n\n⚠️ <b>Causa</b>: {escape(label)}"
            text = TelegramControlBot._append_closing_details(text, event)
            return text

        if event_type == "signal_deleted":
            return (
                f"🗑️ <b>Señal cancelada</b>\n\n{common}\n\n"
                "⚠️ <b>Causa</b>: Señal Eliminada"
            )

        if event_type == "signal_delete_close_failed":
            text = (
                f"🚨 <b>Cierre incompleto</b>\n\n{common}\n\n"
                "⚠️ <b>Causa</b>: Señal Eliminada"
            )
            remaining = len(event.get("remaining") or [])
            if remaining:
                text += f"\n❗ <b>Órdenes que siguen abiertas</b>: {remaining}"
            pending_count = int(event.get("remaining_pending") or 0)
            if pending_count:
                text += f"\n⏳ <b>Órdenes pendientes sin cancelar</b>: {pending_count}"
            errors = event.get("close_errors") or []
            if errors:
                text += f"\n🛠️ <b>Detalle</b>: {escape(str(errors[0]))}"
            return text

        return None

    @staticmethod
    def _merge_sl_notifications(events: list[dict]) -> dict:
        merged = dict(events[-1])
        by_ticket: dict[int, tuple[int, str]] = {}
        profits_by_level: dict[str, float] = {}
        for event in events:
            tickets = [int(value) for value in event.get("tickets", [])]
            levels = [int(value) for value in event.get("closed_levels", [])]
            kinds = [str(value).upper() for value in event.get("stop_kinds", [])]
            for index, ticket in enumerate(tickets):
                level = levels[index] if index < len(levels) else 0
                kind = kinds[index] if index < len(kinds) else "SL"
                by_ticket[ticket] = (level, kind)
            for level, value in (event.get("closed_order_profits_by_level") or {}).items():
                key = str(int(level))
                profits_by_level[key] = float(value)

        ordered = sorted(by_ticket.items(), key=lambda item: (item[1][0], item[0]))
        merged["tickets"] = [ticket for ticket, _ in ordered]
        merged["closed_levels"] = [value[0] for _, value in ordered]
        merged["stop_kinds"] = [value[1] for _, value in ordered]
        merged["closed_order_profits_by_level"] = profits_by_level
        if profits_by_level:
            merged["closed_order_profit"] = round(sum(profits_by_level.values()), 2)

        # Keep the most recent MT5 snapshot, but preserve the final-sequence
        # result if any event in the two-second window confirmed all closures.
        final_event = next((item for item in reversed(events) if item.get("sequence_closed")), None)
        merged["sequence_closed"] = final_event is not None
        if final_event is not None:
            for field in ("gross_profit", "balance_update", "closed_at", "pnl_error"):
                if field in final_event:
                    merged[field] = final_event[field]

        reasons: dict[str, list[int]] = {}
        for level, kind in zip(merged["closed_levels"], merged["stop_kinds"]):
            if not level:
                continue
            upper_kind = kind.upper()
            reason = (
                "por breakeven" if upper_kind == "BE" else
                "por crucero" if upper_kind.startswith("CRUISE_") else
                "por piso TP1" if upper_kind == "TP1" else
                "por SL inicial"
            )
            reasons.setdefault(reason, []).append(level)

        def level_names(values: list[int]) -> str:
            names = [f"TP{level}" for level in sorted(set(values))]
            if len(names) < 2:
                return "".join(names)
            return ", ".join(names[:-1]) + " y " + names[-1]

        merged["close_summary"] = " · ".join(
            f"{level_names(levels)} {reason}" for reason, levels in reasons.items()
        ) or str(events[-1].get("close_summary") or "")
        return merged

    def _live_status_keyboard(self, tracker_id: str) -> dict:
        return self._keyboard([[
            ("🔄 Actualizar ahora", f"live:r:{tracker_id}"),
            (f"⏱ Auto: {self._live_update_interval}s", f"live:f:{tracker_id}"),
        ]])

    def _live_frequency_keyboard(self, tracker_id: str) -> dict:
        choices = (1, 2, 3, 5, 10, 30, 60)
        rows = [[(f"{'✓ ' if value == self._live_update_interval else ''}{value}s",
                 f"live:s:{value}:{tracker_id}") for value in choices[:4]]]
        rows.append([(f"{'✓ ' if value == self._live_update_interval else ''}{value}s",
                      f"live:s:{value}:{tracker_id}") for value in choices[4:]])
        rows.append([("Volver", f"live:b:{tracker_id}")])
        return self._keyboard(rows)

    async def _restore_live_keyboard(self, tracker_id: str) -> None:
        tracker = self._live_trackers.get(tracker_id)
        if not tracker or tracker.get("completed"):
            return
        try:
            await self._api("editMessageReplyMarkup", {
                "chat_id": tracker["chat_id"],
                "message_id": tracker["telegram_message_id"],
                "reply_markup": self._live_status_keyboard(tracker_id),
            })
        except RuntimeError as exc:
            self.on_status(f"No pude actualizar los controles de seguimiento: {exc}")

    @classmethod
    def _format_live_status(cls, snapshot: dict, title: str) -> str:
        side = str(snapshot.get("side") or "?").upper()
        direction = "🟢" if side == "BUY" else "🔴" if side == "SELL" else "⚪"
        digits = max(0, min(8, int(snapshot.get("digits", 2))))
        currency = str(snapshot.get("currency") or "USD")
        status_names = {
            "initial_open": "Entrada inicial activa",
            "initial_pending": "Entrada inicial pendiente",
            "race_pending": "Entrada y reentrada compitiendo",
            "reentry_wait": "Esperando reentrada",
            "reentry_pending": "Reentrada pendiente",
            "reentry_open": "Reentrada activa",
            "closing": "Cierre en proceso",
        }
        lines = [
            title,
            "",
            f"📡 <b>Grupo</b>: {escape(str(snapshot.get('group_name') or '—'))}",
            f"{direction} <b>Operación</b>: {escape(side)} · {escape(str(snapshot.get('symbol') or '—'))}",
            f"📌 <b>Estado</b>: {escape(status_names.get(str(snapshot.get('status')), str(snapshot.get('status') or 'Activa')))}",
            f"💹 <b>Precio del mercado</b>: {float(snapshot.get('market_price') or 0):.{digits}f}",
        ]
        legs = snapshot.get("legs") or []
        multi = int(snapshot.get("target_count") or len(legs)) > 1
        for index, leg in enumerate(legs, 1):
            stage = "Reentrada" if leg.get("stage") == "reentry" else "Entrada"
            level = f" · TP{int(leg.get('tp_index') or index)}" if multi else ""
            state_label = {"pending": "Pendiente", "waiting": "Esperando", "open": "Abierta"}.get(
                str(leg.get("state")), "Activa",
            )
            entry = float(leg.get("entry") or 0)
            lines.append(f"\n<b>{escape(stage + level)} · {state_label}</b>")
            lines.append(f"📍 <b>Entrada</b>: {entry:.{digits}f}")
            target = leg.get("tp")
            if target is None:
                lines.append("├ 🎯 <b>TP</b>: Pendiente")
            else:
                target = float(target)
                target_pips = ((target-entry) if side == "BUY" else (entry-target)) * 10
                suffix = cls._visionarios_result_suffix(leg.get("tp_profit"), target_pips, currency)
                label = "TP" if not multi else f"TP{int(leg.get('tp_index') or index)}"
                if not leg.get("tp_active", True):
                    label += " señal"
                lines.append(f"├ 🎯 <b>{label}</b>: {target:.{digits}f}{suffix}")
                if not leg.get("tp_active", True):
                    lines[-1] += " <i>(retirado de MT5)</i>"
            stop = leg.get("sl")
            if stop is None:
                lines.append("├ ❌ <b>SL</b>: Pendiente")
            else:
                stop = float(stop)
                stop_pips = ((stop-entry) if side == "BUY" else (entry-stop)) * 10
                suffix = cls._visionarios_result_suffix(leg.get("sl_profit"), stop_pips, currency)
                lines.append(f"├ ❌ <b>SL</b>: {stop:.{digits}f}{suffix}")
            be = leg.get("be")
            if be is not None:
                be = float(be)
                be_pips = ((be-entry) if side == "BUY" else (entry-be)) * 10
                suffix = cls._visionarios_result_suffix(leg.get("be_profit"), be_pips, currency)
                label = "BE" if leg.get("be_published") else "BE gestión"
                lines.append(f"└ 🔒 <b>{label}</b>: {be:.{digits}f}{suffix}")
            if leg.get("state") == "open":
                pips = float(leg.get("pips") or 0)
                money = cls._format_money(float(leg.get("profit") or 0), currency, signed=True)
                lines.append(f"📈 <b>En vivo</b>: {money} ({pips:+.0f} pips)")
            elif leg.get("state") == "pending":
                lines.append(f"⌛ <b>Distancia a entrada</b>: {float(leg.get('distance_pips') or 0):+.0f} pips")
        return "\n".join(lines)[:4000]

    async def _live_snapshot_map(self) -> dict[tuple[int, int], dict] | None:
        result = await self._dispatch("live_trade_status")
        if not result.get("ok"):
            return None
        return {
            (int(item.get("chat_id", 0)), int(item.get("message_id", 0))): item
            for item in result.get("signals", [])
        }

    async def _refresh_live_tracker(self, tracker_id: str, *, force: bool = False,
                                    snapshots: dict | None = None) -> None:
        tracker = self._live_trackers.get(tracker_id)
        if not tracker or tracker.get("completed"):
            return
        if snapshots is None:
            snapshots = await self._live_snapshot_map()
        if snapshots is None:
            return
        snapshot = snapshots.get(tracker["signal_key"])
        payload = {
            "chat_id": tracker["chat_id"],
            "message_id": tracker["telegram_message_id"],
        }
        if snapshot is None:
            await self._freeze_live_tracker(tracker_id)
            return
        text = self._format_live_status(snapshot, tracker["title"])
        if text == tracker.get("last_text"):
            return
        payload.update({
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": self._live_status_keyboard(tracker_id),
        })
        try:
            await self._api("editMessageText", payload)
            tracker["last_text"] = text
        except RuntimeError as exc:
            self.on_status(f"No pude refrescar una tarjeta de seguimiento: {exc}")

    async def _live_update_loop(self) -> None:
        while self.running:
            await asyncio.sleep(self._live_update_interval)
            if not self._live_trackers:
                continue
            snapshots = await self._live_snapshot_map()
            if snapshots is None:
                continue
            for tracker_id in list(self._live_trackers):
                await self._refresh_live_tracker(tracker_id, snapshots=snapshots)
                await asyncio.sleep(0.12)

    def _find_signal_tracker(self, signal_key: tuple[int, int]):
        for tracker_id, tracker in reversed(list(self._live_trackers.items())):
            if tracker.get("signal_key") == signal_key:
                return tracker_id, tracker
        return None, None

    async def _freeze_live_tracker(self, tracker_id: str) -> None:
        tracker = self._live_trackers.get(tracker_id)
        if not tracker or tracker.get("completed"):
            return
        try:
            await self._api("editMessageReplyMarkup", {
                "chat_id": tracker["chat_id"],
                "message_id": tracker["telegram_message_id"],
                "reply_markup": {"inline_keyboard": []},
            })
        except RuntimeError as exc:
            self.on_status(f"No pude retirar los controles de la tarjeta finalizada: {exc}")
        tracker["completed"] = True
        tracker["completed_at"] = time.time()
        try:
            self._save_live_trackers()
        except OSError as exc:
            self.on_status(f"No pude guardar el seguimiento finalizado: {exc}")

    async def _freeze_signal_live_trackers(self, signal_key: tuple[int, int]) -> None:
        for tracker_id, tracker in list(self._live_trackers.items()):
            if tracker.get("signal_key") == signal_key:
                await self._freeze_live_tracker(tracker_id)

    async def _send_live_status_event(self, event: dict, fallback_text: str) -> None:
        signal_key = (int(event.get("chat_id", 0)), int(event.get("message_id", 0)))
        snapshots = await self._live_snapshot_map()
        if snapshots is None:
            _, anchor = self._find_signal_tracker(signal_key)
            await self._send_message(
                self.authorized_user_id, fallback_text, parse_mode="HTML",
                reply_to_message_id=(anchor or {}).get("telegram_message_id"),
            )
            return
        snapshot = snapshots.get(signal_key)
        if snapshot is None:
            await self._refresh_signal_live_trackers(signal_key, snapshots=snapshots)
            _, anchor = self._find_signal_tracker(signal_key)
            await self._send_message(
                self.authorized_user_id, fallback_text, parse_mode="HTML",
                reply_to_message_id=(anchor or {}).get("telegram_message_id"),
            )
            return

        event_type = str(event.get("type"))
        leg = event.get("leg") or {}
        is_reentry = (
            event_type == "visionarios_reentry_opened"
            or event.get("activation_role") == "reentry"
            or leg.get("stage") == "reentry"
        )
        title = ("🔄 Reentrada iniciada · Seguimiento en vivo" if is_reentry
                 else "🚀 Operación iniciada · Seguimiento en vivo")

        existing_id, existing = self._find_signal_tracker(signal_key)
        if existing:
            if not existing.get("completed"):
                await self._refresh_live_tracker(existing_id, snapshots=snapshots)
            await self._send_message(
                self.authorized_user_id, fallback_text, parse_mode="HTML",
                reply_to_message_id=existing.get("telegram_message_id"),
            )
            return

        tracker_id = uuid.uuid4().hex[:10]
        text = self._format_live_status(snapshot, title)
        message = await self._send_message(
            self.authorized_user_id, text, self._live_status_keyboard(tracker_id),
            parse_mode="HTML",
        )
        if message and message.get("message_id"):
            self._live_trackers[tracker_id] = {
                "chat_id": self.authorized_user_id,
                "telegram_message_id": int(message["message_id"]),
                "signal_key": signal_key,
                "title": title,
                "last_text": text,
            }
            try:
                self._save_live_trackers()
            except OSError as exc:
                self.on_status(f"No pude guardar la tarjeta de seguimiento: {exc}")

    async def _delete_live_tracker(self, tracker_id: str) -> None:
        tracker = self._live_trackers.pop(tracker_id, None)
        if not tracker:
            return
        try:
            await self._api("deleteMessage", {
                "chat_id": tracker["chat_id"],
                "message_id": tracker["telegram_message_id"],
            })
        except RuntimeError as exc:
            self.on_status(f"No pude borrar una tarjeta de seguimiento anterior: {exc}")
        try:
            self._save_live_trackers()
        except OSError as exc:
            self.on_status(f"No pude guardar la eliminación de la tarjeta de seguimiento: {exc}")

    async def _refresh_signal_live_trackers(self, signal_key: tuple[int, int],
                                            *, snapshots: dict | None = None) -> None:
        if not any(item.get("signal_key") == signal_key and not item.get("completed")
                   for item in self._live_trackers.values()):
            return
        if snapshots is None:
            snapshots = await self._live_snapshot_map()
        if snapshots is None:
            return
        for tracker_id, tracker in list(self._live_trackers.items()):
            if tracker.get("signal_key") == signal_key and not tracker.get("completed"):
                await self._refresh_live_tracker(tracker_id, snapshots=snapshots)

    @staticmethod
    def _starts_live_tracker(event: dict) -> bool:
        if event.get("strategy") != "visionarios":
            return False
        event_type = str(event.get("type") or "")
        if event_type == "visionarios_opened":
            # An out-of-range signal is only scheduled here; start its live
            # card when MT5 actually opens the position.
            return any(not leg.get("pending") for leg in event.get("legs") or [])
        if event_type == "visionarios_reentry_opened":
            return True
        if event_type == "visionarios_pending_filled":
            return True
        return False

    async def _send_trade_event(self, event: dict) -> None:
        events = [event]
        stop_kinds = [str(kind).upper() for kind in event.get("stop_kinds", [])]
        if (event.get("type") == "sl_hit" and stop_kinds
                and all(kind == "BE" for kind in stop_kinds)):
            profits = event.get("closed_order_profits_by_level") or {}
            levels = sorted({
                int(level) for level in event.get("closed_levels", [])
                if int(level) in (2, 3)
            })
            if levels:
                events = []
                for level in levels:
                    level_event = dict(event)
                    level_event["breakeven_tp_level"] = level
                    level_event["closed_order_profit"] = profits.get(str(level))
                    level_event["close_summary"] = f"TP{level} por breakeven"
                    events.append(level_event)
        try:
            async with self._notification_lock:
                for item in events:
                    text = self.format_trade_notification(item)
                    if text:
                        if self._starts_live_tracker(item):
                            await self._send_live_status_event(item, text)
                        else:
                            reply_to_message_id = None
                            if item.get("strategy") == "visionarios":
                                signal_key = (int(item.get("chat_id", 0)),
                                              int(item.get("message_id", 0)))
                                if item.get("type") in {
                                    "visionarios_closed", "visionarios_cancelled",
                                    "visionarios_expert_cancelled",
                                    "visionarios_invalidated", "visionarios_deleted",
                                }:
                                    await self._freeze_signal_live_trackers(signal_key)
                                else:
                                    await self._refresh_signal_live_trackers(signal_key)
                                _, anchor = self._find_signal_tracker(signal_key)
                                if anchor:
                                    reply_to_message_id = anchor.get("telegram_message_id")
                            await self._send_message(
                                self.authorized_user_id, text, parse_mode="HTML",
                                reply_to_message_id=reply_to_message_id,
                            )
        except RuntimeError as exc:
            self.on_status(f"No se pudo enviar una notificación de trading: {exc}")

    async def _flush_sl_notifications(self, key: tuple[str, str], batch: dict) -> None:
        try:
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            return
        if self._pending_sl_notifications.get(key) is not batch:
            return
        self._pending_sl_notifications.pop(key, None)
        merged = self._merge_sl_notifications(batch["events"])
        await self._send_trade_event(merged)

    async def notify_trade_event(self, event: dict) -> None:
        if not self.running or self.authorized_user_id is None:
            return
        if event.get("type") == "sl_hit":
            key = (
                str(event.get("chat_id") or ""),
                str(event.get("message_id") or "active"),
            )
            batch = self._pending_sl_notifications.get(key)
            if batch is None:
                batch = {"events": [], "task": None}
                self._pending_sl_notifications[key] = batch
            batch["events"].append(dict(event))
            previous_task = batch.get("task")
            if previous_task is not None:
                previous_task.cancel()
            batch["task"] = asyncio.create_task(self._flush_sl_notifications(key, batch))
            return
        await asyncio.sleep(2)
        await self._send_trade_event(event)

    async def _answer_callback(self, query_id: str, text: str | None = None) -> None:
        payload = {"callback_query_id": query_id}
        if text:
            payload["text"] = text
        await self._api("answerCallbackQuery", payload)
