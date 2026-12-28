"""Demo-only MT5 execution and staged management for OroTelegram signals."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time

from visionarios import PIPS_PER_PRICE_UNIT

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None


TELEGRAM_MAGIC = 71212417
FALLBACK_SL_DISTANCE = 10.0
CRUISE_ATR_PERIOD = 14
CRUISE_SL_ATR_MULTIPLIER = 1.5
CRUISE_TP_ATR_MULTIPLIER = 2.0
APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
STATE_FILE = APP_DIR / "trade_state.json"
MODE_FILE = APP_DIR / "trade_modes.json"


class TelegramTradeExecutor:
    def __init__(self):
        self.lock = threading.RLock()
        self._states = self._load_state()
        modes = self._load_modes()
        self.cruise_mode_enabled = bool(modes.get("cruise", True))
        self.sticker_mode_enabled = bool(modes.get("stickers", True))
        self._current_group_id = None
        self.notification_callback = None
        self.balance_callback = None

    @staticmethod
    def _load_modes() -> dict:
        try:
            saved = json.loads(MODE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                return {
                    "cruise": bool(saved.get("cruise", True)),
                    "stickers": bool(saved.get("stickers", True)),
                }
        except (OSError, ValueError, TypeError):
            pass
        return {"cruise": True, "stickers": True}

    def set_modes(
        self, *, cruise: bool | None = None, stickers: bool | None = None,
    ) -> dict[str, bool]:
        """Persist the independent cruise-trailing and TP-sticker switches."""
        with self.lock:
            previous = (self.cruise_mode_enabled, self.sticker_mode_enabled)
            if cruise is not None:
                self.cruise_mode_enabled = bool(cruise)
            if stickers is not None:
                self.sticker_mode_enabled = bool(stickers)
            modes = {
                "cruise": self.cruise_mode_enabled,
                "stickers": self.sticker_mode_enabled,
            }
            try:
                APP_DIR.mkdir(parents=True, exist_ok=True)
                temporary = MODE_FILE.with_suffix(".tmp")
                temporary.write_text(
                    json.dumps(modes, ensure_ascii=False), encoding="utf-8",
                )
                temporary.replace(MODE_FILE)
            except OSError:
                self.cruise_mode_enabled, self.sticker_mode_enabled = previous
                raise
            return modes

    def _notify(self, event: dict) -> None:
        if self.notification_callback:
            payload = dict(event)
            group_id = payload.get("chat_id")
            state = self._states.get(str(group_id), {}) if group_id is not None else {}
            symbol = payload.get("symbol") or state.get("symbol")
            side = str(payload.get("side") or state.get("side") or "").upper()
            if mt5 is not None and symbol:
                try:
                    tick = mt5.symbol_info_tick(str(symbol))
                    if tick is not None:
                        is_buy = side == "BUY"
                        price = float(tick.bid if is_buy or side not in {"BUY", "SELL"} else tick.ask)
                        info = mt5.symbol_info(str(symbol))
                        payload["market_price"] = price
                        payload["market_price_basis"] = "Bid" if is_buy or side not in {"BUY", "SELL"} else "Ask"
                        if info is not None:
                            payload["market_price_digits"] = int(info.digits)
                except Exception:
                    pass
            self.notification_callback(payload)

    def _load_state(self) -> dict:
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and isinstance(saved.get("states"), dict):
                return {
                    str(group_id): self._migrate_group_state(state)
                    for group_id, state in saved["states"].items()
                    if isinstance(state, dict)
                }
            if isinstance(saved, dict) and (saved.get("active") or saved.get("pending")):
                state = self._migrate_group_state(saved)
                key = str(state.get("chat_id") or "__default__")
                return {key: state}
        except (OSError, ValueError, TypeError):
            pass
        return {}

    @staticmethod
    def _migrate_group_state(state: dict) -> dict:
        migrated = dict(state)
        if (migrated.get("active") or migrated.get("pending")) and "orders" not in migrated:
            stage = int(migrated.get("stage", 0))
            remaining = list(migrated.get("tickets", []))
            migrated["orders"] = [
                {"ticket": int(ticket), "tp_level": stage + index + 1,
                 "tp": (migrated.get("tp") or [None, None, None])[min(stage + index, 2)]}
                for index, ticket in enumerate(remaining)
            ]
        if migrated.get("sl_seen") and "notified_sl_tickets" not in migrated:
            migrated["notified_sl_tickets"] = [
                int(order["ticket"])
                for order in migrated.get("orders", [])
                if order.get("exit_kind")
                and str(order.get("exit_kind")).upper() != "TP"
            ]
        return migrated

    def _save(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        temp = STATE_FILE.with_suffix(".tmp")
        temp.write_text(
            json.dumps({"version": 2, "states": self._states}, ensure_ascii=False),
            encoding="utf-8",
        )
        temp.replace(STATE_FILE)

    @property
    def state(self) -> dict:
        states = self.__dict__.setdefault("_states", {})
        group_id = self.__dict__.get("_current_group_id")
        key = str(group_id) if group_id is not None else "__default__"
        return states.setdefault(key, {"active": False})

    @state.setter
    def state(self, value: dict) -> None:
        states = self.__dict__.setdefault("_states", {})
        group_id = self.__dict__.get("_current_group_id")
        key = str(group_id) if group_id is not None else "__default__"
        states[key] = value

    @contextmanager
    def _using_group(self, chat_id: int | None):
        previous = self.__dict__.get("_current_group_id")
        self._current_group_id = chat_id
        try:
            yield
        finally:
            self._current_group_id = previous

    def state_for_group(self, chat_id: int) -> dict:
        with self.lock:
            return self._states.get(str(int(chat_id)), {"active": False})

    def busy_states(self) -> list[tuple[str, dict]]:
        with self.lock:
            return [
                (group_id, state)
                for group_id, state in self._states.items()
                if state.get("active") or state.get("pending")
            ]

    def _demo(self, symbol: str):
        if mt5 is None:
            raise RuntimeError("Falta MetaTrader5. Ejecuta setup.ps1.")
        terminal = mt5.terminal_info()
        account = mt5.account_info()
        if terminal is None or account is None:
            if not mt5.initialize():
                raise RuntimeError(f"MT5 no responde: {mt5.last_error()}")
            terminal = mt5.terminal_info()
            account = mt5.account_info()
        if terminal is None or not terminal.connected or account is None:
            raise RuntimeError("Abre MetaTrader 5 e inicia sesión en la cuenta DEMO.")
        if account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise RuntimeError("BLOQUEADO: OroTelegram solo opera en una cuenta DEMO.")
        if not account.trade_allowed or not terminal.trade_allowed:
            raise RuntimeError("Trading deshabilitado en MT5 o en el terminal.")
        hedge_mode = getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", None)
        if hedge_mode is not None and account.margin_mode != hedge_mode:
            raise RuntimeError("La cuenta debe ser Hedge para mantener las tres órdenes separadas.")
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"No existe el símbolo {symbol} en MT5.")
        if not info.visible and not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"No se pudo activar {symbol} en MT5.")
        return account, info

    def inspect_demo(self, symbol: str, volume: float | None = None) -> str:
        with self.lock:
            account, info = self._demo(symbol)
            if volume is not None:
                self._volume_check(volume, info)
            balance_callback = getattr(self, "balance_callback", None)
            if balance_callback is not None:
                balance_callback(float(account.balance), str(account.currency))
            return f"DEMO CONECTADO · {account.server} · {account.login} · {account.currency}"

    def active_summary(self) -> str:
        states = self.busy_states()
        if not states:
            return "SIN SEÑAL ABIERTA"
        summaries = []
        for group_id, state in states:
            if state.get("pending"):
                if state.get("pending_native"):
                    detail = (
                        f"ENTRADA MT5 PENDIENTE · {state.get('pending_type', state.get('pending_side', '?'))} "
                        f"{state.get('pending_price', '')} · {len(state.get('pending_orders', []))} órdenes"
                    )
                else:
                    detail = f"ENTRADA PENDIENTE · {state.get('pending_side', '?')} · esperando rango"
            else:
                detail = (
                    f"{state.get('side', '?')} · {len(state.get('tickets', []))}/{int(state.get('order_count', 3))} órdenes · "
                    f"TP{int(state.get('stage', 0))} procesado"
                )
            summaries.append(f"Grupo {group_id}: {detail}")
        return " | ".join(summaries)

    @property
    def has_active_sequence(self) -> bool:
        with self.lock:
            return any(state.get("active") for state in self._states.values())

    @property
    def has_pending_entry(self) -> bool:
        with self.lock:
            return any(state.get("pending") for state in self._states.values())

    @property
    def is_busy(self) -> bool:
        return self.has_active_sequence or self.has_pending_entry

    def _positions(self, symbol: str):
        tickets = {int(ticket) for ticket in self.state.get("tickets", [])}
        if not tickets:
            return ()
        return tuple(p for p in (mt5.positions_get(symbol=symbol) or ())
                     if int(getattr(p, "magic", 0)) == TELEGRAM_MAGIC
                     and int(p.ticket) in tickets)

    def _volume_check(self, volume: float, info) -> None:
        if not (float(info.volume_min) <= volume <= float(info.volume_max)):
            raise RuntimeError(f"Lote permitido para el símbolo: {info.volume_min:g}–{info.volume_max:g}.")
        step = float(info.volume_step or 0)
        if step <= 0 or abs(volume / step - round(volume / step)) > 1e-7:
            raise RuntimeError(f"El paso de lote para {info.name} es {step:g}.")

    @staticmethod
    def expected_outcomes(state: dict, *, open_sl_only: bool = False) -> dict:
        """Estimate per-target profit and current-stop P/L using MT5 contract rules."""
        side = str(state.get("side") or "").upper()
        symbol = str(state.get("symbol") or "")
        if mt5 is None or side not in {"BUY", "SELL"} or not symbol:
            return {}
        action = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        orders = sorted(state.get("orders") or [], key=lambda item: int(item.get("tp_level", 0)))
        positions = {}
        if open_sl_only:
            positions = {
                int(position.ticket): position
                for position in (mt5.positions_get(symbol=symbol) or ())
                if int(position.ticket) in {int(item.get("ticket", 0)) for item in orders}
            }

        weighted_entry = 0.0
        total_volume = 0.0
        target_profits: list[float | None] = [None, None, None]
        stop_results = []
        for order in orders:
            level = int(order.get("tp_level", 0))
            if level not in (1, 2, 3):
                continue
            ticket = int(order.get("ticket", 0))
            position = positions.get(ticket)
            entry = order.get("entry_price")
            if entry is None and position is not None:
                entry = position.price_open
            volume = order.get("volume")
            if volume is None and position is not None:
                volume = position.volume
            if volume is None:
                volume = state.get("volume")
            try:
                entry = float(entry)
                volume = float(volume)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(entry) or not math.isfinite(volume) or volume <= 0:
                continue

            weighted_entry += entry * volume
            total_volume += volume
            targets = state.get("tp") or []
            target = order.get("tp")
            if target is None and len(targets) >= level:
                target = targets[level - 1]
            try:
                target = float(target) if target is not None else None
            except (TypeError, ValueError):
                target = None
            if target is not None:
                try:
                    result = mt5.order_calc_profit(action, symbol, volume, entry, target)
                    if result is not None and math.isfinite(float(result)):
                        target_profits[level - 1] = float(result)
                except Exception:
                    pass

            if open_sl_only and position is None:
                continue
            stop = order.get("sl")
            try:
                stop = float(stop) if stop is not None else None
            except (TypeError, ValueError):
                stop = None
            if stop is not None:
                try:
                    result = mt5.order_calc_profit(action, symbol, volume, entry, stop)
                    if result is not None and math.isfinite(float(result)):
                        stop_results.append(float(result))
                except Exception:
                    pass

        return {
            "entry_average": weighted_entry / total_volume if total_volume else None,
            "target_profits": target_profits,
            "sl_loss": math.fsum(stop_results) if stop_results else None,
        }

    def _validate_signal(
        self, signal: dict, volume: float, info,
    ) -> tuple[str, float, list[float | None], bool]:
        side = str(signal.get("direction", "")).upper()
        if side not in ("BUY", "SELL"):
            raise RuntimeError("No se reconoció BUY o SELL en la señal.")
        try:
            stop = float(signal["sl"])
            raw_targets = list(signal["tp"])
            targets = [float(value) if value is not None else None
                       for value in raw_targets]
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("La señal debe incluir SL y TP1, TP2 y TP3 (o TP3 Open).")
        order_count = int(signal.get("order_count", 3))
        tp3_open = bool(signal.get("tp3_open"))
        valid_two_target_signal = order_count == 2 and len(targets) == 2
        valid_three_target_signal = order_count == 3 and len(targets) == 3
        if (not (valid_two_target_signal or valid_three_target_signal)
                or targets[0] is None or targets[1] is None
                or (valid_three_target_signal and targets[2] is None and not tp3_open)
                or (valid_three_target_signal and targets[2] is not None and tp3_open)
                or any(value is not None and
                       (not math.isfinite(value) or value <= 0) for value in targets)):
            raise RuntimeError("La señal tiene niveles SL/TP incompletos o inválidos.")
        if not math.isfinite(stop):
            raise RuntimeError("El SL de la señal no es un número válido.")
        self._volume_check(volume, info)
        if side == "BUY":
            if targets[0] >= targets[1] or (
                    len(targets) > 2 and targets[2] is not None and targets[1] >= targets[2]):
                raise RuntimeError("BUY omitida: los objetivos deben cumplir TP1<TP2<TP3.")
            fallback_sl = stop <= 0 or stop >= targets[0]
        else:
            if targets[0] <= targets[1] or (
                    len(targets) > 2 and targets[2] is not None and targets[1] <= targets[2]):
                raise RuntimeError("SELL omitida: los objetivos deben cumplir TP1>TP2>TP3.")
            fallback_sl = stop <= 0 or stop <= targets[0]
        return side, stop, targets, fallback_sl

    @staticmethod
    def _protection_floor(
        level: int, entry: float, tp1: float | None, stage: int = 0,
    ) -> float:
        if level == 3 and stage >= 2 and tp1 is not None:
            return float(tp1)
        return float(entry)

    @staticmethod
    def _fallback_stop(side: str, entry_price: float, info) -> float:
        distance = -FALLBACK_SL_DISTANCE if side == "BUY" else FALLBACK_SL_DISTANCE
        return round(float(entry_price) + distance, int(info.digits))

    def _set_position_stop(self, position, stop: float, info) -> None:
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": str(position.symbol),
            "position": int(position.ticket),
            "sl": round(float(stop), int(info.digits)),
            "tp": float(position.tp or 0),
            "magic": TELEGRAM_MAGIC,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
            raise RuntimeError(f"No se pudo ajustar el SL de {position.ticket}: {detail}")

    def _fill_mode(self, info) -> int:
        if getattr(info, "filling_mode", 0) & getattr(mt5, "SYMBOL_FILLING_IOC", 2):
            return mt5.ORDER_FILLING_IOC
        if getattr(info, "filling_mode", 0) & getattr(mt5, "SYMBOL_FILLING_FOK", 1):
            return mt5.ORDER_FILLING_FOK
        return mt5.ORDER_FILLING_IOC

    def _find_new_position(self, symbol: str, side: str, known: set[int], result, comment: str):
        expected_type = mt5.POSITION_TYPE_BUY if side == "BUY" else mt5.POSITION_TYPE_SELL
        order_ticket = int(getattr(result, "order", 0) or 0)
        for _ in range(12):
            positions = tuple(
                position for position in (mt5.positions_get(symbol=symbol) or ())
                if int(getattr(position, "magic", 0)) == TELEGRAM_MAGIC
            )
            exact = next((p for p in positions if int(p.ticket) == order_ticket), None)
            if exact is not None:
                return exact
            candidates = [p for p in positions if int(p.ticket) not in known
                          and p.type == expected_type
                          and str(getattr(p, "comment", "")).startswith(comment)]
            if candidates:
                return sorted(candidates, key=lambda p: (getattr(p, "time", 0), p.ticket))[-1]
            time.sleep(0.1)
        return None

    def _open_one(self, symbol: str, side: str, volume: float, stop: float | None,
                  target: float | None, index: int, info, known: set[int],
                  fallback_sl: bool = False, order_tag: str = ""):
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError("MT5 no entregó una cotización actual.")
        is_buy = side == "BUY"
        price = float(tick.ask if is_buy else tick.bid)
        initial_stop = self._fallback_stop(side, price, info) if fallback_sl else stop
        comment = f"OTG{order_tag}{index}"
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
            "price": price,
            "deviation": 30,
            "magic": TELEGRAM_MAGIC,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._fill_mode(info),
        }
        if initial_stop is not None:
            request["sl"] = round(initial_stop, int(info.digits))
        if target is not None:
            request["tp"] = round(target, int(info.digits))
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
            raise RuntimeError(f"Orden {index} rechazada por MT5: {detail}")
        executed = float(getattr(result, "volume", 0) or volume)
        if abs(executed - volume) > max(float(info.volume_step) * 1e-7, 1e-8):
            raise RuntimeError(f"Orden {index} tuvo ejecución parcial ({executed:g} de {volume:g}).")
        position = self._find_new_position(symbol, side, known, result, comment)
        if position is None:
            raise RuntimeError(f"MT5 aceptó la orden {index}, pero no pude verificar su ticket; revisa MT5.")
        return position, initial_stop

    def _open_sequence(self, side: str, volume: float, symbol: str,
                       message_id: int, chat_id: int,
                       stop: float | None = None,
                       targets: list[float] | None = None,
                       fallback_sl: bool = False,
                       order_count: int = 3) -> str:
        """Open the configured hedged orders, optionally without initial SL/TP."""
        account, info = self._demo(symbol)
        if mt5.symbol_info_tick(symbol) is None:
            raise RuntimeError(f"No hay cotización actual de {symbol}.")
        self._volume_check(volume, info)
        tracked_tickets = {
            int(ticket)
            for state in self._states.values()
            for ticket in state.get("tickets", [])
        }
        untracked = [
            position for position in (mt5.positions_get(symbol=symbol) or ())
            if (int(getattr(position, "magic", 0)) != TELEGRAM_MAGIC
                or int(position.ticket) not in tracked_tickets)
        ]
        if untracked:
            raise RuntimeError(
                "Hay operaciones de ese símbolo que no pertenecen a una secuencia "
                "registrada; no abriré para evitar mezclarlas."
            )

        order_count = 2 if int(order_count) == 2 else 3
        levels = list(targets) if targets is not None else [None] * order_count
        order_count = len(levels) if targets is not None else order_count
        original_stop = stop if fallback_sl else None
        self.state = {
            "active": True, "pending": False, "side": side, "symbol": symbol,
            "volume": float(volume), "sl": None if fallback_sl else stop,
            "original_sl": original_stop, "sl_fallback": fallback_sl,
            "tp": levels, "stage": 0, "currency": str(account.currency),
            "order_count": order_count,
            "tp3_open": bool(targets is not None and len(levels) > 2 and levels[2] is None),
            "cruise_extreme": None,
            "tickets": [], "orders": [], "awaiting_details": stop is None or targets is None,
            "chat_id": int(chat_id), "message_id": int(message_id),
            "created_at": time.time(),
        }
        self._save()
        known: set[int] = set()
        opened = []
        order_tag = hashlib.blake2s(
            f"{chat_id}:{message_id}".encode("utf-8"), digest_size=4,
        ).hexdigest().upper()
        try:
            for index in range(1, order_count + 1):
                target = levels[index - 1]
                position, initial_stop = self._open_one(
                    symbol, side, volume, None if fallback_sl else stop, target,
                    index, info, known, fallback_sl=fallback_sl,
                    order_tag=order_tag,
                )
                ticket = int(position.ticket)
                known.add(ticket)
                opened.append(ticket)
                self.state["tickets"] = list(opened)
                position_stop = (
                    self._fallback_stop(side, float(position.price_open), info)
                    if fallback_sl else stop
                )
                order_state = {
                    "ticket": ticket,
                    "position_id": int(getattr(position, "identifier", ticket)),
                    "tp_level": index, "tp": target,
                    "sl": initial_stop if fallback_sl else position_stop,
                    "stop_kind": "SL" if position_stop is not None else None,
                    "entry_price": float(position.price_open),
                    "volume": float(position.volume),
                }
                self.state["orders"].append(order_state)
                self._save()
                if fallback_sl and position_stop != initial_stop:
                    self._set_position_stop(position, position_stop, info)
                    order_state["sl"] = position_stop
                    self._save()
        except Exception as exc:
            rollback_errors = []
            for position in self._positions(symbol):
                try:
                    self._close_position(position, "OTG ROLLBACK")
                except Exception as rollback_exc:
                    rollback_errors.append(f"{position.ticket}: {rollback_exc}")
            leftovers = [int(p.ticket) for p in self._positions(symbol)]
            self.state["tickets"] = leftovers
            self.state["active"] = bool(leftovers)
            self.state["awaiting_details"] = bool(leftovers)
            self._save()
            if leftovers:
                expected = self.expected_outcomes(self.state)
                self._notify({
                    "type": "opened",
                    "side": side,
                    "symbol": symbol,
                    "volume": float(volume),
                    "stop": None if fallback_sl else stop,
                    "stops": [order["sl"] for order in self.state["orders"]],
                    "fallback_sl": fallback_sl,
                    "original_stop": original_stop,
                    "sl_distance": FALLBACK_SL_DISTANCE if fallback_sl else None,
                    "targets": levels,
                    "tickets": list(leftovers),
                    "total_orders": len(self.state.get("orders") or []),
                    **expected,
                    "currency": str(account.currency),
                    "chat_id": int(chat_id),
                    "message_id": int(message_id),
                    "partial": True,
                })
            suffix = (" · RESTANTES: " + "; ".join(rollback_errors)) if rollback_errors else ""
            return f"APERTURA INCOMPLETA · {len(opened)}/{order_count} · {exc}{suffix}"

        if stop is None or targets is None:
            result = (f"DEMO · {side} {order_count}/{order_count} a mercado · {volume:g} lote cada una · "
                      f"sin SL/TP hasta recibir la señal completa · tickets {', '.join(map(str, opened))}")
        elif fallback_sl:
            actual_stops = [order["sl"] for order in self.state["orders"]]
            stop_summary = "/".join(f"{value:g}" for value in actual_stops)
            result = (
                f"DEMO · {side} {order_count}/{order_count} · {volume:g} lote cada una · "
                f"SL RESPALDO {FALLBACK_SL_DISTANCE:g} desde cada entrada ({stop_summary}) "
                f"en lugar de {original_stop:g} · "
                f"TP {'/'.join(f'{value:g}' for value in levels if value is not None)} · "
                f"tickets {', '.join(map(str, opened))}"
            )
        else:
            result = (f"DEMO · {side} {order_count}/{order_count} · {volume:g} lote cada una · SL {stop:g} · "
                      f"TP {'/'.join(f'{value:g}' for value in levels if value is not None)} · tickets {', '.join(map(str, opened))}")
        expected = self.expected_outcomes(self.state)
        self._notify({
            "type": "opened",
            "side": side,
            "symbol": symbol,
            "volume": float(volume),
            "stop": None if fallback_sl else stop,
            "stops": [order["sl"] for order in self.state["orders"]],
            "fallback_sl": fallback_sl,
            "original_stop": original_stop,
            "sl_distance": FALLBACK_SL_DISTANCE if fallback_sl else None,
            "targets": levels,
            "tickets": list(opened),
            "total_orders": len(self.state.get("orders") or []),
            **expected,
            "currency": str(account.currency),
            "chat_id": int(chat_id),
            "message_id": int(message_id),
        })
        return result

    @staticmethod
    def _is_complete_signal(signal: dict | None) -> bool:
        if not signal:
            return False
        try:
            targets = signal.get("tp") or []
            order_count = int(signal.get("order_count", 3))
            return (signal.get("sl") is not None
                    and len(targets) == order_count and order_count in (2, 3)
                    and targets[0] is not None
                    and targets[1] is not None
                    and (order_count == 2 or targets[2] is not None or signal.get("tp3_open")))
        except (TypeError, KeyError):
            return False

    def _configure_active_levels(self, signal: dict, chat_id: int,
                                 message_id: int) -> str:
        if int(self.state.get("chat_id", chat_id)) != int(chat_id):
            return "SEÑAL COMPLETA IGNORADA · no corresponde al grupo de la alerta activa."
        side, stop, targets, fallback_sl = self._validate_signal(
            signal, float(self.state["volume"]), mt5.symbol_info(self.state["symbol"]))
        if side != self.state.get("side"):
            return "SEÑAL COMPLETA IGNORADA · el sentido no coincide con la alerta que abrió las órdenes."
        expected_orders = int(self.state.get("order_count", len(self.state.get("orders") or [])))
        if len(targets) != expected_orders:
            return "SEÑAL COMPLETA IGNORADA · la cantidad de TP no coincide con las órdenes abiertas."

        symbol = str(self.state["symbol"])
        info = mt5.symbol_info(symbol)
        positions = {int(p.ticket): p for p in self._positions(symbol)}
        stage = int(self.state.get("stage", 0))
        applied = 0
        errors = []
        for order in self.state.get("orders", []):
            level = int(order.get("tp_level", 0))
            if level <= stage:
                continue
            ticket = int(order["ticket"])
            position = positions.get(ticket)
            if position is None:
                errors.append(f"TP{level}: orden {ticket} no está abierta")
                continue
            sl_value = (
                self._protection_floor(
                    level, float(position.price_open), targets[0], stage,
                )
                if stage >= 1
                else self._fallback_stop(side, float(position.price_open), info)
                if fallback_sl else stop
            )
            tp_value = targets[level - 1]
            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": symbol,
                "position": ticket,
                "sl": round(sl_value, int(info.digits)),
                "tp": round(tp_value, int(info.digits)) if tp_value is not None else 0,
                "magic": TELEGRAM_MAGIC,
            }
            result = mt5.order_send(request)
            if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
                detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
                errors.append(f"TP{level}: {detail}")
                continue
            order["sl"] = sl_value
            order["tp"] = tp_value
            order["stop_kind"] = (
                "TP1" if stage >= 1 and level == 3
                else "BE" if stage >= 1
                else "SL"
            )
            applied += 1

        fallback_applied = fallback_sl and stage < 1
        self.state["sl"] = None if fallback_applied else stop
        self.state["original_sl"] = stop if fallback_applied else None
        self.state["sl_fallback"] = fallback_applied
        self.state["tp"] = targets
        self.state["tp3_open"] = bool(signal.get("tp3_open"))
        self.state["awaiting_details"] = bool(errors)
        self.state["levels_configured"] = applied
        self.state["details_message_id"] = int(message_id)
        self._save()
        order_count = int(self.state.get("order_count", len(self.state.get("orders") or [])))
        if errors:
            return f"NIVELES APLICADOS {applied}/{order_count} · faltan ajustes: {'; '.join(errors)}"
        self.state["awaiting_details"] = False
        self._save()
        if stage >= 1:
            return f"NIVELES CONFIGURADOS · pisos TP2/TP3 conservados · {applied} órdenes."
        if fallback_sl:
            return (
                f"NIVELES CONFIGURADOS · SL RESPALDO {FALLBACK_SL_DISTANCE:g} "
                f"desde cada entrada en lugar de {stop:g} · {applied} órdenes."
            )
        target_text = "/".join(f"{value:g}" for value in targets if value is not None)
        return f"NIVELES CONFIGURADOS · SL {stop:g} · TP {target_text} en las órdenes abiertas."

    def _queue_entry(self, signal: dict, volume: float, symbol: str,
                     message_id: int, chat_id: int, trigger: str, quote: float) -> str:
        """Create three native MT5 pending orders for a complete signal."""
        account, info = self._demo(symbol)
        side, stop, targets, fallback_sl = self._validate_signal(signal, volume, info)
        low, high = sorted((float(signal["entry_low"]), float(signal["entry_high"])))
        self._volume_check(volume, info)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"No hay cotización actual de {symbol}.")
        current = float(tick.ask if side == "BUY" else tick.bid)
        if low <= current <= high:
            return self._open_sequence(side, volume, symbol, message_id,
                                       chat_id, stop, targets,
                                       fallback_sl=fallback_sl)

        if side == "BUY":
            order_type, boundary = ((mt5.ORDER_TYPE_BUY_STOP, low) if current < low
                                    else (mt5.ORDER_TYPE_BUY_LIMIT, high))
        else:
            order_type, boundary = ((mt5.ORDER_TYPE_SELL_STOP, high) if current > high
                                    else (mt5.ORDER_TYPE_SELL_LIMIT, low))
        order_label = {
            mt5.ORDER_TYPE_BUY_STOP: "BUY STOP", mt5.ORDER_TYPE_BUY_LIMIT: "BUY LIMIT",
            mt5.ORDER_TYPE_SELL_STOP: "SELL STOP", mt5.ORDER_TYPE_SELL_LIMIT: "SELL LIMIT",
        }[order_type]

        tracked = {int(ticket) for state in self._states.values()
                   for ticket in state.get("tickets", [])}
        untracked = [p for p in (mt5.positions_get(symbol=symbol) or ())
                     if int(getattr(p, "magic", 0)) != TELEGRAM_MAGIC
                     or int(p.ticket) not in tracked]
        if untracked:
            raise RuntimeError("Hay operaciones ajenas en ese símbolo; no programaré órdenes para evitar mezclarlas.")

        tag = hashlib.blake2s(f"{chat_id}:{message_id}".encode(), digest_size=4).hexdigest().upper()
        pending_orders = []
        try:
            for level, target in enumerate(targets, start=1):
                order_sl = self._fallback_stop(side, boundary, info) if fallback_sl else stop
                comment = f"OTG{tag}P{level}"
                request = {
                    "action": mt5.TRADE_ACTION_PENDING, "symbol": symbol,
                    "volume": float(volume), "type": order_type,
                    "price": round(boundary, int(info.digits)),
                    "sl": round(order_sl, int(info.digits)),
                    "tp": round(float(target), int(info.digits)) if target is not None else 0,
                    "magic": TELEGRAM_MAGIC, "comment": comment[:31],
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": mt5.ORDER_FILLING_RETURN,
                }
                result = mt5.order_send(request)
                accepted = {getattr(mt5, "TRADE_RETCODE_PLACED", -1),
                            getattr(mt5, "TRADE_RETCODE_DONE", -2)}
                if result is None or result.retcode not in accepted:
                    detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
                    raise RuntimeError(f"Orden pendiente {level}/{len(targets)} rechazada: {detail}")
                order_ticket = int(getattr(result, "order", 0) or 0)
                pending_orders.append({
                    "ticket": order_ticket,
                    "tp_level": level, "comment": comment,
                    "price": round(boundary, int(info.digits)),
                    "sl": round(order_sl, int(info.digits)),
                    "tp": None if target is None else float(target),
                })
                if order_ticket <= 0:
                    raise RuntimeError(f"MT5 aceptó la orden pendiente {level}, pero no devolvió su ticket.")
        except Exception as exc:
            rollback_errors = []
            rollback_pending = []
            rollback_positions = []
            for item in pending_orders:
                ticket = int(item.get("ticket", 0))
                live_order = mt5.orders_get(ticket=ticket) if ticket else None
                if live_order:
                    live_order_ticket = int(live_order[0].ticket)
                    removed = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE,
                                              "order": live_order_ticket, "symbol": symbol,
                                              "magic": TELEGRAM_MAGIC})
                    if removed is None or removed.retcode != mt5.TRADE_RETCODE_DONE:
                        detail = str(mt5.last_error()) if removed is None else f"{removed.retcode}: {removed.comment}"
                        rollback_errors.append(f"orden {live_order_ticket}: {detail}")
                        item["ticket"] = live_order_ticket
                        rollback_pending.append(item)
                elif not ticket:
                    live_order = next((order for order in (mt5.orders_get(symbol=symbol) or ())
                                       if str(getattr(order, "comment", "")).startswith(str(item.get("comment", "")))), None)
                    if live_order is not None:
                        live_order_ticket = int(live_order.ticket)
                        removed = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE,
                                                  "order": live_order_ticket, "symbol": symbol,
                                                  "magic": TELEGRAM_MAGIC})
                        if removed is None or removed.retcode != mt5.TRADE_RETCODE_DONE:
                            detail = str(mt5.last_error()) if removed is None else f"{removed.retcode}: {removed.comment}"
                            rollback_errors.append(f"orden {live_order_ticket}: {detail}")
                            item["ticket"] = live_order_ticket
                            rollback_pending.append(item)
                comment = str(item.get("comment", ""))
                filled = next((p for p in (mt5.positions_get(symbol=symbol) or ())
                               if int(getattr(p, "magic", 0)) == TELEGRAM_MAGIC
                               and str(getattr(p, "comment", "")).startswith(comment)), None)
                if filled is not None:
                    try:
                        self._close_position(filled, "OTG PENDING ROLLBACK")
                    except Exception as close_exc:
                        rollback_errors.append(f"posición {filled.ticket}: {close_exc}")
                        rollback_positions.append({
                            "ticket": int(filled.ticket),
                            "position_id": int(getattr(filled, "identifier", filled.ticket)),
                            "tp_level": int(item["tp_level"]), "tp": item.get("tp"),
                            "sl": item.get("sl"), "stop_kind": "SL",
                            "entry_price": float(filled.price_open),
                            "volume": float(filled.volume), "comment": comment,
                        })
            if rollback_errors:
                self.state = {
                    "active": bool(rollback_positions),
                    "pending": bool(rollback_pending), "pending_native": True,
                    "pending_side": side, "pending_symbol": symbol,
                    "pending_volume": float(volume),
                    "side": side, "symbol": symbol, "volume": float(volume),
                    "sl": None if fallback_sl else stop,
                    "original_sl": stop if fallback_sl else None,
                    "sl_fallback": fallback_sl, "tp": targets, "stage": 0,
                    "order_count": len(targets),
                    "tp3_open": bool(signal.get("tp3_open")),
                    "cruise_extreme": None, "awaiting_details": False,
                    "pending_signal": {**signal, "direction": side, "sl": stop,
                                       "tp": targets, "fallback_sl": fallback_sl},
                    "pending_orders": rollback_pending,
                    "tickets": [item["ticket"] for item in rollback_positions],
                    "orders": rollback_positions,
                    "chat_id": int(chat_id), "message_id": int(message_id),
                }
                self._save()
            suffix = f" · no se pudieron retirar: {'; '.join(rollback_errors)}" if rollback_errors else ""
            raise RuntimeError(f"No se completaron las órdenes pendientes: {exc}{suffix}")

        self.state = {
            "active": False, "pending": True, "pending_native": True,
            "pending_side": side, "pending_symbol": symbol,
            "pending_volume": float(volume),
            "side": side, "symbol": symbol, "volume": float(volume),
            "sl": None if fallback_sl else stop,
            "original_sl": stop if fallback_sl else None,
            "sl_fallback": fallback_sl, "tp": targets, "stage": 0,
            "order_count": len(targets),
            "tp3_open": bool(signal.get("tp3_open")),
            "cruise_extreme": None, "awaiting_details": False,
            "pending_signal": {**signal, "direction": side, "sl": stop,
                               "tp": targets, "fallback_sl": fallback_sl},
            "pending_type": order_label, "pending_price": round(boundary, int(info.digits)),
            "pending_orders": pending_orders, "tickets": [], "orders": [],
            "chat_id": int(chat_id), "message_id": int(message_id),
            "currency": str(account.currency), "created_at": time.time(),
        }
        self._save()
        effective_sl = pending_orders[0]["sl"] if pending_orders else stop
        fallback_note = (
            f" (SL original {stop:g} sustituido por distancia de respaldo {FALLBACK_SL_DISTANCE:g})"
            if fallback_sl else ""
        )
        return (f"ENTRADA PROGRAMADA EN MT5 · {order_label} {boundary:g} · "
                f"{len(pending_orders)} órdenes con TP individual y SL {effective_sl:g}{fallback_note}.")

    def cancel_pending_entry(self, chat_id: int | None = None) -> str | None:
        with self.lock:
            group_ids = (
                [str(int(chat_id))]
                if chat_id is not None
                else [group_id for group_id, state in self._states.items() if state.get("pending")]
            )
            canceled = []
            for group_id in group_ids:
                state_group = None if group_id == "__default__" else int(group_id)
                with self._using_group(state_group):
                    if not self.state.get("pending"):
                        continue
                    side = self.state.get("pending_side", "?")
                    symbol = str(self.state.get("pending_symbol", ""))
                    remaining = []
                    errors = []
                    if self.state.get("pending_native") and mt5 is None:
                        errors.append("MT5 no está disponible para cancelar órdenes")
                    if self.state.get("pending_native") and mt5 is not None:
                        try:
                            self._demo(symbol)
                            self._reconcile_native_pending_locked()
                        except Exception as exc:
                            errors.append(str(exc))
                        for pending in self.state.get("pending_orders", []):
                            if errors:
                                remaining.append(pending)
                                continue
                            ticket = int(pending.get("ticket", 0) or 0)
                            if not ticket or not mt5.orders_get(ticket=ticket):
                                continue
                            result = mt5.order_send({
                                "action": mt5.TRADE_ACTION_REMOVE, "order": ticket,
                                "symbol": symbol, "magic": TELEGRAM_MAGIC,
                            })
                            if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
                                detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
                                errors.append(f"{ticket}: {detail}")
                                remaining.append(pending)
                    if errors:
                        self.state["pending_orders"] = remaining
                        self.state["pending"] = bool(remaining)
                        self._save()
                        canceled.append(f"Grupo {group_id}: {side} · no se pudieron cancelar {'; '.join(errors)}")
                        continue
                    has_positions = bool(self.state.get("tickets"))
                    self._notify({
                        "type": "entry_cancelled",
                        "chat_id": self.state.get("chat_id"),
                        "message_id": self.state.get("message_id"),
                        "reason": f"Entradas pendientes {side} canceladas en MT5.",
                    })
                    if has_positions:
                        self.state["pending"] = False
                        self.state["pending_orders"] = []
                        self.state["active"] = True
                        self.state["last_result"] = "Pendientes canceladas; las posiciones ya abiertas siguen activas."
                        canceled.append(f"Grupo {group_id}: {side} pendiente cancelada; posiciones abiertas se mantienen")
                    else:
                        self.state = {
                            "active": False, "pending": False,
                            "last_result": f"Entrada programada {side} cancelada.",
                        }
                        canceled.append(f"Grupo {group_id}: {side}")
            if not canceled:
                return None
            self._save()
            return "ENTRADA(S) PROGRAMADA(S) CANCELADA(S) · " + " · ".join(canceled)

    def request_signal_deletion(
        self, message_id: int, chat_id: int | None = None,
    ) -> str | None:
        """Start a one-minute grace window for a deleted source message."""
        if chat_id is None:
            return None
        deleted_id = int(message_id)
        with self.lock:
            with self._using_group(int(chat_id)):
                state = self.state
                source_ids = {
                    int(value) for value in (
                        state.get("message_id"), state.get("details_message_id"),
                    ) if value is not None
                }
                if not (state.get("active") or state.get("pending")) or deleted_id not in source_ids:
                    return None
                grace = state.get("deletion_grace") or {}
                if int(grace.get("message_id", -1)) != deleted_id:
                    state["deletion_grace"] = {
                        "message_id": deleted_id, "deleted_at": time.time(),
                    }
                self._save()
                return "MENSAJE BORRADO · esperaré 1 minuto por una corrección del experto."

    def close_deleted_signal(
        self, message_id: int, chat_id: int | None = None,
        cause: str = "Señal Eliminada",
    ) -> str | None:
        """Close only the active sequence associated with the given source message."""
        with self.lock:
            deleted_id = int(message_id)
            if chat_id is None:
                has_matching_active_signal = any(
                    (state.get("active") or state.get("pending"))
                    and deleted_id in {
                        int(value) for value in (
                            state.get("message_id"), state.get("details_message_id"),
                        ) if value is not None
                    }
                    for state in self._states.values()
                )
                if has_matching_active_signal:
                    return (
                        f"BORRADO NO ASOCIADO · Telegram no identificó el grupo del mensaje "
                        f"{deleted_id}; no cerré ninguna operación por seguridad."
                    )
                return None
            candidates = []
            for group_key, state in self._states.items():
                if not (state.get("active") or state.get("pending")):
                    continue
                state_chat_id = state.get("chat_id")
                if state_chat_id is None or int(state_chat_id) != int(chat_id):
                    continue
                source_ids = {
                    int(value) for value in (
                        state.get("message_id"), state.get("details_message_id"),
                    ) if value is not None
                }
                if deleted_id in source_ids:
                    candidates.append((group_key, state))

            if not candidates:
                return None
            if len(candidates) != 1:
                return (
                    f"SEÑAL ELIMINADA · no cerré el mensaje {deleted_id}: "
                    "el aviso de Telegram no identificó el grupo y hay más de una señal coincidente."
                )

            group_key, candidate_state = candidates[0]
            group_id = None if group_key == "__default__" else int(group_key)
            with self._using_group(group_id):
                state = self.state
                signal_chat_id = state.get("chat_id")
                root_message_id = state.get("message_id")
                side = str(state.get("side") or state.get("pending_side") or "?").upper()
                symbol = str(state.get("symbol") or state.get("pending_symbol") or "")
                volume = float(state.get("volume") or state.get("pending_volume") or 0)
                original_orders = list(state.get("orders") or [])
                original_tickets = [int(value) for value in state.get("tickets", [])]
                pending_orders = list(state.get("pending_orders") or [])
                errors = []

                if state.get("pending_native") and pending_orders:
                    try:
                        self._demo(symbol)
                    except Exception as exc:
                        errors.append(f"MT5: {exc}")
                    else:
                        live_positions = tuple(mt5.positions_get(symbol=symbol) or ())
                        for pending in pending_orders:
                            order_ticket = int(pending.get("ticket", 0) or 0)
                            comment = str(pending.get("comment") or "")
                            live_order = mt5.orders_get(ticket=order_ticket) if order_ticket else None
                            if live_order:
                                result = mt5.order_send({
                                    "action": mt5.TRADE_ACTION_REMOVE,
                                    "order": order_ticket,
                                    "symbol": symbol,
                                    "magic": TELEGRAM_MAGIC,
                                })
                                if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
                                    detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
                                    still_live = mt5.orders_get(ticket=order_ticket)
                                    if still_live:
                                        errors.append(f"orden {order_ticket}: {detail}")
                            filled = next((position for position in live_positions
                                           if int(getattr(position, "magic", 0)) == TELEGRAM_MAGIC
                                           and comment
                                           and str(getattr(position, "comment", "")).startswith(comment)), None)
                            if filled is not None and int(filled.ticket) not in {
                                int(item.get("ticket", 0)) for item in state.get("orders", [])
                            }:
                                order_state = {
                                    "ticket": int(filled.ticket),
                                    "position_id": int(getattr(filled, "identifier", filled.ticket)),
                                    "tp_level": int(pending.get("tp_level", 0)),
                                    "tp": pending.get("tp"), "sl": pending.get("sl"),
                                    "stop_kind": "SL", "entry_price": float(filled.price_open),
                                    "volume": float(filled.volume), "comment": comment,
                                }
                                state.setdefault("orders", []).append(order_state)
                                state.setdefault("tickets", []).append(int(filled.ticket))
                        # A pending order can fill between the first position
                        # snapshot and its cancellation request. Recheck by its
                        # unique order comment before deciding the sequence is clear.
                        live_positions = tuple(mt5.positions_get(symbol=symbol) or ())
                        for pending in pending_orders:
                            comment = str(pending.get("comment") or "")
                            filled = next((position for position in live_positions
                                           if int(getattr(position, "magic", 0)) == TELEGRAM_MAGIC
                                           and comment
                                           and str(getattr(position, "comment", "")).startswith(comment)), None)
                            if filled is None or int(filled.ticket) in {
                                int(item.get("ticket", 0)) for item in state.get("orders", [])
                            }:
                                continue
                            state.setdefault("orders", []).append({
                                "ticket": int(filled.ticket),
                                "position_id": int(getattr(filled, "identifier", filled.ticket)),
                                "tp_level": int(pending.get("tp_level", 0)),
                                "tp": pending.get("tp"), "sl": pending.get("sl"),
                                "stop_kind": "SL", "entry_price": float(filled.price_open),
                                "volume": float(filled.volume), "comment": comment,
                            })
                            state.setdefault("tickets", []).append(int(filled.ticket))
                        state["pending_orders"] = [
                            item for item in pending_orders
                            if item.get("ticket") and mt5.orders_get(ticket=int(item["ticket"]))
                        ]
                        state["pending"] = bool(state["pending_orders"])

                original_orders = list(state.get("orders") or [])

                if state.get("active") or state.get("tickets"):
                    try:
                        self._demo(symbol)
                        positions = list(self._positions(symbol))
                    except Exception as exc:
                        positions = []
                        errors.append(f"MT5: {exc}")
                    for position in positions:
                        try:
                            self._close_position(position, f"OTG {cause.upper()}")
                        except Exception as exc:
                            errors.append(str(exc))

                remaining_positions = []
                if mt5 is not None and symbol:
                    tracked_tickets = {int(value) for value in state.get("tickets", [])}
                    try:
                        remaining_positions = [
                            position for position in (mt5.positions_get(symbol=symbol) or ())
                            if int(getattr(position, "magic", 0)) == TELEGRAM_MAGIC
                            and int(position.ticket) in tracked_tickets
                        ]
                    except Exception as exc:
                        errors.append(f"No pude confirmar las posiciones restantes: {exc}")

                remaining_orders = []
                if mt5 is not None and state.get("pending_native"):
                    for pending in state.get("pending_orders", []):
                        ticket = int(pending.get("ticket", 0) or 0)
                        try:
                            if ticket and mt5.orders_get(ticket=ticket):
                                remaining_orders.append(pending)
                        except Exception as exc:
                            errors.append(f"No pude confirmar la orden pendiente {ticket}: {exc}")
                state["pending_orders"] = remaining_orders if not errors else pending_orders
                state["pending"] = bool(remaining_orders) or bool(errors and pending_orders)

                if errors or remaining_positions or remaining_orders:
                    remaining_tickets = [int(position.ticket) for position in remaining_positions]
                    state["tickets"] = (
                        sorted(set(remaining_tickets) | set(original_tickets))
                        if errors else remaining_tickets
                    )
                    state["active"] = bool(remaining_tickets) or bool(
                        errors and (original_tickets or original_orders)
                    )
                    state["delete_requested"] = deleted_id
                    state["delete_cause"] = cause
                    state["last_result"] = f"{cause}; cierre incompleto, revisar MT5."
                    self._save()
                    if not state.get("delete_failure_notified"):
                        self._notify({
                            "type": "signal_delete_close_failed",
                            "side": side, "symbol": symbol,
                            "chat_id": signal_chat_id, "message_id": root_message_id,
                            "volume": volume,
                            "tickets": [int(position.ticket) for position in remaining_positions],
                            "remaining": [int(position.ticket) for position in remaining_positions],
                            "total_orders": len(original_orders),
                            "remaining_pending": len(state.get("pending_orders") or []),
                            "reason": cause,
                            "close_errors": errors,
                        })
                        state["delete_failure_notified"] = True
                        self._save()
                    return (
                        f"{cause.upper()} · cierre incompleto; revisa MT5. "
                        + "; ".join(errors or [
                            f"quedan {len(remaining_positions)} posiciones u órdenes pendientes"
                        ])
                    )

                had_positions = bool(state.get("tickets") or original_orders)
                if had_positions:
                    order_ids = [
                        int(item.get("position_id", item.get("ticket", 0)))
                        for item in state.get("orders", [])
                        if int(item.get("position_id", item.get("ticket", 0))) > 0
                    ]
                    event = {
                        "type": "trade_closed_unknown",
                        "side": side, "symbol": symbol, "volume": volume,
                        "chat_id": signal_chat_id, "message_id": root_message_id,
                        "tickets": [int(item.get("ticket", 0)) for item in original_orders],
                        "total_orders": len(original_orders),
                        "closed_levels": [int(item.get("tp_level", 0)) for item in original_orders],
                        "stage": int(state.get("stage", 0)),
                        "reason": cause,
                        "close_summary": cause,
                        "preserve_actual_be_pnl": True,
                    }
                    self._attach_profit_details(event, order_ids, sequence_closed=True)
                    self._notify(event)
                else:
                    self._notify({
                        "type": "signal_deleted",
                        "side": side, "symbol": symbol,
                        "chat_id": signal_chat_id, "message_id": root_message_id,
                        "reason": cause,
                    })

                self.state = {
                    "active": False, "pending": False,
                    "last_result": f"{cause}; órdenes canceladas y posiciones cerradas.",
                }
                self._save()
                return f"{cause.upper()} · órdenes pendientes canceladas y posiciones cerradas."

    def _refresh_active_sequence_locked(self) -> str | None:
        if not self.state.get("active"):
            return None
        result = self._sync_market_targets_locked()
        if not self.state.get("active"):
            return result
        cruise_result = self._manage_cruise_locked()
        symbol = str(self.state.get("symbol", ""))
        open_positions = self._positions(symbol)
        open_tickets = {int(position.ticket) for position in open_positions}
        self.state["tickets"] = [int(ticket) for ticket in self.state.get("tickets", [])
                                  if int(ticket) in open_tickets]
        if not open_positions:
            if self.state.get("pending") and self.state.get("pending_native"):
                self._save()
                outcomes = [item for item in (result, cruise_result) if item]
                return " · ".join(outcomes) if outcomes else "Hay órdenes pendientes de activación en MT5."
            for order in self.state.get("orders", []):
                if not order.get("exit_kind"):
                    exit_reason = self._exit_reason(
                        int(order.get("position_id", order.get("ticket", 0)))
                    )
                    if exit_reason == "TP":
                        order["exit_kind"] = "TP"
                    elif exit_reason == "SL":
                        order["exit_kind"] = str(order.get("stop_kind") or "SL").upper()
                    else:
                        order["exit_kind"] = str(
                            order.get("stop_kind") or "OTHER"
                        ).upper()
            event = {
                "type": "trade_closed_unknown",
                "chat_id": self.state.get("chat_id"),
                "message_id": self.state.get("message_id"),
                "stage": int(self.state.get("stage", 0)),
            }
            event["close_summary"] = self._exit_summary()
            event["breakeven_final"] = bool(self._final_breakeven_stage())
            all_position_ids = [
                int(item.get("position_id", item["ticket"]))
                for item in self.state.get("orders", [])
            ]
            self._attach_profit_details(
                event, all_position_ids, sequence_closed=True,
            )
            self._notify(event)
            self.state = {"active": False, "last_result": "La secuencia anterior ya no tiene órdenes abiertas."}
        self._save()
        outcomes = [item for item in (result, cruise_result) if item]
        return " · ".join(outcomes) if outcomes else None

    def process_signal_message(self, signal: dict | None, alert_direction: str | None,
                               volume: float, symbol: str, message_id: int,
                               chat_id: int, order_count: int = 3,
                               from_edit: bool = False) -> str:
        with self.lock, self._using_group(chat_id):
            return self._process_signal_message_for_group(
                signal, alert_direction, volume, symbol, message_id, chat_id,
                order_count, from_edit,
            )

    def _process_signal_message_for_group(
        self, signal: dict | None, alert_direction: str | None,
        volume: float, symbol: str, message_id: int, chat_id: int,
        order_count: int = 3, from_edit: bool = False,
    ) -> str:
        """Route an immediate direction alert or a complete follow-up signal."""
        with self.lock:
            complete = self._is_complete_signal(signal)
            side = str((signal or {}).get("direction") or alert_direction or "").upper()

            grace = self.state.get("deletion_grace") or {}
            grace_active = bool(grace and time.time() - float(grace.get("deleted_at", 0)) < 60)
            source_ids = {
                int(value) for value in (
                    self.state.get("message_id"), self.state.get("details_message_id"),
                ) if value is not None
            }
            related_edit = from_edit and int(message_id) in source_ids
            replacement = grace_active and bool(side)

            if self.state.get("active"):
                self._refresh_active_sequence_locked()

            if self.state.get("pending"):
                pending_side = str(self.state.get("pending_side", "")).upper()
                if related_edit or replacement:
                    if side != pending_side:
                        closed = self.close_deleted_signal(
                            int(self.state.get("message_id", message_id)), chat_id,
                            cause="Señal Invertida",
                        )
                        if self.state.get("pending") or self.state.get("active"):
                            return f"SEÑAL INVERTIDA · no pude retirar la entrada anterior: {closed or 'revisa MT5' }"
                    elif complete:
                        self.state["deletion_grace"] = None
                        self._save()
                        # Replace the pending setup using the newly supplied levels.
                        self.cancel_pending_entry(chat_id)
                    else:
                        self.state["deletion_grace"] = None
                        self._save()
                        return "SEÑAL REPUBLICADA · se conserva la entrada MT5 pendiente."
                else:
                    return f"ENTRADA PROGRAMADA · ya hay una entrada {pending_side} esperando rango; ignoré la señal repetida."

            if self.state.get("active"):
                if related_edit or replacement:
                    current_side = str(self.state.get("side", "")).upper()
                    if side and side != current_side:
                        closed = self.close_deleted_signal(
                            int(self.state.get("message_id", message_id)), chat_id,
                            cause="Señal Invertida",
                        )
                        if self.state.get("active") or self.state.get("pending"):
                            return f"SEÑAL INVERTIDA · no abrí la nueva dirección porque el cierre anterior falló: {closed}"
                    elif complete:
                        self.state["deletion_grace"] = None
                        self._save()
                        try:
                            self._demo(str(self.state["symbol"]))
                            configured = self._configure_active_levels(signal, chat_id, message_id)
                        except Exception as exc:
                            configured = f"NIVELES APLICADOS 0/{len(self.state.get('orders') or [])} · {exc}"
                        if configured.startswith("NIVELES APLICADOS"):
                            closed = self.close_deleted_signal(
                                int(self.state.get("message_id", message_id)), chat_id,
                                cause="Niveles rechazados por MT5",
                            )
                            if self.state.get("active") or self.state.get("pending"):
                                return f"NIVELES RECHAZADOS · cierre anterior incompleto: {closed}"
                            return self._process_signal_message_for_group(
                                signal, alert_direction, volume, symbol, message_id,
                                chat_id, order_count, False,
                            )
                        return configured
                    elif side:
                        self.state["deletion_grace"] = None
                        self._save()
                        return "SEÑAL REPUBLICADA · se conserva la secuencia activa."
                elif (complete and self.state.get("awaiting_details")
                        and side == str(self.state.get("side", "")).upper()):
                    try:
                        self._demo(str(self.state["symbol"]))
                        return self._configure_active_levels(signal, chat_id, message_id)
                    except Exception as exc:
                        return f"NIVELES NO APLICADOS · {exc}"
                if self.state.get("active"):
                    return "SEÑAL IGNORADA · ya hay una secuencia activa; no duplico operaciones."

            if self.state.get("deletion_grace"):
                self.state["deletion_grace"] = None
                self._save()

            if complete:
                _account, info = self._demo(symbol)
                order_count = int(signal.get("order_count", order_count))
                side, stop, targets, fallback_sl = self._validate_signal(signal, volume, info)
                low = signal.get("entry_low")
                high = signal.get("entry_high")
                tick = mt5.symbol_info_tick(symbol)
                if tick is None:
                    raise RuntimeError(f"No hay cotización actual de {symbol}.")
                quote = float(tick.ask if side == "BUY" else tick.bid)
                if low is None or high is None:
                    return self._open_sequence(side, volume, symbol, message_id,
                                               chat_id, stop, targets,
                                               fallback_sl=fallback_sl,
                                               order_count=order_count)
                low, high = sorted((float(low), float(high)))
                normalized = {**signal, "direction": side, "entry_low": low,
                              "entry_high": high, "sl": stop, "tp": targets}
                if low <= quote <= high:
                    return self._open_sequence(side, volume, symbol, message_id,
                                               chat_id, stop, targets,
                                               fallback_sl=fallback_sl,
                                               order_count=order_count)
                trigger = "outside_band"
                return self._queue_entry(normalized, volume, symbol, message_id,
                                         chat_id, trigger, quote)

            if alert_direction in ("BUY", "SELL"):
                return self._open_sequence(alert_direction, volume, symbol,
                                           message_id, chat_id,
                                           order_count=order_count)
            return "AVISO IGNORADO · no encontré dirección ni una señal completa."

    def _close_position(self, position, comment: str) -> None:
        tick = mt5.symbol_info_tick(position.symbol)
        if tick is None:
            raise RuntimeError("Sin cotización para cerrar.")
        is_buy = position.type == mt5.POSITION_TYPE_BUY
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": position.symbol,
            "position": int(position.ticket),
            "volume": float(position.volume),
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "price": float(tick.bid if is_buy else tick.ask),
            "deviation": 30,
            "magic": TELEGRAM_MAGIC,
            "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._fill_mode(mt5.symbol_info(position.symbol)),
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
            raise RuntimeError(f"Cierre {position.ticket} rechazado: {detail}")

    def _move_to_be(self, position) -> None:
        entry = round(float(position.price_open), int(mt5.symbol_info(position.symbol).digits))
        current_sl = float(position.sl or 0)
        is_buy = position.type == mt5.POSITION_TYPE_BUY
        if (is_buy and current_sl >= entry) or (not is_buy and current_sl > 0 and current_sl <= entry):
            return
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": position.symbol,
            "position": int(position.ticket),
            "sl": entry,
            "tp": float(position.tp or 0),
            "magic": TELEGRAM_MAGIC,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
            raise RuntimeError(f"BE {position.ticket} rechazado: {detail}")

    def _realized_gross_by_position_ids(self, position_ids: list[int]) -> dict[int, float]:
        identifiers = sorted({int(value) for value in position_ids})
        if not identifiers:
            raise RuntimeError("La secuencia no contiene identificadores de posición.")
        if mt5 is None:
            raise RuntimeError("MT5 no está disponible para consultar el P&L realizado.")
        exit_entries = {
            getattr(mt5, "DEAL_ENTRY_OUT", -1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", -2),
        }
        profits = {}
        for attempt in range(5):
            for position_id in identifiers:
                if position_id in profits:
                    continue
                deals = mt5.history_deals_get(position=position_id)
                if not deals:
                    continue
                exit_deals = [
                    deal for deal in deals
                    if getattr(deal, "entry", None) in exit_entries
                ]
                if exit_deals:
                    values = [float(deal.profit) for deal in exit_deals]
                    if any(not math.isfinite(value) for value in values):
                        raise RuntimeError(
                            f"MT5 devolvió un resultado inválido para la posición {position_id}."
                        )
                    profits[position_id] = math.fsum(values)
            if len(profits) == len(identifiers):
                return profits
            if attempt < 4:
                time.sleep(0.1)
        missing = sorted(set(identifiers) - set(profits))
        raise RuntimeError(
            "MT5 todavía no muestra el cierre de las posiciones: "
            + ", ".join(map(str, missing))
        )

    def _realized_pips_by_position_ids(self, position_ids: list[int]) -> float:
        identifiers = sorted({int(value) for value in position_ids})
        if not identifiers:
            raise RuntimeError("La secuencia no contiene identificadores de posición.")
        if mt5 is None:
            raise RuntimeError("MT5 no está disponible para consultar los pips realizados.")
        side = str(self.state.get("side") or "").upper()
        if side not in {"BUY", "SELL"}:
            raise RuntimeError("No se conoce la dirección de la operación para calcular pips.")
        direction = 1 if side == "BUY" else -1
        orders = {}
        for order in self.state.get("orders", []):
            position_id = order.get("position_id")
            if position_id is None:
                position_id = order.get("ticket")
            if position_id is not None:
                orders[int(position_id)] = order
        exit_entries = {
            getattr(mt5, "DEAL_ENTRY_OUT", -1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", -2),
        }
        entry_value = getattr(mt5, "DEAL_ENTRY_IN", 0)
        pips_by_position = {}
        for attempt in range(5):
            for position_id in identifiers:
                if position_id in pips_by_position:
                    continue
                order = orders.get(position_id)
                if order is None:
                    continue
                deals = mt5.history_deals_get(position=position_id) or ()
                exits = [
                    deal for deal in deals
                    if getattr(deal, "entry", None) in exit_entries
                ]
                if not exits:
                    continue
                entry_price = self._finite_price(order.get("entry_price"))
                if entry_price is None:
                    entries = [
                        deal for deal in deals
                        if getattr(deal, "entry", None) == entry_value
                    ]
                    entry_volume = math.fsum(
                        float(getattr(deal, "volume", 0) or 0) for deal in entries
                    )
                    if entry_volume <= 0:
                        continue
                    entry_price = math.fsum(
                        float(deal.price) * float(getattr(deal, "volume", 0) or 0)
                        for deal in entries
                    ) / entry_volume
                exit_volume = math.fsum(
                    float(getattr(deal, "volume", 0) or 0) for deal in exits
                )
                if exit_volume <= 0:
                    continue
                weighted_pips = math.fsum(
                    (float(deal.price) - entry_price)
                    * direction
                    * PIPS_PER_PRICE_UNIT
                    * float(getattr(deal, "volume", 0) or 0)
                    for deal in exits
                ) / exit_volume
                if not math.isfinite(weighted_pips):
                    raise RuntimeError(
                        f"MT5 devolvió pips inválidos para la posición {position_id}."
                    )
                pips_by_position[position_id] = weighted_pips
            if len(pips_by_position) == len(identifiers):
                return math.fsum(pips_by_position.values())
            if attempt < 4:
                time.sleep(0.1)
        missing = sorted(set(identifiers) - set(pips_by_position))
        raise RuntimeError(
            "MT5 todavía no muestra los precios de cierre para calcular pips: "
            + ", ".join(map(str, missing))
        )

    @staticmethod
    def _finite_price(value) -> float | None:
        try:
            price = float(value)
        except (TypeError, ValueError):
            return None
        return price if math.isfinite(price) else None

    def _attach_profit_details(
        self, event: dict, closed_position_ids: list[int], sequence_closed: bool,
    ) -> None:
        closed_ids = sorted({int(value) for value in closed_position_ids})
        position_ids = list(closed_ids)
        if sequence_closed:
            position_ids.extend(
                int(order.get("position_id", order["ticket"]))
                for order in self.state.get("orders", [])
            )
        try:
            profits = self._realized_gross_by_position_ids(position_ids)
        except (RuntimeError, TypeError, ValueError) as exc:
            event["pnl_error"] = str(exc)
            if not sequence_closed:
                return
            profits = {}
        for order in self.state.get("orders", []):
            position_id = int(order.get("position_id", order["ticket"]))
            if (order.get("exit_kind") == "BE" and position_id in profits
                    and not event.get("preserve_actual_be_pnl")):
                profits[position_id] = 0.0
        if profits:
            event["closed_order_profit"] = round(
                math.fsum(profits[position_id] for position_id in closed_ids), 2,
            )
            event["closed_order_profits_by_level"] = {
                str(int(order.get("tp_level", 0))): round(
                    profits[int(order.get("position_id", order["ticket"]))], 2,
                )
                for order in self.state.get("orders", [])
                if int(order.get("position_id", order["ticket"])) in closed_ids
                and int(order.get("position_id", order["ticket"])) in profits
                and int(order.get("tp_level", 0)) in (2, 3)
            }
        event["currency"] = str(self.state.get("currency") or "")
        if sequence_closed:
            event["closed_at"] = datetime.now(timezone.utc).isoformat()
            if profits:
                event["gross_profit"] = round(math.fsum(profits.values()), 2)
            try:
                event["realized_pips"] = round(
                    self._realized_pips_by_position_ids(position_ids), 4,
                )
            except (RuntimeError, TypeError, ValueError) as exc:
                event["pips_error"] = str(exc)

    def _final_breakeven_stage(self) -> int:
        stage = int(self.state.get("stage", 0))
        remaining_orders = [
            order for order in self.state.get("orders", [])
            if int(order.get("tp_level", 0)) > stage
        ]
        if (stage in (1, 2) and remaining_orders
                and all(order.get("exit_kind") == "BE" for order in remaining_orders)):
            return stage
        return 0

    def _exit_summary(self, orders: list[dict] | None = None) -> str:
        """Describe each TP order by its confirmed exit mechanism."""
        selected = orders if orders is not None else self.state.get("orders", [])
        groups: dict[str, list[int]] = {}
        for order in selected:
            level = int(order.get("tp_level", 0))
            kind = str(order.get("exit_kind") or "").upper()
            if not kind:
                reason = self._exit_reason(int(order.get("position_id", order.get("ticket", 0))))
                if reason == "TP":
                    kind = "TP"
                elif reason == "SL":
                    kind = str(order.get("stop_kind") or "SL").upper()
                else:
                    kind = "UNKNOWN"
            label = (
                "alcanzado" if kind == "TP" else
                "por crucero" if kind.startswith("CRUISE_") else
                "por breakeven" if kind == "BE" else
                "por piso TP1" if kind == "TP1" else
                "por SL inicial" if kind == "SL" else
                "cierre sin causa confirmada"
            )
            groups.setdefault(label, []).append(level)

        parts = []
        for label, levels in groups.items():
            names = [f"TP{level}" for level in sorted(set(levels)) if level]
            if names:
                level_text = names[0] if len(names) == 1 else " y ".join(names)
                parts.append(f"{level_text} {label}")
        return " · ".join(parts) or "Cierre sin causa TP/crucero confirmada"

    def _exit_reason(self, ticket: int) -> str | None:
        deals = mt5.history_deals_get(position=int(ticket))
        if not deals:
            return None
        exit_entries = {
            getattr(mt5, "DEAL_ENTRY_OUT", -1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", -2),
        }
        for deal in sorted(deals, key=lambda item: (getattr(item, "time_msc", 0), getattr(item, "ticket", 0)), reverse=True):
            if getattr(deal, "entry", None) not in exit_entries:
                continue
            reason = getattr(deal, "reason", None)
            if reason == getattr(mt5, "DEAL_REASON_TP", object()):
                return "TP"
            if reason == getattr(mt5, "DEAL_REASON_SL", object()):
                return "SL"
            # The optional MT5 EA closes Telegram SELL positions when Bid
            # reaches the signal TP. MT5 records that market close as an
            # expert/manual deal rather than as a server-side TP.
            deal_comment = str(getattr(deal, "comment", "") or "").upper()
            if "OTG_BID_TP" in deal_comment:
                return "TP"
            return "OTHER"
        return None

    def _apply_tp_locked(self, level: int, market_closed: bool = False) -> str:
        order = next((item for item in self.state.get("orders", [])
                      if int(item.get("tp_level", 0)) == level), None)
        if order is None:
            return f"TP{level} · no encuentro la orden asociada; revisa MT5."
        symbol = str(self.state["symbol"])
        ticket = int(order["ticket"])
        positions = {int(position.ticket): position for position in self._positions(symbol)}
        if not market_closed:
            position = positions.get(ticket)
            if position is None:
                reason = self._exit_reason(int(order.get("position_id", ticket)))
                if reason == "TP":
                    market_closed = True
                else:
                    return f"TP{level} sticker recibido, pero la orden {ticket} ya no está abierta ({reason or 'sin cierre TP confirmado'}); no cerré otra."
            else:
                self._close_position(position, f"OTG TP{level} sticker")

        self.state["stage"] = level
        remaining = {int(position.ticket): position for position in self._positions(symbol)}
        self.state["tickets"] = [ticket for ticket in self.state.get("tickets", [])
                                  if int(ticket) in remaining]
        order["exit_kind"] = "TP"
        self._save()
        event = {
            "type": "tp_hit",
            "level": level,
            "side": self.state.get("side"),
            "symbol": self.state.get("symbol"),
            "chat_id": self.state.get("chat_id"),
            "message_id": self.state.get("message_id"),
            "source": "MT5" if market_closed else "sticker",
        }
        position_id = int(order.get("position_id", ticket))
        self._attach_profit_details(
            event, [position_id], sequence_closed=(
                level >= int(self.state.get("order_count", 3))
            ),
        )

        protection_errors = []
        protection_ok = 0
        if level in (1, 2):
            info = mt5.symbol_info(symbol)
            is_buy = str(self.state.get("side", "")).upper() == "BUY"
            if level == 1:
                tick = mt5.symbol_info_tick(symbol)
                if tick is not None:
                    self.state["cruise_extreme"] = float(tick.bid if is_buy else tick.ask)
            targets = self.state.get("tp") or []
            tp1 = targets[0] if targets else None
            eligible_tickets = (
                list(self.state["tickets"]) if level == 1 else [
                    int(item["ticket"]) for item in self.state.get("orders", [])
                    if int(item.get("tp_level", 0)) == 3
                    and int(item["ticket"]) in remaining
                ]
            )
            for ticket in eligible_tickets:
                position = remaining.get(int(ticket))
                if not position:
                    continue
                tracked_order = next(
                    (item for item in self.state.get("orders", [])
                     if int(item.get("ticket", 0)) == int(ticket)),
                    None,
                )
                if tracked_order is None:
                    protection_errors.append(f"No encuentro el nivel TP de la orden {ticket}.")
                    continue
                order_level = int(tracked_order.get("tp_level", 0))
                floor = self._protection_floor(
                    order_level, float(position.price_open), tp1, level,
                )
                try:
                    current_sl = float(position.sl or 0)
                    already_protected = (
                        current_sl >= floor if is_buy and current_sl > 0
                        else current_sl <= floor if current_sl > 0
                        else False
                    )
                    target_sl = (
                        max(current_sl, floor) if is_buy and current_sl > 0
                        else min(current_sl, floor) if current_sl > 0
                        else floor
                    )
                    if not already_protected:
                        self._set_position_stop(position, target_sl, info)
                        tracked_order["sl"] = target_sl
                        tracked_order["stop_kind"] = "TP1" if level == 2 else "BE"
                    protection_ok += 1
                except Exception as exc:
                    protection_errors.append(str(exc))
            self._save()
            event["protection_applied"] = protection_ok
            event["protection_expected"] = len(eligible_tickets)
            event["protection_errors"] = protection_errors
            protected_levels = [
                int(item.get("tp_level", 0)) for item in self.state.get("orders", [])
                if level == 1 and int(item.get("tp_level", 0)) > 1
            ]
            if level == 2 and eligible_tickets:
                protected_levels = [3]
            event["protection_floors"] = (
                [f"TP{order_level}:BE" for order_level in protected_levels]
                if level == 1 else
                ([] if int(self.state.get("order_count", 3)) == 2 else
                (["TP3:TP1" if tp1 is not None else "TP3:BE (TP1 no configurado)"]
                 if eligible_tickets else ["TP3:sin posición abierta"]))
            )

        self._notify(event)

        if level >= int(self.state.get("order_count", 3)):
            self.state = {"active": False, "last_result": f"TP{level} cerró la secuencia"}
            self._save()
            return f"TP{level} · la última orden ya cerró por precio o se cerró con el sticker."
        if level in (1, 2):
            if protection_errors:
                return (
                    f"TP{level} · orden cerrada; protección aplicada a "
                    f"{protection_ok}/{len(eligible_tickets)}. REVISA MT5: {protection_errors[0]}"
                )
            if level == 2:
                if int(self.state.get("order_count", 3)) == 2:
                    self.state = {"active": False, "last_result": "TP2 cerró la secuencia de dos objetivos"}
                    self._save()
                    return "TP2 · la segunda y última orden cerró la secuencia."
                return (
                    "TP2 · orden cerrada; piso TP1 activado para TP3."
                    if eligible_tickets else
                    "TP2 · orden cerrada; no queda TP3 abierto para proteger."
                )
            return (
                f"TP1 · orden cerrada por {'MT5' if market_closed else 'sticker'}; "
                f"protección aplicada a {protection_ok}/{len(eligible_tickets)} "
                "(órdenes restantes a BE)."
            )
        return f"TP2 · orden cerrada por {'MT5' if market_closed else 'sticker'}; queda la orden TP3."

    def _cruise_atr(self, symbol: str) -> float:
        timeframe = getattr(mt5, "TIMEFRAME_M5", None)
        if timeframe is None or not hasattr(mt5, "copy_rates_from_pos"):
            raise RuntimeError("MT5 no expone velas M5 para calcular el ATR del crucero.")
        rates = mt5.copy_rates_from_pos(
            symbol, timeframe, 1, CRUISE_ATR_PERIOD + 1,
        )
        if rates is None or len(rates) < CRUISE_ATR_PERIOD + 1:
            raise RuntimeError("No hay suficientes velas M5 cerradas para calcular ATR(14).")

        true_ranges = []
        for index in range(1, len(rates)):
            previous_close = float(rates[index - 1]["close"])
            high = float(rates[index]["high"])
            low = float(rates[index]["low"])
            true_ranges.append(max(
                high - low,
                abs(high - previous_close),
                abs(low - previous_close),
            ))
        atr = math.fsum(true_ranges) / len(true_ranges)
        if not math.isfinite(atr) or atr <= 0:
            raise RuntimeError("ATR(14) M5 devolvió un valor inválido.")
        return atr

    def _manage_cruise_locked(self) -> str | None:
        if not getattr(self, "cruise_mode_enabled", True):
            return None
        stage = int(self.state.get("stage", 0))
        if stage < 1:
            return None

        symbol = str(self.state["symbol"])
        positions = {
            int(position.ticket): position
            for position in self._positions(symbol)
        }
        managed_orders = [
            order for order in self.state.get("orders", [])
            if int(order.get("tp_level", 0)) > stage
            and int(order.get("ticket", 0)) in positions
        ]
        if not managed_orders:
            return None

        atr = self._cruise_atr(symbol)
        tick = mt5.symbol_info_tick(symbol)
        info = mt5.symbol_info(symbol)
        if tick is None or info is None:
            raise RuntimeError(f"No hay cotización o especificación disponible para {symbol}.")

        is_buy = str(self.state.get("side", "")).upper() == "BUY"
        quote = float(tick.bid if is_buy else tick.ask)
        point = float(getattr(info, "point", 0) or 0)
        min_stop_distance = (
            float(getattr(info, "trade_stops_level", 0) or 0) * point
        )
        min_change = max(point, atr * 0.02)
        tp1_values = self.state.get("tp") or []
        tp1 = float(tp1_values[0]) if tp1_values and tp1_values[0] is not None else None
        errors = []
        changed = False

        # Keep the best favorable executable quote since TP1. The trail must
        # never follow a retracement back toward the floor.
        try:
            previous_extreme = float(self.state.get("cruise_extreme") or quote)
        except (TypeError, ValueError):
            previous_extreme = quote
        extreme = max(previous_extreme, quote) if is_buy else min(previous_extreme, quote)
        if extreme != self.state.get("cruise_extreme"):
            self.state["cruise_extreme"] = extreme
            changed = True

        for order in managed_orders:
            level = int(order.get("tp_level", 0))
            position = positions[int(order["ticket"])]
            floor = self._protection_floor(
                level, float(position.price_open), tp1, stage,
            )
            trail_distance = atr * CRUISE_SL_ATR_MULTIPLIER
            candidate_sl = extreme - trail_distance if is_buy else extreme + trail_distance
            candidate_sl = max(candidate_sl, floor) if is_buy else min(candidate_sl, floor)

            # Keep the requested stop outside the broker's current stop/freeze
            # distance. The one-way ratchet below still prevents loosening it.
            freeze_distance = float(
                getattr(info, "trade_freeze_level", 0) or 0
            ) * point
            allowed_distance = max(min_stop_distance, freeze_distance, point)
            candidate_sl = (
                min(candidate_sl, quote - allowed_distance) if is_buy
                else max(candidate_sl, quote + allowed_distance)
            )

            old_sl = float(position.sl or 0)
            candidate_sl = (
                max(candidate_sl, old_sl) if is_buy and old_sl > 0
                else min(candidate_sl, old_sl) if not is_buy and old_sl > 0
                else candidate_sl
            )
            improvement = candidate_sl - old_sl if is_buy else old_sl - candidate_sl
            sl_changed = old_sl <= 0 or improvement >= min_change
            is_open_tp3 = level == 3 and bool(self.state.get("tp3_open"))
            current_tp = float(position.tp or 0)
            candidate_tp = current_tp
            tp_changed = False
            if is_open_tp3 and stage >= 2:
                mobile_tp = (
                    quote + atr * CRUISE_TP_ATR_MULTIPLIER
                    if is_buy else quote - atr * CRUISE_TP_ATR_MULTIPLIER
                )
                candidate_tp = (
                    max(current_tp, mobile_tp) if is_buy and current_tp > 0
                    else min(current_tp, mobile_tp) if not is_buy and current_tp > 0
                    else mobile_tp
                )
                tp_changed = current_tp <= 0 or abs(candidate_tp - current_tp) >= min_change

            if not sl_changed and not tp_changed:
                continue
            if (is_buy and quote - candidate_sl < allowed_distance) or (
                    not is_buy and candidate_sl - quote < allowed_distance):
                errors.append(
                    f"TP{level}: el SL está demasiado cerca para la distancia mínima de MT5."
                )
                continue

            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": symbol,
                "position": int(position.ticket),
                "sl": round(candidate_sl, int(info.digits)),
                "tp": round(candidate_tp, int(info.digits)) if candidate_tp > 0 else 0,
                "magic": TELEGRAM_MAGIC,
            }
            result = mt5.order_send(request)
            if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
                detail = str(mt5.last_error()) if result is None else f"{result.retcode}: {result.comment}"
                errors.append(f"TP{level}: no se pudo actualizar el crucero ({detail}).")
                continue

            order["sl"] = candidate_sl
            order["stop_kind"] = "CRUISE_TP1" if level == 3 else "CRUISE_BE"
            if is_open_tp3 and stage >= 2:
                order["tp"] = candidate_tp
            changed = True

        if changed:
            self._save()
        return " · ".join(errors) if errors else None

    def _sync_market_targets_locked(self) -> str | None:
        if not self.state.get("active"):
            return None
        symbol = str(self.state["symbol"])
        stage = int(self.state.get("stage", 0))
        results = []
        for level in range(stage + 1, 4):
            order = next((item for item in self.state.get("orders", [])
                          if int(item.get("tp_level", 0)) == level), None)
            if order is None:
                break
            reason = self._exit_reason(int(order.get("position_id", order["ticket"])))
            if reason == "TP":
                results.append(self._apply_tp_locked(level, market_closed=True))
                if not self.state.get("active"):
                    break
                continue
            break

        if self.state.get("active"):
            orders = self.state.get("orders", [])
            sl_tickets = [int(item["ticket"]) for item in orders
                          if self._exit_reason(int(item.get("position_id", item["ticket"]))) == "SL"]
            if sl_tickets:
                still_open = self._positions(symbol)
                notified_tickets = {
                    int(ticket) for ticket in self.state.get("notified_sl_tickets", [])
                }
                new_sl_tickets = [ticket for ticket in sl_tickets if ticket not in notified_tickets]
                notify_sl = bool(new_sl_tickets)
                if notify_sl:
                    triggered_orders = [item for item in orders if int(item["ticket"]) in new_sl_tickets]
                    stop_kinds = [item.get("stop_kind") or "SL" for item in triggered_orders]
                    self.state["sl_seen"] = True
                    self.state["notified_sl_tickets"] = sorted(notified_tickets | set(new_sl_tickets))
                    self._save()
                    event = {
                        "type": "sl_hit",
                        "side": self.state.get("side"),
                        "symbol": symbol,
                        "chat_id": self.state.get("chat_id"),
                        "message_id": self.state.get("message_id"),
                        "tickets": new_sl_tickets,
                        "remaining": [int(position.ticket) for position in still_open],
                        "stop_kinds": stop_kinds,
                        "closed_levels": [
                            int(item.get("tp_level", 0)) for item in triggered_orders
                        ],
                        "stage": int(self.state.get("stage", 0)),
                    }
                    order_by_ticket = {
                        int(item["ticket"]): int(item.get("position_id", item["ticket"]))
                        for item in orders
                    }
                    for order, stop_kind in zip(triggered_orders, stop_kinds):
                        order["exit_kind"] = str(stop_kind).upper()
                    event["close_summary"] = (
                        self._exit_summary(orders) if not still_open
                        else self._exit_summary(triggered_orders)
                    )
                    self._save()
                    closed_position_ids = [
                        order_by_ticket[ticket] for ticket in sl_tickets
                        if ticket in order_by_ticket
                    ]
                    self._attach_profit_details(
                        event, closed_position_ids, sequence_closed=not still_open,
                    )
                    self._notify(event)
                if not still_open:
                    if not notify_sl:
                        event = {
                            "type": "trade_closed_unknown",
                            "chat_id": self.state.get("chat_id"),
                            "message_id": self.state.get("message_id"),
                            "after_sl": True,
                            # The earlier partial stop event already notified the
                            # user (for example, TP3 closed at breakeven). Keep
                            # this final event for history/balance only.
                            "notify_user": False,
                            "stage": int(self.state.get("stage", 0)),
                        }
                        for order in orders:
                            if not order.get("exit_kind"):
                                order["exit_kind"] = str(order.get("stop_kind") or "SL").upper()
                        breakeven_stage = self._final_breakeven_stage()
                        event["breakeven_final"] = bool(breakeven_stage)
                        event["stage"] = int(self.state.get("stage", 0))
                        event["close_summary"] = self._exit_summary(orders)
                        self._save()
                        all_position_ids = [
                            int(item.get("position_id", item["ticket"]))
                            for item in orders
                        ]
                        self._attach_profit_details(
                            event, all_position_ids, sequence_closed=True,
                        )
                        self._notify(event)
                    self.state = {"active": False, "last_result": "SL ejecutado por MT5"}
                    self._save()
                    results.append(
                        f"{self._exit_summary(orders)} · no quedan órdenes abiertas."
                    )
                elif notify_sl:
                    results.append(
                        f"{self._exit_summary(triggered_orders)} · "
                        "revisa las órdenes restantes."
                    )
        return " · ".join(results) if results else None

    def poll_market_tps(self, allow_pending_entry: bool = True) -> str | None:
        with self.lock:
            results = []
            for group_id, state in list(self._states.items()):
                if not state.get("active") and not state.get("pending"):
                    continue
                selected_group = None if group_id == "__default__" else int(group_id)
                with self._using_group(selected_group):
                    if self.state.get("delete_requested") is not None:
                        result = self.close_deleted_signal(
                            int(self.state["delete_requested"]),
                            self.state.get("chat_id"),
                            str(self.state.get("delete_cause") or "Señal Eliminada"),
                        )
                    elif self.state.get("deletion_grace"):
                        grace = self.state["deletion_grace"]
                        if time.time() - float(grace.get("deleted_at", 0)) >= 60:
                            result = self.close_deleted_signal(
                                int(grace["message_id"]),
                                self.state.get("chat_id"),
                                "Señal Eliminada",
                            )
                        else:
                            result = self._poll_market_tps_for_group(allow_pending_entry)
                    else:
                        result = self._poll_market_tps_for_group(allow_pending_entry)
                if result:
                    results.append(f"Grupo {group_id}: {result}")
            return " | ".join(results) if results else None

    def _poll_market_tps_for_group(self, allow_pending_entry: bool = True) -> str | None:
        with self.lock:
            if self.state.get("pending"):
                if not allow_pending_entry:
                    return None
                try:
                    if self.state.get("pending_native"):
                        return self._reconcile_native_pending_locked()
                    pending = self.state
                    return self._queue_entry(
                        pending["pending_signal"], float(pending["pending_volume"]),
                        str(pending["pending_symbol"]), int(pending["message_id"]),
                        int(pending["chat_id"]), "outside_band",
                        float(pending.get("pending_quote", 0)),
                    )
                except Exception as exc:
                    return f"ENTRADA PROGRAMADA · no pude comprobar/abrir en MT5: {exc}"
            if not self.state.get("active"):
                return None
            try:
                self._demo(str(self.state["symbol"]))
                return self._refresh_active_sequence_locked()
            except Exception as exc:
                return f"No pude comprobar los TP en MT5: {exc}"

    def _reconcile_native_pending_locked(self) -> str | None:
        """Promote filled server-side entries to the normal position manager."""
        symbol = str(self.state.get("pending_symbol", ""))
        self._demo(symbol)
        pending_left = []
        added = []
        live_positions = tuple(mt5.positions_get(symbol=symbol) or ())
        for pending in self.state.get("pending_orders", []):
            ticket = int(pending.get("ticket", 0) or 0)
            live_order = mt5.orders_get(ticket=ticket) if ticket else None
            if live_order:
                pending_left.append(pending)
            comment = str(pending.get("comment", ""))
            position = next((p for p in live_positions
                             if int(getattr(p, "magic", 0)) == TELEGRAM_MAGIC
                             and str(getattr(p, "comment", "")).startswith(comment)), None)
            position_id = 0
            if position is not None:
                position_id = int(getattr(position, "identifier", position.ticket))
                position_ticket = int(position.ticket)
            elif not live_order:
                history = mt5.history_orders_get(ticket=ticket) if ticket else None
                historical = next((item for item in (history or ())
                                   if int(getattr(item, "position_id", 0) or 0) > 0), None)
                if historical is None:
                    continue
                position_id = int(historical.position_id)
                position_ticket = position_id
            else:
                continue
            if position_ticket not in {int(item.get("ticket", 0)) for item in self.state.get("orders", [])}:
                order_state = {
                    "ticket": position_ticket,
                    "position_id": position_id,
                    "tp_level": int(pending["tp_level"]),
                    "tp": pending.get("tp"), "sl": pending.get("sl"),
                    "stop_kind": "SL", "entry_price": float(position.price_open) if position is not None else float(pending.get("price", 0)),
                    "volume": float(position.volume) if position is not None else float(self.state.get("pending_volume", 0)),
                    "comment": comment,
                }
                if position is None:
                    order_state["entry_price"] = float(pending.get("price", 0))
                self.state.setdefault("orders", []).append(order_state)
                if position is not None:
                    self.state.setdefault("tickets", []).append(position_ticket)
                added.append(int(pending["tp_level"]))

        self.state["pending_orders"] = pending_left
        self.state["pending"] = bool(pending_left)
        self.state["active"] = bool(self.state.get("tickets") or self.state.get("orders"))
        if not self.state["pending"] and not self.state["active"]:
            self.state = {
                "active": False, "pending": False,
                "last_result": "Las órdenes pendientes dejaron de estar activas en MT5.",
            }
            self._save()
            return "ENTRADA PROGRAMADA · MT5 ya no muestra órdenes pendientes ni posiciones abiertas."
        tracked_orders = self.state.get("orders", [])
        expected_order_count = int(self.state.get("order_count", 3))
        if len(tracked_orders) == expected_order_count and not self.state.get("pending_activation_notified"):
            signal = self.state.get("pending_signal") or {}
            fallback_sl = bool(signal.get("fallback_sl"))
            expected = self.expected_outcomes(self.state)
            self._notify({
                "type": "opened", "side": self.state.get("pending_side"),
                "symbol": symbol, "volume": float(self.state.get("pending_volume", 0)),
                "stop": None if fallback_sl else signal.get("sl"),
                "stops": [item.get("sl") for item in tracked_orders],
                "fallback_sl": fallback_sl,
                "original_stop": signal.get("sl") if fallback_sl else None,
                "sl_distance": FALLBACK_SL_DISTANCE if fallback_sl else None,
                "targets": signal.get("tp"),
                "tickets": [int(item["ticket"]) for item in tracked_orders],
                "total_orders": expected_order_count, **expected,
                "currency": str(self.state.get("currency") or ""),
                "chat_id": self.state.get("chat_id"),
                "message_id": self.state.get("message_id"),
                "pending_activation": True,
            })
            self.state["pending_activation_notified"] = True
        self._save()
        if self.state.get("active"):
            result = self._refresh_active_sequence_locked()
            if added:
                found = ", ".join(f"TP{level}" for level in added)
                return f"ENTRADA ACTIVADA EN MT5 · {found}" + (f" · {result}" if result else "")
            return result
        return None

    def process_tp(self, level: int, chat_id: int | None = None) -> str:
        with self.lock, self._using_group(chat_id):
            return self._process_tp_for_group(level, chat_id)

    def _process_tp_for_group(self, level: int, chat_id: int | None = None) -> str:
        if level not in (1, 2, 3):
            return "AVISO TP ignorado · nivel no reconocido."
        with self.lock:
            if not self.state.get("active"):
                return f"TP{level} recibido · no hay una secuencia activa de OroTelegram."
            if chat_id is not None and int(self.state.get("chat_id", chat_id)) != int(chat_id):
                return "TP ignorado · el aviso proviene de un grupo distinto al de la señal activa."
            try:
                self._demo(str(self.state["symbol"]))
            except Exception as exc:
                return f"TP{level} recibido, pero MT5 no está disponible: {exc}"
            market_result = self._sync_market_targets_locked()
            if not self.state.get("active"):
                return market_result or f"TP{level} recibido · secuencia ya finalizada."
            if not getattr(self, "sticker_mode_enabled", True):
                ignored = f"TP{level} sticker ignorado · esperando el TP de precio en MT5."
                return f"{market_result} · {ignored}" if market_result else ignored
            stage = int(self.state.get("stage", 0))
            if level <= stage:
                duplicate = f"TP{level} duplicado · ya se había procesado."
                return f"{market_result} · {duplicate}" if market_result else duplicate
            if level != stage + 1:
                msg = f"TP{level} fuera de orden · espero TP{stage + 1}; no cerré otra orden."
                return f"{market_result} · {msg}" if market_result else msg
            try:
                sticker_result = self._apply_tp_locked(level, market_closed=False)
            except Exception as exc:
                self._save()
                sticker_result = f"TP{level} · ERROR MT5: {exc}"
            return f"{market_result} · {sticker_result}" if market_result else sticker_result
