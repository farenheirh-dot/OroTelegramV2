"""Parsing and price rules for the Visionarios signal format.

This module is intentionally separate from the legacy OroTelegram parser so
the specialized entry/re-entry strategy can be enabled for selected sources
without changing the behavior of other groups.
"""

from __future__ import annotations

import re
import json
import hashlib
import math
import os
from pathlib import Path
import threading
import time
import unicodedata
from datetime import datetime

from diagnostics import log_event

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None


VISIONARIOS_GROUP_NAMES = ("VISIONARIOS VIP", "PRUEBA ALERTAS")
PIPS_PER_PRICE_UNIT = 10.0
REENTRY_TP_PIPS = 100.0
CRUISE_TP_BUFFER_PIPS = 10.0
CRUISE_NO_TP_TRIGGER_PIPS = 100.0
CRUISE_CLOSE_NOTICE_INTERVAL_SECONDS = 30.0
CRUISE_SETTINGS_FILE = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2" / "visionarios_settings.json"
DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS = 9.0
PROGRAMMED_ENTRY_THRESHOLD_PIPS = 15.0
DEFAULT_PENDING_EXPIRATION_PIPS = 40.0
MAX_PENDING_EXPIRATION_PIPS = 1000.0
PENDING_EXPIRATION_EXIT_REASON = "expired_favorable_pips"
INVALID_PRICE_RETCODE = 10015
INVALID_PRICE_RETRY_SECONDS = 10


def normalize_group_name(name: str | None) -> str:
    value = unicodedata.normalize("NFKC", str(name or "")).upper()
    return " ".join(value.split())


def uses_visionarios_strategy(group_name: str | None) -> bool:
    normalized = normalize_group_name(group_name)
    return any(name in normalized for name in VISIONARIOS_GROUP_NAMES)


def _number(value: str) -> float:
    return float(value.replace(",", "."))


def _field(text: str, labels: str) -> float | None:
    match = re.search(
        rf"(?<![A-Z0-9])(?:{labels})\s*[:=]?\s*(\d{{3,5}}(?:[.,]\d+)?)",
        text,
        flags=re.IGNORECASE,
    )
    return _number(match.group(1)) if match else None


def parse_visionarios_signal(text: str) -> dict | None:
    """Parse one complete Visionarios setup; pre-alerts and incomplete text return None."""
    normalized = unicodedata.normalize("NFKC", text or "").upper()
    if re.search(r"\b(?:SEÑAL\s+LISTA|RONDA)\b", normalized):
        return None

    if re.search(r"\b(?:COMPRA|COMPRAR|BUY)\b", normalized):
        direction = "BUY"
    elif re.search(r"\b(?:VENTA|VENDER|SELL)\b", normalized):
        direction = "SELL"
    else:
        return None
    if not re.search(r"\bXAUUSD\b", normalized):
        return None

    # Distinguish each leg by its local heading, because each has its own SL.
    reentry_match = re.search(r"\bREENTRADA\b", normalized)
    entry_start = re.search(r"\b(?:ENTRADA|ENTRY)\b", normalized)
    if not entry_start:
        return None
    if reentry_match and reentry_match.start() < entry_start.start():
        entry_start = re.search(r"\b(?:ENTRADA|ENTRY)\b", normalized[reentry_match.end():])
        if not entry_start:
            return None
        initial_entry_pos = reentry_match.end() + entry_start.start()
    else:
        initial_entry_pos = entry_start.start()

    reentry_match = re.search(r"\bREENTRADA\b", normalized[initial_entry_pos + 1:])
    tp_match = re.search(r"\bTP\s*:\s*([^\n\r]+)", normalized)
    initial_end = reentry_match.start() + initial_entry_pos + 1 if reentry_match else (tp_match.start() if tp_match else len(normalized))
    initial_block = normalized[initial_entry_pos:initial_end]
    reentry_block = normalized[reentry_match.start() + initial_entry_pos + 1:tp_match.start() if tp_match and tp_match.start() > reentry_match.start() + initial_entry_pos + 1 else len(normalized)] if reentry_match else ""

    entry = _field(initial_block, r"ENTRADA|ENTRY")
    entry_sl = _field(initial_block, r"SL|STOP\s*LOSS")
    reentry = _field(reentry_block, r"REENTRADA|ENTRADA|ENTRY")
    # Reentry levels may be written on the heading line ("Reentrada: 3679").
    if reentry is None and reentry_match:
        reentry = _field(normalized[reentry_match.start():], r"REENTRADA")
    reentry_sl = _field(reentry_block, r"SL|STOP\s*LOSS")
    if entry is None or entry_sl is None:
        return None

    targets: list[float] = []
    if tp_match:
        targets = [_number(token) for token in re.findall(r"\d{3,5}(?:[.,]\d+)?", tp_match.group(1))]
    if not targets:
        targets = [_number(m.group(1)) for m in re.finditer(
            r"\bTP\s*\d*\s*[:=]?\s*(\d{3,5}(?:[.,]\d+)?)", normalized
        )]
    targets = targets[:3]

    return {
        "strategy": "visionarios",
        "direction": direction,
        "entry": entry,
        "entry_sl": entry_sl,
        "entry_be_published": _field(initial_block, r"BE|BREAKEVEN"),
        "reentry": reentry,
        "reentry_sl": reentry_sl,
        "reentry_be_published": _field(reentry_block, r"BE|BREAKEVEN"),
        "tp": targets,
        "ready": reentry is not None and reentry_sl is not None and bool(targets),
    }


def parse_target_update(text: str) -> list[float]:
    normalized = unicodedata.normalize("NFKC", text or "").upper().replace(",", ".")
    values = [_number(m.group(1)) for m in re.finditer(
        r"\bTP\s*\d*\s*[:=]?\s*(\d{3,5}(?:\.\d+)?)", normalized
    )]
    if not values:
        match = re.search(r"\bTP\s*:\s*([^\n\r]+)", normalized)
        if match:
            values = [_number(token) for token in re.findall(r"\d{3,5}(?:\.\d+)?", match.group(1))]
    return values[:3]


def price_delta_for_pips(pips: float) -> float:
    return float(pips) / PIPS_PER_PRICE_UNIT


def entry_action(
    direction: str, signal_entry: float, quote: float,
    maximum_immediate_pips: float = DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS,
    pending_price_offset_pips: float = 0.0,
    market_threshold_pips: float | None = None,
) -> dict:
    """Return the decided entry action without placing any MT5 order."""
    side = str(direction).upper()
    quote = float(quote)
    signal_entry = float(signal_entry)
    # A quote better than the published entry is accepted immediately.
    # Otherwise count how far price has already moved in the signal direction.
    progressed = quote - signal_entry if side == "BUY" else signal_entry - quote
    if progressed <= 0:
        return {"kind": "market", "reason": "mejor_precio"}
    pips = round(progressed * PIPS_PER_PRICE_UNIT, 8)
    if pips <= float(maximum_immediate_pips):
        return {
            "kind": "market", "reason": "dentro_del_maximo_inmediato",
            "pips": pips,
        }
    if market_threshold_pips is not None and pips <= float(market_threshold_pips):
        return {
            "kind": "market", "reason": "dentro_del_umbral_programado",
            "pips": pips,
        }
    offset = price_delta_for_pips(pending_price_offset_pips)
    return {
        "kind": "limit",
        "price": signal_entry + offset if side == "BUY" else signal_entry - offset,
        "reference_price": signal_entry,
        "reason": "supera_el_maximo_inmediato", "pips": pips,
    }


def pending_expired(
    direction: str, reference_price: float, quote: float,
    expiration_pips: float = DEFAULT_PENDING_EXPIRATION_PIPS,
) -> bool:
    side = str(direction).upper()
    favorable = (float(quote) - float(reference_price)) if side == "BUY" else (float(reference_price) - float(quote))
    return favorable >= price_delta_for_pips(expiration_pips)


def cruise_action_at_100(cruise_enabled: bool, signal_tp_pips: float | None) -> str:
    if cruise_enabled:
        return "cruise"
    if signal_tp_pips is not None and signal_tp_pips >= 100:
        return "signal_tp"
    return "close_at_100"


def validate_signal_levels(signal: dict) -> None:
    """Reject internally contradictory levels before sending any order to MT5."""
    side = str(signal.get("direction") or "").upper()
    entry = float(signal["entry"])
    entry_sl = float(signal["entry_sl"])
    if side not in {"BUY", "SELL"}:
        raise ValueError("La señal no indica BUY o SELL.")
    if (side == "BUY" and entry_sl >= entry) or (side == "SELL" and entry_sl <= entry):
        raise ValueError("El SL de la entrada está del lado incorrecto respecto al precio de entrada.")
    reentry, reentry_sl = signal.get("reentry"), signal.get("reentry_sl")
    if reentry is not None and reentry_sl is not None:
        reentry, reentry_sl = float(reentry), float(reentry_sl)
        if (side == "BUY" and reentry_sl >= reentry) or (side == "SELL" and reentry_sl <= reentry):
            raise ValueError("El SL de la reentrada está del lado incorrecto respecto a su entrada.")
    for target in signal.get("tp") or ():
        target = float(target)
        if (side == "BUY" and target <= entry) or (side == "SELL" and target >= entry):
            raise ValueError(f"El TP {target:g} no está del lado de ganancia para {side}.")


class VisionariosTradeManager:
    """DEMO-only, per-message order manager for Visionarios and test alerts."""

    def __init__(self, executor, notify=None):
        self.executor = executor
        self.notify = notify
        self.lock = threading.RLock()
        self.path = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2" / "visionarios_state.json"
        self.sessions = self._load()
        settings = self._load_settings()
        self.cruise_enabled = settings["cruise_enabled"]
        self.max_immediate_entry_pips = settings["max_immediate_entry_pips"]
        self.pending_expiration_pips = settings["pending_expiration_pips"]

    @staticmethod
    def _load_settings() -> dict:
        try:
            settings = json.loads(CRUISE_SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(settings, dict):
                try:
                    maximum = float(settings.get(
                        "max_immediate_entry_pips",
                        DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS,
                    ))
                    if (not math.isfinite(maximum) or maximum < 0
                            or maximum > 15
                            or abs(maximum * 10 - round(maximum * 10)) > 1e-8):
                        maximum = DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS
                except (TypeError, ValueError):
                    maximum = DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS
                try:
                    expiration = float(settings.get(
                        "pending_expiration_pips",
                        DEFAULT_PENDING_EXPIRATION_PIPS,
                    ))
                    if (not math.isfinite(expiration) or expiration < 0
                            or expiration > MAX_PENDING_EXPIRATION_PIPS
                            or abs(expiration * 10 - round(expiration * 10)) > 1e-8):
                        expiration = DEFAULT_PENDING_EXPIRATION_PIPS
                except (TypeError, ValueError):
                    expiration = DEFAULT_PENDING_EXPIRATION_PIPS
                return {
                    "cruise_enabled": bool(settings.get("cruise_enabled", True)),
                    "max_immediate_entry_pips": round(maximum, 1),
                    "pending_expiration_pips": round(expiration, 1),
                }
        except (OSError, ValueError, TypeError):
            pass
        return {
            "cruise_enabled": True,
            "max_immediate_entry_pips": DEFAULT_MAX_IMMEDIATE_ENTRY_PIPS,
            "pending_expiration_pips": DEFAULT_PENDING_EXPIRATION_PIPS,
        }

    @staticmethod
    def _load_cruise_enabled() -> bool:
        return VisionariosTradeManager._load_settings()["cruise_enabled"]

    def _save_settings(self, **updates) -> None:
        settings = self._load_settings()
        settings["cruise_enabled"] = getattr(
            self, "cruise_enabled", settings["cruise_enabled"],
        )
        settings["max_immediate_entry_pips"] = getattr(
            self, "max_immediate_entry_pips",
            settings["max_immediate_entry_pips"],
        )
        settings["pending_expiration_pips"] = getattr(
            self, "pending_expiration_pips",
            settings["pending_expiration_pips"],
        )
        settings.update(updates)
        CRUISE_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = CRUISE_SETTINGS_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(settings), encoding="utf-8")
        temporary.replace(CRUISE_SETTINGS_FILE)

    def set_cruise_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        with self.lock:
            previous = self.cruise_enabled
            self.cruise_enabled = enabled
            try:
                self._save_settings(cruise_enabled=enabled)
            except OSError:
                self.cruise_enabled = previous
                raise
        return self.cruise_enabled

    def set_max_immediate_entry_pips(self, value) -> float:
        try:
            maximum = float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError) as exc:
            raise ValueError("Ingresa un máximo válido entre 0 y 15 pips.") from exc
        if (not math.isfinite(maximum) or maximum < 0 or maximum > 15
                or abs(maximum * 10 - round(maximum * 10)) > 1e-8):
            raise ValueError(
                "El máximo debe estar entre 0 y 15 pips y usar como máximo un decimal."
            )
        maximum = round(maximum, 1)
        with self.lock:
            previous = self.max_immediate_entry_pips
            self.max_immediate_entry_pips = maximum
            try:
                self._save_settings(max_immediate_entry_pips=maximum)
            except OSError:
                self.max_immediate_entry_pips = previous
                raise
        return maximum

    def set_pending_expiration_pips(self, value) -> float:
        try:
            expiration = float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Ingresa un vencimiento válido entre 0 y 1000 pips."
            ) from exc
        if (not math.isfinite(expiration) or expiration < 0
                or expiration > MAX_PENDING_EXPIRATION_PIPS
                or abs(expiration * 10 - round(expiration * 10)) > 1e-8):
            raise ValueError(
                "El vencimiento debe estar entre 0 y 1000 pips y usar como máximo un decimal."
            )
        expiration = round(expiration, 1)
        with self.lock:
            previous = self.pending_expiration_pips
            self.pending_expiration_pips = expiration
            try:
                self._save_settings(pending_expiration_pips=expiration)
            except OSError:
                self.pending_expiration_pips = previous
                raise
        return expiration

    def _load(self):
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.sessions, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def _key(self, chat_id, entry, side):
        return f"{int(chat_id)}:{str(side).upper()}:{float(entry):.3f}"

    @staticmethod
    def _target_for_leg(session, leg, targets):
        """Choose the closest TP for a one-order sequence, otherwise map by leg."""
        if not targets:
            return None
        if session.get("single_order_mode"):
            is_reentry = (str(leg.get("stage", "")).casefold() == "reentry"
                          or any(item is leg for item in session.get("reentry_orders", ())))
            reference = float(
                leg.get("entry_price") or leg.get("pending_price")
                or (session.get("reentry") if is_reentry
                    else session.get("entry")) or 0
            )
            return min((float(target) for target in targets),
                       key=lambda target: abs(target - reference))
        index = int(leg.get("tp_index", 1)) - 1
        return float(targets[index]) if 0 <= index < len(targets) else None

    def _signal_target(self, session, leg):
        target = leg.get("signal_tp")
        if target is None:
            target = leg.get("tp")
        if target is None:
            target = self._target_for_leg(
                session, leg, session.get("targets") or [],
            )
        return float(target) if target is not None else None

    def _signal_target_pips(self, session, leg):
        target = self._signal_target(session, leg)
        if target is None:
            return None
        stage = str(leg.get("stage", "initial"))
        signal_entry = (
            session.get("reentry") if stage == "reentry"
            else session.get("entry")
        )
        if signal_entry is None:
            return None
        delta = (target - float(signal_entry) if session["side"] == "BUY"
                 else float(signal_entry) - target)
        return delta * PIPS_PER_PRICE_UNIT

    @staticmethod
    def _reentry_tp_price(side, entry, digits):
        distance = REENTRY_TP_PIPS / PIPS_PER_PRICE_UNIT
        target = float(entry) + distance if side == "BUY" else float(entry) - distance
        return round(target, int(digits))

    def _demo(self, symbol, expected_login=None, expected_server=None):
        if mt5 is None:
            raise RuntimeError("Falta MetaTrader5.")
        account = mt5.account_info()
        terminal = mt5.terminal_info()
        if account is None or terminal is None or not terminal.connected:
            if not mt5.initialize():
                raise RuntimeError(f"MT5 no está conectado: {mt5.last_error()}")
            account = mt5.account_info()
            terminal = mt5.terminal_info()
        if account is None or terminal is None or not terminal.connected:
            raise RuntimeError("MT5 no está conectado.")
        if expected_login is not None and int(account.login) != int(expected_login):
            raise RuntimeError(f"MT5 está conectado a la cuenta {account.login}; la secuencia pertenece a {expected_login}.")
        if expected_server and str(account.server) != str(expected_server):
            raise RuntimeError(f"Servidor MT5 distinto al de la secuencia: {account.server}.")
        if account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise RuntimeError("Bloqueado: esta estrategia solo opera en DEMO.")
        hedge_mode = getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", None)
        if hedge_mode is not None and account.margin_mode != hedge_mode:
            raise RuntimeError("La cuenta MT5 debe ser Hedge para separar TP y reentrada.")
        if not account.trade_allowed or not terminal.trade_allowed:
            raise RuntimeError("Trading deshabilitado en MT5.")
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"No existe {symbol} en MT5.")
        if not info.visible and not mt5.symbol_select(symbol, True):
            raise RuntimeError(f"No se pudo activar {symbol}.")
        return account, info

    def _pending_type(self, side, price, quote, info):
        is_buy = side == "BUY"
        market = quote[1] if is_buy else quote[0]
        if is_buy:
            return mt5.ORDER_TYPE_BUY_LIMIT if price <= market else mt5.ORDER_TYPE_BUY_STOP
        return mt5.ORDER_TYPE_SELL_LIMIT if price >= market else mt5.ORDER_TYPE_SELL_STOP

    def _volume_check(self, volume, info):
        step = float(info.volume_step or .01)
        if volume < float(info.volume_min or .01) or volume > float(info.volume_max or 0):
            raise RuntimeError("Lote fuera del rango permitido por MT5.")
        if abs(round(volume / step) * step - volume) > 1e-8:
            raise RuntimeError("El lote no coincide con el paso permitido por MT5.")

    def _send_entry(
        self, session, leg, symbol, volume, pending_price=None,
        pending_expiration_ref=None,
    ):
        account, info = self._demo(symbol, session.get("account_login"), session.get("account_server"))
        self._volume_check(volume, info)
        side = session["side"]
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError("Sin cotización actual.")
        ask_bid = (float(tick.bid), float(tick.ask))
        is_buy = side == "BUY"
        if pending_price is not None and str(leg.get("stage", "initial")) == "initial":
            session["pending_ref"] = float(
                pending_expiration_ref
                if pending_expiration_ref is not None else pending_price
            )
        tag = hashlib.blake2s(
            f"{session['chat_id']}:{session['message_id']}:{leg.get('stage', 'initial')}:{leg['tp_index']}".encode(),
            digest_size=4,
        ).hexdigest().upper()
        comment = f"V2{tag}{leg['tp_index']}"
        leg["comment"] = comment[:31]
        request = {
            "symbol": symbol, "volume": float(volume),
            "magic": 71212417, "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
        }
        if pending_price is None:
            request.update({
                "action": mt5.TRADE_ACTION_DEAL,
                "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
                "price": ask_bid[1] if is_buy else ask_bid[0],
                "deviation": 30,
                "type_filling": self.executor._fill_mode(info),
            })
        else:
            request.update({
                "action": mt5.TRADE_ACTION_PENDING,
                "type": self._pending_type(side, pending_price, ask_bid, info),
                "price": round(float(pending_price), int(info.digits)),
                "type_filling": mt5.ORDER_FILLING_RETURN,
            })
        if not self.cruise_enabled:
            target_pips = self._signal_target_pips(session, leg)
            if target_pips is None or target_pips < 100:
                leg["signal_tp"] = self._signal_target(session, leg)
                leg["tp"] = None
        if leg.get("sl") is not None:
            request["sl"] = round(float(leg["sl"]), int(info.digits))
        if leg.get("tp") is not None:
            request["tp"] = round(float(leg["tp"]), int(info.digits))
        result = mt5.order_send(request)
        log_event(
            "mt5_entry_request", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            side=side, stage=leg.get("stage", "initial"), symbol=symbol,
            pending_price=pending_price, request=request,
            retcode=getattr(result, "retcode", None),
            comment=getattr(result, "comment", None),
            order=getattr(result, "order", None), deal=getattr(result, "deal", None),
            last_error=mt5.last_error() if result is None else None,
        )
        invalid_price_retcode = getattr(
            mt5, "TRADE_RETCODE_INVALID_PRICE", INVALID_PRICE_RETCODE,
        )
        if result is not None and result.retcode == invalid_price_retcode:
            stage = str(leg.get("stage", "initial"))
            reference_value = (
                session.get("reentry") if stage == "reentry"
                else session.get("entry")
            )
            reference = float(reference_value or 0)
            retry_count = int(leg.get("retry_count") or 0) + 1
            retry_at = time.time() + INVALID_PRICE_RETRY_SECONDS
            retry_price = float(pending_price if pending_price is not None else reference)
            leg.update({
                "ticket": 0,
                "pending": True,
                "pending_price": retry_price,
                "pending_expiration_ref": (
                    float(pending_expiration_ref)
                    if pending_expiration_ref is not None
                    else float(pending_price if pending_price is not None else reference)
                ),
                "volume": float(volume),
                "symbol": symbol,
                "account_login": int(account.login),
                "account_server": str(account.server),
                "chat_id": int(session["chat_id"]),
                "group": str(session["group"]),
                "signal_message_id": int(session["message_id"]),
                "opened_at": float(leg.get("opened_at") or time.time()),
                "best": None,
                "be_done": False,
                "cruise": False,
                "exit_reason": None,
                "retry_pending": True,
                "retry_at": retry_at,
                "retry_count": retry_count,
                "retry_last_action": "limit" if pending_price is not None else "market",
                "retry_error": str(getattr(result, "comment", "") or "Invalid price"),
            })
            log_event(
                "mt5_entry_retry_scheduled", chat_id=session.get("chat_id"),
                signal_message_id=session.get("message_id"), group=session.get("group"),
                side=side, stage=stage, symbol=symbol, retry_count=retry_count,
                retry_at=retry_at, retry_after_seconds=INVALID_PRICE_RETRY_SECONDS,
                reference_price=reference, pending_price=pending_price,
                retcode=result.retcode, comment=getattr(result, "comment", None),
            )
            return None
        if result is None or result.retcode not in {mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED}:
            raise RuntimeError(f"MT5 rechazó la orden: {mt5.last_error() if result is None else result.comment}")
        ticket = int(getattr(result, "order", 0) or getattr(result, "deal", 0) or 0)
        if not ticket:
            raise RuntimeError("MT5 aceptó la orden pero no devolvió un ticket.")
        position = None
        if pending_price is None:
            for _ in range(10):
                position = next((p for p in (mt5.positions_get(symbol=symbol) or ())
                                 if int(getattr(p, "magic", 0)) == 71212417
                                 and str(getattr(p, "comment", "")) == comment[:31]), None)
                if position is not None: break
                time.sleep(.05)
            if position is not None:
                ticket = int(position.ticket)
        leg.update({"ticket": ticket, "pending": pending_price is not None,
                    "pending_price": pending_price, "volume": volume,
                    "pending_expiration_ref": (
                        float(pending_expiration_ref)
                        if pending_expiration_ref is not None
                        else pending_price
                    ),
                    "symbol": symbol, "account_login": int(account.login),
                    "account_server": str(account.server), "chat_id": int(session["chat_id"]),
                    "group": str(session["group"]),
                    "signal_message_id": int(session["message_id"]),
                    "opened_at": time.time(), "best": None, "be_done": False,
                    "cruise": False, "exit_reason": None,
                    "retry_pending": False})
        leg.pop("retry_at", None)
        leg.pop("retry_error", None)
        if position is not None:
            leg["position_id"] = int(getattr(position, "identifier", position.ticket))
            leg["entry_price"] = float(position.price_open)
        return ticket

    @staticmethod
    def _make_legs(stage, stop, targets):
        if not targets:
            return [{"stage": stage, "tp_index": 1, "tp": None,
                     "signal_tp": None, "sl": float(stop)}]
        return [{"stage": stage, "tp_index": index + 1,
                 "tp": float(target), "signal_tp": float(target),
                 "sl": float(stop)}
                for index, target in enumerate(targets)]

    def _retry_entry_decision(self, session, leg, quote):
        stage = str(leg.get("stage", "initial"))
        if stage == "reentry":
            return entry_action(
                session["side"], float(session["reentry"]), quote,
                self.max_immediate_entry_pips,
            )
        return entry_action(
            session["side"], float(session["entry"]), quote,
            self.max_immediate_entry_pips,
            pending_price_offset_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
            market_threshold_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
        )

    def _refresh_entry_stage_status(self, session, stage):
        if session.get("race_active"):
            return
        legs = session.get("reentry_orders", []) if stage == "reentry" else session.get("initial", [])
        if any(leg.get("pending") for leg in legs):
            session["status"] = "reentry_pending" if stage == "reentry" else "initial_pending"
        elif any(leg.get("ticket") or leg.get("position_id") for leg in legs):
            session["status"] = "reentry_open" if stage == "reentry" else "initial_open"

    def _retry_pending_entry_leg(self, session, leg, quote, now=None):
        if not leg.get("retry_pending"):
            return None
        now = time.time() if now is None else float(now)
        if now < float(leg.get("retry_at") or 0):
            return None
        stage = str(leg.get("stage", "initial"))
        if stage == "reentry" and session.get("cancel_reentry"):
            self._cancel_order(leg)
            return "cancelled"
        if session.get("status") in {"closed", "cancelled"}:
            self._cancel_order(leg)
            return "cancelled"
        decision = self._retry_entry_decision(session, leg, quote)
        pending_price = decision.get("price") if decision["kind"] == "limit" else None
        try:
            self._send_entry(
                session, leg, session["symbol"],
                float(leg.get("volume") or session["volume"]),
                pending_price,
                pending_expiration_ref=(
                    decision.get("reference_price")
                    if stage == "initial" and pending_price is not None else None
                ),
            )
        except Exception as exc:
            leg.update({
                "pending": False,
                "retry_pending": False,
                "exit_reason": "retry_failed",
                "retry_error": str(exc),
            })
            leg.pop("retry_at", None)
            self._refresh_entry_stage_status(session, stage)
            log_event(
                "mt5_entry_retry_stopped", chat_id=session.get("chat_id"),
                signal_message_id=session.get("message_id"), group=session.get("group"),
                side=session.get("side"), stage=stage, symbol=session.get("symbol"),
                retry_count=int(leg.get("retry_count") or 0), error=str(exc),
            )
            self._emit("visionarios_entry_retry_failed", session, leg, error=str(exc))
            return "failed"
        if leg.get("retry_pending"):
            self._emit(
                "visionarios_entry_retry_pending", session, leg,
                retry_count=int(leg.get("retry_count") or 0),
                retry_at=float(leg.get("retry_at") or 0),
            )
            return "retry"
        self._refresh_entry_stage_status(session, stage)
        self._emit(
            "visionarios_entry_retry_succeeded", session, leg,
            action=decision["kind"], price=pending_price,
        )
        return "placed"

    def _activation_time(self, leg):
        """Best available MT5 entry time for resolving a same-tick race."""
        ticket = int(leg.get("ticket", 0) or 0)
        positions = mt5.positions_get(ticket=ticket) or () if ticket else ()
        if positions:
            position = positions[0]
            value = int(getattr(position, "time_msc", 0) or 0)
            if value:
                return float(value)
            value = int(getattr(position, "time", 0) or 0)
            if value:
                return float(value) * 1000
        ident = int(leg.get("position_id", 0) or ticket)
        if ident:
            deals = mt5.history_deals_get(position=ident) or ()
            entries = [deal for deal in deals
                       if getattr(deal, "entry", None) == getattr(mt5, "DEAL_ENTRY_IN", -1000)]
            if entries:
                value = min(int(getattr(deal, "time_msc", 0) or 0) for deal in entries)
                if value:
                    return float(value)
                return float(min(int(getattr(deal, "time", 0) or 0) for deal in entries)) * 1000
        return float(leg.get("opened_at", time.time())) * 1000

    def _resolve_entry_race(self, session):
        """Keep the first filled stage and discard the other stage's race orders."""
        if not session.get("race_active"):
            return
        for leg in list(session.get("initial", [])) + list(session.get("reentry_orders", [])):
            self._promote_filled(leg, session)
        filled = []
        for role, legs in (("initial", session.get("initial", [])),
                           ("reentry", session.get("reentry_orders", []))):
            for leg in legs:
                if leg.get("position_id") or leg.get("entry_price"):
                    filled.append((self._activation_time(leg), 0 if role == "initial" else 1,
                                   role, leg))
        if not filled:
            return
        _when, _tie, winner, _leg = min(filled, key=lambda item: (item[0], item[1]))
        session["race_active"] = False
        session["race_winner"] = winner
        loser_role = "reentry" if winner == "initial" else "initial"
        loser_list_key = "reentry_orders" if loser_role == "reentry" else "initial"
        losers = list(session.get(loser_list_key, []))
        retained = []
        for leg in losers:
            if leg.get("pending"):
                if self._cancel_order(leg):
                    continue
                retained.append(leg)
                continue
            positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
            if positions:
                if self._close_position_leg(session, leg, "race_lost"):
                    leg["race_close_requested"] = True
                retained.append(leg)
            elif leg.get("position_id") or leg.get("entry_price"):
                retained.append(leg)
        session["race_losers"] = session.get("race_losers", []) + retained
        session[loser_list_key] = []
        if winner == "initial":
            session["status"] = "initial_open"
        else:
            session["status"] = "reentry_open"
            session["initial_discarded"] = True
        self._emit("visionarios_race_resolved", session, _leg, role=winner)

    def _cleanup_race_losers(self, session):
        remaining = []
        for leg in session.get("race_losers", []):
            if leg.get("pending"):
                if not self._cancel_order(leg):
                    remaining.append(leg)
                continue
            positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
            if positions:
                if not leg.get("race_close_requested") and self._close_position_leg(session, leg, "race_lost"):
                    leg["race_close_requested"] = True
                remaining.append(leg)
                continue
            if not leg.get("notified_exit") and (leg.get("position_id") or leg.get("entry_price")):
                details = self._exit_details(leg, session)
                if details:
                    reason = leg.get("exit_reason") or self._history_reason(leg) or "race_lost"
                    leg["exit_reason"] = reason
                    leg["realized_profit"] = float(details.get("profit") or 0)
                    leg["realized_pips"] = float(details.get("pips") or 0)
                    self._emit("visionarios_leg_closed", session, leg,
                               closure_cause="Se activó primero la otra pierna", **details)
                    leg["notified_exit"] = True
        session["race_losers"] = remaining

    def submit(self, chat_id, group_name, message_id, signal, symbol, volume, *, reply_to=None):
        if not uses_visionarios_strategy(group_name):
            return None
        log_event("signal_submit", chat_id=int(chat_id), group=group_name,
                  message_id=int(message_id), reply_to=reply_to, signal=signal,
                  symbol=symbol, volume=volume)
        with self.lock:
            if not signal:
                return "VISIONARIOS · aviso preliminar/incompleto ignorado hasta tener entrada y SL."
            if not signal.get("entry") or not signal.get("entry_sl"):
                return "VISIONARIOS · señal incompleta; esperando entrada y SL."
            validate_signal_levels(signal)
            side = signal["direction"]
            entry = float(signal["entry"])
            for prior in self.sessions.values():
                if (prior["chat_id"] == int(chat_id) and prior["side"] == side
                        and prior.get("delete_pending_at")):
                    prior["delete_pending_at"] = None
                elif (prior["chat_id"] == int(chat_id) and prior.get("delete_pending_at")
                      and time.time() - float(prior["delete_pending_at"]) < 60
                      and prior["side"] != side):
                    if not self._close_session(prior, "Señal Invertida"):
                        return "VISIONARIOS · señal invertida tras borrado, pero MT5 no confirmó el cierre anterior; no abrí la nueva."
            key = self._key(chat_id, entry, side)
            # Same side + same initial entry is a duplicate; do not open it again.
            if key in self.sessions and self.sessions[key].get("status") not in {"closed", "cancelled"}:
                existing = self.sessions[key]
                existing["delete_pending_at"] = None
                if message_id == existing.get("message_id"):
                    log_event(
                        "signal_levels_update_attempt", trigger_message_id=int(message_id),
                        signal_message_id=int(existing.get("message_id", -1)),
                        chat_id=int(chat_id), group=group_name, trigger="same_message_update",
                        old_levels={"entry": existing.get("entry"), "sl": existing.get("entry_sl"),
                                    "reentry": existing.get("reentry"), "reentry_sl": existing.get("reentry_sl"),
                                    "tp": existing.get("targets")},
                        new_levels=signal,
                    )
                    existing["entry_sl"] = float(signal["entry_sl"])
                    existing["entry_be_published"] = signal.get("entry_be_published")
                    existing["reentry"] = signal.get("reentry")
                    existing["reentry_sl"] = signal.get("reentry_sl")
                    existing["reentry_be_published"] = signal.get("reentry_be_published")
                    if signal.get("tp"):
                        existing["targets"] = list(signal["tp"])
                    updates_ok = self._apply_late_targets(existing, existing["targets"])
                    for leg in existing["initial"] + existing["reentry_orders"]:
                        is_initial = any(item is leg for item in existing["initial"])
                        desired_sl = float(existing["entry_sl"] if is_initial
                                           else existing.get("reentry_sl") or existing["entry_sl"])
                        if leg.get("pending"):
                            desired_tp = self._target_for_leg(existing, leg, existing["targets"])
                            old_sl, old_tp = leg.get("sl"), leg.get("tp")
                            leg["sl"], leg["tp"] = desired_sl, desired_tp
                            if not self._modify_pending_prices(
                                leg, existing, float(leg.get("pending_price") or existing["entry"]),
                            ):
                                leg["sl"], leg["tp"] = old_sl, old_tp
                                updates_ok = False
                        elif (leg.get("exit_reason") != "tp"
                              and mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0))):
                            desired_tp = self._target_for_leg(existing, leg, existing["targets"])
                            if not self._modify_leg(
                                leg, existing, sl=desired_sl,
                                tp=desired_tp if desired_tp is not None else 0.0,
                            ):
                                updates_ok = False
                    if not updates_ok:
                        log_event("signal_levels_update_result", chat_id=int(chat_id),
                                  trigger_message_id=int(message_id),
                                  signal_message_id=int(existing.get("message_id", -1)),
                                  success=False, fallback="close_then_reevaluate")
                        if self._close_session(existing, "Niveles actualizados"):
                            self.sessions.pop(key, None)
                            self._save()
                            return self.submit(chat_id, group_name, message_id, signal,
                                               symbol, volume, reply_to=reply_to)
                        self._save()
                        return "VISIONARIOS · MT5 rechazó los niveles editados y no confirmó el cierre; revisa las órdenes."
                    self._save()
                    log_event("signal_levels_update_result", chat_id=int(chat_id),
                              trigger_message_id=int(message_id),
                              signal_message_id=int(existing.get("message_id", -1)),
                              success=True)
                    return "VISIONARIOS · edición aplicada a la secuencia existente."
                else:
                    related = (reply_to is not None and int(reply_to) == int(existing.get("message_id", -1)))
                    incoming_targets = [float(value) for value in (signal.get("tp") or [])]
                    current_targets = [float(value) for value in (existing.get("targets") or [])]
                    levels_changed = (
                        not math.isclose(float(existing.get("entry_sl") or 0),
                                         float(signal["entry_sl"]), abs_tol=1e-8)
                        or existing.get("reentry") != signal.get("reentry")
                        or existing.get("reentry_sl") != signal.get("reentry_sl")
                        or (bool(incoming_targets) and incoming_targets != current_targets)
                    )
                    if related or not existing.get("targets") or levels_changed:
                        log_event(
                            "signal_levels_update_attempt", trigger_message_id=int(message_id),
                            signal_message_id=int(existing.get("message_id", -1)),
                            chat_id=int(chat_id), group=group_name, reply_to=reply_to,
                            trigger="related_or_same_entry_message", related=related,
                            levels_changed=levels_changed,
                            old_levels={"entry": existing.get("entry"), "sl": existing.get("entry_sl"),
                                        "reentry": existing.get("reentry"), "reentry_sl": existing.get("reentry_sl"),
                                        "tp": existing.get("targets")},
                            new_levels=signal,
                        )
                        existing["entry_sl"] = float(signal["entry_sl"])
                        existing["entry_be_published"] = signal.get("entry_be_published")
                        existing["reentry"] = signal.get("reentry")
                        existing["reentry_sl"] = signal.get("reentry_sl")
                        existing["reentry_be_published"] = signal.get("reentry_be_published")
                        updates_ok = True
                        if signal.get("tp"):
                            existing["targets"] = list(signal["tp"])
                            updates_ok = self._apply_late_targets(
                                existing, existing["targets"],
                            ) and updates_ok
                        for leg in existing["initial"] + existing["reentry_orders"]:
                            is_initial = any(item is leg for item in existing["initial"])
                            desired_sl = float(existing["entry_sl"] if is_initial
                                               else existing.get("reentry_sl") or existing["entry_sl"])
                            leg["sl"] = desired_sl
                            if leg.get("pending"):
                                desired_tp = self._target_for_leg(existing, leg, existing["targets"])
                                if signal.get("tp"):
                                    leg["tp"] = desired_tp
                                pending_price = float(leg.get("pending_price") or existing.get("entry"))
                                updates_ok = self._modify_pending_prices(leg, existing, pending_price) and updates_ok
                            elif (leg.get("exit_reason") != "tp"
                                  and mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0))):
                                updates_ok = self._modify_leg(leg, existing, sl=desired_sl) and updates_ok
                        if not updates_ok:
                            log_event("signal_levels_update_result", chat_id=int(chat_id),
                                      trigger_message_id=int(message_id),
                                      signal_message_id=int(existing.get("message_id", -1)),
                                      success=False, fallback="close_then_reevaluate")
                            if self._close_session(existing, "Niveles actualizados"):
                                return self.submit(chat_id, group_name, message_id, signal, symbol, volume, reply_to=reply_to)
                            self._save()
                            return "VISIONARIOS · MT5 rechazó niveles actualizados y no confirmó el cierre; revisa las órdenes."
                        self._save()
                        log_event("signal_levels_update_result", chat_id=int(chat_id),
                                  trigger_message_id=int(message_id),
                                  signal_message_id=int(existing.get("message_id", -1)),
                                  success=True)
                        self._emit("visionarios_targets", existing)
                        return "VISIONARIOS · niveles actualizados en la secuencia activa; no dupliqué la entrada."
                    return "VISIONARIOS · señal duplicada ignorada."
            if not signal.get("tp"):
                targets = []
            else:
                targets = list(signal["tp"])
            _account, _info = self._demo(symbol)
            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                raise RuntimeError("No hay cotización de MT5.")
            quote = float(tick.ask if side == "BUY" else tick.bid)
            decision = entry_action(
                side, entry, quote, self.max_immediate_entry_pips,
                pending_price_offset_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
                market_threshold_pips=PROGRAMMED_ENTRY_THRESHOLD_PIPS,
            )
            has_reentry = signal.get("reentry") is not None and signal.get("reentry_sl") is not None
            reentry_decision = (entry_action(
                side, float(signal["reentry"]), quote,
                self.max_immediate_entry_pips,
            )
                                if has_reentry else None)
            log_event(
                "signal_entry_decision", chat_id=int(chat_id), group=group_name,
                message_id=int(message_id), reply_to=reply_to, side=side,
                symbol=symbol, signal_entry=entry, quote=quote,
                bid=float(tick.bid), ask=float(tick.ask), initial=decision,
                reentry_signal_entry=signal.get("reentry"), reentry=reentry_decision,
            )
            if decision["kind"] == "market":
                winner = "initial"
            elif reentry_decision and reentry_decision["kind"] == "market":
                winner = "reentry"
            else:
                winner = None
            race_active = (winner is None and decision["kind"] == "limit"
                           and reentry_decision is not None
                           and reentry_decision["kind"] == "limit")
            session = {
                "key": key, "chat_id": int(chat_id), "group": str(group_name),
                "message_id": int(message_id), "reply_to": reply_to,
            "side": side, "symbol": symbol, "volume": float(volume),
            "account_login": int(_account.login), "account_server": str(_account.server),
                "entry": entry, "entry_sl": float(signal["entry_sl"]),
                "entry_be_published": signal.get("entry_be_published"),
                "reentry": signal.get("reentry"), "reentry_sl": signal.get("reentry_sl"),
                "reentry_be_published": signal.get("reentry_be_published"),
                "targets": targets,
                "status": ("race_pending" if race_active else
                           "reentry_open" if winner == "reentry" and reentry_decision["kind"] == "market" else
                           "initial_pending" if decision["kind"] == "limit" else "initial_open"),
                "single_order_mode": not bool(targets),
                "initial": [], "reentry_orders": [], "cancel_reentry": False,
                "race_losers": [], "race_active": race_active,
                "race_winner": winner,
                "created_at": time.time(), "pending_ref": decision.get(
                    "reference_price", decision.get("price", entry),
                ),
                "initial_decision": decision,
                "reentry_decision": reentry_decision,
                "initial_discarded": winner == "reentry",
            }
            initial_legs = (self._make_legs("initial", signal["entry_sl"], targets)
                            if winner != "reentry" else [])
            reentry_legs = []
            if (winner == "reentry" or race_active):
                reentry_legs = self._make_legs("reentry", signal["reentry_sl"], targets)
            try:
                self.sessions[key] = session
                self._save()
                if winner == "reentry":
                    for leg in reentry_legs:
                        self._send_entry(session, leg, symbol, float(volume),
                                         reentry_decision.get("price") if reentry_decision["kind"] == "limit" else None)
                        session["reentry_orders"].append(leg)
                        self._save()
                else:
                    for leg in initial_legs:
                        pending_price = (
                            decision.get("price")
                            if decision["kind"] == "limit" else None
                        )
                        self._send_entry(
                            session, leg, symbol, float(volume), pending_price,
                            pending_expiration_ref=(
                                decision.get("reference_price")
                                if pending_price is not None else None
                            ),
                        )
                        session["initial"].append(leg)
                        self._save()
                    if race_active:
                        for leg in reentry_legs:
                            self._send_entry(session, leg, symbol, float(volume),
                                             reentry_decision.get("price"))
                            session["reentry_orders"].append(leg)
                            self._save()
            except Exception:
                if not self._close_session(session, "V2 ROLLBACK"):
                    session["status"] = "initial_open"
                    session["rollback_warning"] = True
                    self._save()
                raise
            self._save()
            self._emit("visionarios_opened", session)
            role = "reentrada" if winner == "reentry" else "entrada inicial"
            retrying = sum(
                bool(leg.get("retry_pending"))
                for leg in session["initial"] + session["reentry_orders"]
            )
            result = (
                f"VISIONARIOS · {side} · {role} · "
                f"{len(initial_legs or reentry_legs)} orden(es) · entrada {entry:g}."
            )
            if retrying:
                result += (
                    f" MT5 respondió Invalid price; reintentaré "
                    f"{retrying} orden(es) cada 10 segundos."
                )
            return result

    def _apply_late_targets(self, session, targets):
        if not targets:
            return True
        success = True
        for leg in session["initial"] + session["reentry_orders"]:
            target = self._target_for_leg(session, leg, targets)
            leg["signal_tp"] = target
            target_pips = self._signal_target_pips(session, leg)
            active_target = (
                target if self.cruise_enabled
                or (target_pips is not None and target_pips >= 100)
                else None
            )
            leg["tp"] = active_target
            if leg.get("pending"):
                continue
            positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
            if not positions:
                continue
            position_tp = float(getattr(positions[0], "tp", 0) or 0)
            if active_target is None:
                if position_tp > 0:
                    success = self._modify_leg(leg, session, tp=0) and success
                continue
            tick = mt5.symbol_info_tick(session["symbol"])
            if tick is None:
                continue
            # If a target was crossed while this order had no TP, close now;
            # MT5 would reject attaching a take-profit behind the live quote.
            quote = float(tick.bid if session["side"] == "BUY" else tick.ask)
            reached = quote >= target if session["side"] == "BUY" else quote <= target
            if reached:
                if not self._close_position_leg(session, leg, "tp"):
                    leg["target_close_pending"] = target
                    success = False
            else:
                success = self._modify_leg(leg, session, tp=target) and success
        return success

    def _close_position_leg(self, session, leg, reason):
        self._demo(session["symbol"], session.get("account_login"), session.get("account_server"))
        positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
        if not positions:
            return True
        pos = positions[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        info = mt5.symbol_info(pos.symbol)
        if tick is None or info is None:
            return False
        is_buy = pos.type == mt5.POSITION_TYPE_BUY
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "position": int(pos.ticket),
            "volume": float(pos.volume),
            "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
            "price": float(tick.bid if is_buy else tick.ask),
            "deviation": 30,
            "magic": 71212417,
            "comment": f"V2 {reason}"[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self.executor._fill_mode(info),
        }
        result = mt5.order_send(request)
        log_event(
            "mt5_position_close_request", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            session_key=session.get("key"), ticket=int(pos.ticket),
            cause=str(reason), close_price=request["price"], volume=request["volume"],
            retcode=getattr(result, "retcode", None),
            comment=getattr(result, "comment", None),
            last_error=mt5.last_error() if result is None else None,
        )
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            return False
        leg["exit_reason"] = reason
        return True

    def _modify_leg(self, leg, session, *, sl=None, tp=None):
        self._demo(session["symbol"], session.get("account_login"), session.get("account_server"))
        ticket = int(leg["ticket"])
        positions = mt5.positions_get(ticket=ticket) or ()
        if not positions:
            return False
        position = positions[0]
        request = {"action": mt5.TRADE_ACTION_SLTP, "symbol": session["symbol"],
                   "position": ticket, "sl": round(float(sl if sl is not None else position.sl), mt5.symbol_info(session["symbol"]).digits),
                   "tp": round(float(tp if tp is not None else position.tp), mt5.symbol_info(session["symbol"]).digits),
                   "magic": 71212417}
        result = mt5.order_send(request)
        log_event(
            "mt5_position_levels_request", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            ticket=ticket, stage=leg.get("stage", "initial"),
            requested_sl=request["sl"], requested_tp=request["tp"],
            previous_sl=float(position.sl or 0), previous_tp=float(position.tp or 0),
            retcode=getattr(result, "retcode", None),
            comment=getattr(result, "comment", None),
            last_error=mt5.last_error() if result is None else None,
        )
        no_changes = getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)
        if result is None or result.retcode not in {
            mt5.TRADE_RETCODE_DONE, no_changes,
        }:
            return False
        if sl is not None: leg["sl"] = float(sl)
        if tp is not None:
            if float(tp) > 0:
                leg["tp"] = float(tp)
                leg["signal_tp"] = float(tp)
            else:
                if leg.get("tp") is not None:
                    leg["signal_tp"] = float(leg["tp"])
                leg["tp"] = None
        return True

    def manual_breakeven(self, chat_id, group_name, *, reply_to=None):
        """Move open positions for one signal to each position's own entry."""
        if not uses_visionarios_strategy(group_name):
            return None
        with self.lock:
            eligible = []
            for session in self.sessions.values():
                if int(session.get("chat_id", 0)) != int(chat_id):
                    continue
                if normalize_group_name(session.get("group")) != normalize_group_name(group_name):
                    continue
                if reply_to is not None and int(session.get("message_id", -1)) != int(reply_to):
                    continue
                live_legs = []
                legs = (session.get("initial", []) + session.get("reentry_orders", [])
                        + session.get("race_losers", []))
                for leg in legs:
                    if leg.get("pending"):
                        continue
                    ticket = int(leg.get("ticket", 0) or 0)
                    positions = mt5.positions_get(ticket=ticket) or () if mt5 and ticket else ()
                    if positions:
                        live_legs.extend((leg, position) for position in positions)
                if live_legs:
                    eligible.append((session, live_legs))

            if not eligible:
                return ("VISIONARIOS · la señal citada no tiene posiciones abiertas; "
                        "no modifiqué otras órdenes." if reply_to is not None else
                        "VISIONARIOS · no hay posiciones abiertas en una señal ejecutada de este grupo.")

            session, live_legs = (eligible[0] if reply_to is not None else
                                  max(eligible, key=lambda item: float(item[0].get("created_at", 0))))
            account, info = self._demo(session["symbol"], session.get("account_login"),
                                       session.get("account_server"))
            point = float(info.point or 0)
            moved = 0
            already = 0
            failed = 0
            for leg, position in live_legs:
                entry = float(position.price_open)
                current_sl = float(position.sl or 0)
                epsilon = point * 0.5
                is_buy = position.type == mt5.POSITION_TYPE_BUY
                protected = (current_sl > 0 and
                             (current_sl >= entry - epsilon if is_buy
                              else current_sl <= entry + epsilon))
                if protected:
                    already += 1
                    continue
                if self._modify_leg(leg, session, sl=entry):
                    moved += 1
                else:
                    failed += 1
            self._save()
            side = session.get("side", "")
            verb = "moví" if moved else "no necesité mover"
            details = [f"{verb} {moved} SL a breakeven ({side})"]
            if already:
                details.append(f"{already} ya estaba(n) en BE o mejor")
            if failed:
                details.append(f"falló el cambio de {failed}; MT5 pudo rechazarlo por sus límites")
            return "VISIONARIOS · " + "; ".join(details) + "."

    def _cancel_order(self, leg):
        if leg.get("retry_pending"):
            leg.update({
                "pending": False,
                "retry_pending": False,
                "exit_reason": "cancelled",
            })
            leg.pop("retry_at", None)
            log_event(
                "mt5_entry_retry_cancelled", chat_id=leg.get("chat_id"),
                signal_message_id=leg.get("signal_message_id"),
                group=leg.get("group"), stage=leg.get("stage"),
                retry_count=int(leg.get("retry_count") or 0),
            )
            return True
        ticket = int(leg.get("ticket", 0) or 0)
        if not ticket or not leg.get("pending"):
            return False
        if leg.get("symbol"):
            self._demo(leg["symbol"], leg.get("account_login"), leg.get("account_server"))
        result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": ticket,
                                 "magic": 71212417})
        log_event(
            "mt5_pending_cancel_request", chat_id=leg.get("chat_id"),
            signal_message_id=leg.get("signal_message_id"), group=leg.get("group"),
            ticket=ticket, symbol=leg.get("symbol"),
            retcode=getattr(result, "retcode", None),
            comment=getattr(result, "comment", None),
            last_error=mt5.last_error() if result is None else None,
        )
        if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
            leg["pending"] = False
            leg["exit_reason"] = "cancelled"
            return True
        return False

    def _active_cancel_candidates(self, chat_id, group_name):
        return [
            session for session in self.sessions.values()
            if int(session.get("chat_id", 0)) == int(chat_id)
            and normalize_group_name(session.get("group")) == normalize_group_name(group_name)
            and session.get("status") not in {"closed", "cancelled"}
        ]

    @staticmethod
    def _session_is_protected(session):
        legs = (
            session.get("initial", [])
            + session.get("reentry_orders", [])
            + session.get("race_losers", [])
        )
        return any(leg.get("be_done") for leg in legs)

    def cancellation_target_message_id(self, chat_id, group_name, *, reply_to=None):
        if not uses_visionarios_strategy(group_name):
            return None
        with self.lock:
            candidates = self._active_cancel_candidates(chat_id, group_name)
            if reply_to is not None:
                candidates = [
                    session for session in candidates
                    if int(session.get("message_id", -1)) == int(reply_to)
                ]
            if len(candidates) != 1:
                return None
            return int(candidates[0].get("message_id", -1))

    def signal_is_protected(self, chat_id, message_id):
        with self.lock:
            for session in self.sessions.values():
                if (
                    int(session.get("chat_id", 0)) == int(chat_id)
                    and int(session.get("message_id", -1)) == int(message_id)
                    and session.get("status") not in {"closed", "cancelled"}
                ):
                    return self._session_is_protected(session)
        return False

    def cancel_text(
        self, chat_id, group_name, text, *, reply_to=None,
        expected_message_id=None, require_expected_message_id=False,
    ):
        if not uses_visionarios_strategy(group_name) or not re.search(r"\b(?:CANCELADA|CANCELEN)\b", unicodedata.normalize("NFKC", text or "").upper()):
            return None
        with self.lock:
            candidates = self._active_cancel_candidates(chat_id, group_name)
            if reply_to is not None:
                candidates = [
                    session for session in candidates
                    if int(session.get("message_id", -1)) == int(reply_to)
                ]
                if not candidates:
                    return "VISIONARIOS · no encontré la señal referida; no cerré ninguna otra operación."
            elif len(candidates) > 1:
                return "VISIONARIOS · cancelación ambigua: responde al mensaje de la señal para identificar cuál cerrar."
            if not candidates:
                return "VISIONARIOS · no encontré una señal activa relacionada para cancelar."
            if require_expected_message_id and expected_message_id is None:
                return "VISIONARIOS · no pude identificar con seguridad la señal; no ejecuté la cancelación."
            if expected_message_id is not None:
                candidates = [
                    session for session in candidates
                    if int(session.get("message_id", -1)) == int(expected_message_id)
                ]
                if not candidates:
                    return "VISIONARIOS · la señal identificada ya no está activa; no cerré otra señal."

            session = candidates[0]
            if self._session_is_protected(session):
                log_event(
                    "expert_cancel_ignored_protected_signal",
                    chat_id=int(chat_id),
                    signal_message_id=int(session.get("message_id", -1)),
                    group=group_name,
                    reply_to=reply_to,
                )
                return "VISIONARIOS · señal protegida en BE; ignoré la cancelación del experto."
            session["cancel_reentry"] = True
            session["expert_cancel_pending"] = True
            if not self._close_session(
                session, "Cancelación del experto", notify_closures=False,
            ):
                self._save()
                self._emit("visionarios_expert_cancel_failed", session)
                return (
                    "VISIONARIOS · MT5 no confirmó todos los cierres o cancelaciones; "
                    "la operación sigue bajo supervisión y volveré a intentarlo."
                )
            self._emit(
                "visionarios_expert_cancelled", session,
                outcome="Cancelación del experto",
            )
            return (
                "VISIONARIOS · cancelación del experto confirmada; cerré las posiciones "
                "y cancelé las órdenes pendientes."
            )

    def _retry_expert_cancellation(self, session):
        if not session.get("expert_cancel_pending"):
            return False
        if self._session_is_protected(session):
            session.pop("expert_cancel_pending", None)
            self._save()
            log_event(
                "expert_cancel_retry_ignored_protected_signal",
                chat_id=session.get("chat_id"),
                signal_message_id=session.get("message_id"),
                group=session.get("group"),
            )
            return True
        session["cancel_reentry"] = True
        if not self._close_session(
            session, "Cancelación del experto", notify_closures=False,
        ):
            return False
        self._emit(
            "visionarios_expert_cancelled", session,
            outcome="Cancelación del experto",
        )
        return True

    def update_targets(self, chat_id, group_name, targets, *, reply_to=None, direction=None):
        if not uses_visionarios_strategy(group_name) or not targets:
            return None
        with self.lock:
            candidates = [s for s in self.sessions.values()
                          if s["chat_id"] == int(chat_id)
                          and s.get("status") not in {"closed", "cancelled"}
                          and (direction is None or s["side"] == direction)]
            if reply_to is not None:
                exact = [s for s in candidates if int(s.get("message_id", 0)) == int(reply_to)]
                if not exact:
                    return "VISIONARIOS · el mensaje respondió a una señal que ya no está activa; no cambié otras órdenes."
                candidates = exact
            if not candidates: return "VISIONARIOS · recibí TP, pero no encontré una señal activa relacionada."
            if reply_to is None and direction is None and len(candidates) > 1:
                return "VISIONARIOS · actualización de TP ambigua; no cambié órdenes para evitar afectar otra señal."
            session = max(candidates, key=lambda s: float(s.get("created_at", 0)))
            session["targets"] = list(targets)
            updates_ok = self._apply_late_targets(session, targets)
            # Pending entries receive the corresponding target while preserving their pending price.
            for leg in session["initial"] + session["reentry_orders"]:
                target = self._target_for_leg(session, leg, targets)
                if leg.get("pending") and target is not None:
                    updates_ok = self._modify_pending_target(leg, session, target) and updates_ok
            self._save()
            if not updates_ok:
                signal = {
                    "direction": session["side"], "entry": session["entry"],
                    "entry_sl": session["entry_sl"], "reentry": session.get("reentry"),
                    "reentry_sl": session.get("reentry_sl"), "tp": list(targets),
                }
                if self._close_session(session, "TP actualizado"):
                    self._save()
                    result = self.submit(
                        session["chat_id"], session["group"], session["message_id"],
                        signal, session["symbol"], session["volume"],
                        reply_to=session.get("reply_to"),
                    )
                    return "VISIONARIOS · MT5 rechazó los TP; cerré la secuencia anterior y reevalué la señal. " + str(result or "")
                return "VISIONARIOS · MT5 rechazó los TP y no confirmó el cierre; revisa las órdenes."
            self._emit("visionarios_targets", session)
            return "VISIONARIOS · TP actualizado en la señal más reciente relacionada."

    def _modify_pending_target(self, leg, session, target):
        self._demo(session["symbol"], session.get("account_login"), session.get("account_server"))
        if leg.get("retry_pending"):
            leg["tp"] = float(target)
            return True
        self._promote_filled(leg, session)
        if not leg.get("pending"):
            return self._modify_leg(leg, session, tp=float(target))
        ticket = int(leg.get("ticket", 0) or 0)
        orders = mt5.orders_get(ticket=ticket) or ()
        if not orders: return False
        order = orders[0]
        result = mt5.order_send({"action": mt5.TRADE_ACTION_MODIFY, "order": ticket,
                                 "price": float(order.price_open), "sl": float(order.sl or leg["sl"]),
                                 "tp": float(target), "type_time": mt5.ORDER_TIME_GTC,
                                 "expiration": 0})
        no_changes = getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)
        if result is None or result.retcode not in {
            mt5.TRADE_RETCODE_DONE, no_changes,
        }: return False
        leg["tp"] = target
        return True

    def delete_message(self, chat_id, message_id):
        with self.lock:
            for session in self.sessions.values():
                if session["chat_id"] == int(chat_id) and int(session.get("message_id", -1)) == int(message_id):
                    session["delete_pending_at"] = time.time()
            self._save()

    def edit_message(self, chat_id, group_name, message_id, signal, symbol, volume):
        with self.lock:
            return self._edit_message_locked(
                chat_id, group_name, message_id, signal, symbol, volume,
            )

    def handle_incomplete_edit(self, chat_id, group_name, message_id, direction):
        """Close an active sequence if its edited post clearly reverses direction."""
        if not uses_visionarios_strategy(group_name) or direction not in {"BUY", "SELL"}:
            return None
        with self.lock:
            old = next((session for session in self.sessions.values()
                        if session["chat_id"] == int(chat_id)
                        and int(session.get("message_id", -1)) == int(message_id)
                        and session.get("status") not in {"closed", "cancelled"}), None)
            if old is None or old["side"] == direction:
                return None
            if self._close_session(old, "Señal Invertida"):
                return ("VISIONARIOS · edición en sentido contrario; cerré la secuencia anterior. "
                        "El texto editado no contiene entrada y SL completos, así que no abrí otra.")
            return ("VISIONARIOS · detecté una inversión, pero MT5 no confirmó el cierre; "
                    "no abrí otra dirección. Revisa las posiciones.")

    def _edit_message_locked(self, chat_id, group_name, message_id, signal, symbol, volume):
        if not uses_visionarios_strategy(group_name): return None
        old = next((s for s in self.sessions.values() if s["chat_id"] == int(chat_id)
                    and int(s.get("message_id", -1)) == int(message_id)
                    and s.get("status") not in {"closed", "cancelled"}), None)
        if old is None or signal is None: return None
        log_event(
            "signal_levels_update_attempt", trigger_message_id=int(message_id),
            signal_message_id=int(old.get("message_id", -1)), chat_id=int(chat_id),
            group=group_name, trigger="telegram_edit", new_levels=signal,
            old_levels={"entry": old.get("entry"), "sl": old.get("entry_sl"),
                        "reentry": old.get("reentry"), "reentry_sl": old.get("reentry_sl"),
                        "tp": old.get("targets")},
        )
        validate_signal_levels(signal)
        if old["side"] != signal["direction"]:
            if not self._close_session(old, "Señal Invertida"):
                return "VISIONARIOS · inversión detectada, pero MT5 no confirmó el cierre anterior; no abrí la nueva dirección."
            return self.submit(chat_id, group_name, message_id, signal, symbol, volume)
        old["delete_pending_at"] = None
        old_key = old["key"]
        new_entry = float(signal["entry"])
        old["entry"] = new_entry
        old["entry_sl"] = float(signal["entry_sl"])
        old["entry_be_published"] = signal.get("entry_be_published")
        old["reentry"] = signal.get("reentry")
        old["reentry_sl"] = signal.get("reentry_sl")
        old["reentry_be_published"] = signal.get("reentry_be_published")
        old["targets"] = list(signal.get("tp") or [])
        new_key = self._key(chat_id, new_entry, old["side"])
        if new_key != old_key and new_key in self.sessions and self.sessions[new_key] is not old:
            return "VISIONARIOS · edición duplicada; ya existe otra secuencia con esos precios."
        self.sessions.pop(old_key, None)
        old["key"] = new_key
        self.sessions[new_key] = old
        update_ok = True
        for leg in old["initial"] + old["reentry_orders"]:
            is_initial = any(item is leg for item in old["initial"])
            desired_sl = float(old["entry_sl"] if is_initial
                               else old.get("reentry_sl") or old["entry_sl"])
            desired_tp = self._target_for_leg(old, leg, old["targets"])
            if leg.get("pending"):
                if not is_initial and (old.get("reentry") is None or old.get("reentry_sl") is None):
                    update_ok = self._cancel_order(leg) and update_ok
                    continue
                leg["sl"], leg["tp"] = desired_sl, desired_tp
                update_ok = self._modify_pending_prices(
                    leg, old, new_entry if is_initial else float(old["reentry"]),
                ) and update_ok
            else:
                positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
                if positions:
                    tick = mt5.symbol_info_tick(old["symbol"])
                    close_quote = float(tick.bid if old["side"] == "BUY" else tick.ask) if tick else None
                    reached = (close_quote is not None and desired_tp is not None and
                               (close_quote >= desired_tp if old["side"] == "BUY" else close_quote <= desired_tp))
                    if reached:
                        update_ok = self._close_position_leg(old, leg, "tp") and update_ok
                    else:
                        update_ok = self._modify_leg(
                            leg, old, sl=desired_sl,
                            tp=desired_tp if desired_tp is not None else 0.0,
                        ) and update_ok
        if not update_ok:
            log_event("signal_levels_update_result", chat_id=int(chat_id),
                      trigger_message_id=int(message_id),
                      signal_message_id=int(old.get("message_id", -1)),
                      success=False, fallback="close_then_reevaluate")
            if self._close_session(old, "Niveles actualizados"):
                self._save()
                retried = self.submit(chat_id, group_name, message_id, signal, symbol, volume)
                return ("VISIONARIOS · MT5 rechazó niveles editados; cerré la secuencia anterior y reevalué la señal. "
                        + str(retried or ""))
            self._save()
            return "VISIONARIOS · MT5 rechazó niveles editados y no confirmó el cierre; revisa las órdenes."
        self._save()
        log_event("signal_levels_update_result", chat_id=int(chat_id),
                  trigger_message_id=int(message_id),
                  signal_message_id=int(old.get("message_id", -1)), success=True)
        self._emit("visionarios_targets", old)
        return "VISIONARIOS · señal editada; actualicé sus niveles sin duplicar la entrada."

    def _modify_pending_prices(self, leg, session, price):
        self._demo(session["symbol"], session.get("account_login"), session.get("account_server"))
        if leg.get("retry_pending"):
            leg["pending_price"] = float(price)
            return True
        self._promote_filled(leg, session)
        if not leg.get("pending"):
            return self._modify_leg(leg, session, sl=float(leg["sl"]),
                                    tp=float(leg["tp"] or 0))
        orders = mt5.orders_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
        if not orders: return False
        order = orders[0]
        target = leg.get("tp")
        result = mt5.order_send({"action": mt5.TRADE_ACTION_MODIFY,
                                 "order": int(leg["ticket"]),
                                 "price": round(float(price), mt5.symbol_info(session["symbol"]).digits),
                                 "sl": float(leg["sl"]), "tp": float(target or 0),
                                 "type_time": mt5.ORDER_TIME_GTC, "expiration": 0})
        log_event(
            "mt5_pending_levels_request", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            ticket=int(leg.get("ticket", 0) or 0), stage=leg.get("stage", "initial"),
            requested_price=round(float(price), mt5.symbol_info(session["symbol"]).digits),
            requested_sl=float(leg["sl"]), requested_tp=float(target or 0),
            retcode=getattr(result, "retcode", None),
            comment=getattr(result, "comment", None),
            last_error=mt5.last_error() if result is None else None,
        )
        no_changes = getattr(mt5, "TRADE_RETCODE_NO_CHANGES", 10025)
        if result is None or result.retcode not in {
            mt5.TRADE_RETCODE_DONE, no_changes,
        }: return False
        leg["pending_price"] = float(price)
        return True

    def invalidate_text(self, chat_id, group_name, text, *, reply_to=None):
        """Close the cited or most recent active sequence after an invalidation notice."""
        if not uses_visionarios_strategy(group_name):
            return None
        normalized = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", str(text or "")))
        normalized = "".join(char for char in normalized if not unicodedata.combining(char)).casefold()
        if not re.search(r"\b(?:invalida|invalidada)\b", normalized):
            return None

        with self.lock:
            candidates = [session for session in self.sessions.values()
                          if int(session.get("chat_id", 0)) == int(chat_id)
                          and normalize_group_name(session.get("group")) == normalize_group_name(group_name)
                          and session.get("status") not in {"closed", "cancelled"}]
            if reply_to is not None:
                candidates = [session for session in candidates
                              if int(session.get("message_id", -1)) == int(reply_to)]
            if not candidates:
                return None
            session = max(candidates, key=lambda item: float(item.get("created_at", 0)))
            if not self._close_session(session, "Señal Invalidada", notify_closures=False):
                self._emit("visionarios_invalidation_failed", session)
                return ("VISIONARIOS · señal invalidada, pero MT5 no confirmó todos los cierres "
                        "o cancelaciones; revisa las órdenes.")
            self._emit("visionarios_invalidated", session)
            return "VISIONARIOS · señal invalidada; cerré las posiciones y cancelé las pendientes."

    def _close_session(self, session, cause, *, notify_closures=True):
        self._demo(session["symbol"], session.get("account_login"), session.get("account_server"))
        log_event(
            "sequence_close_requested", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            session_key=session.get("key"), cause=str(cause),
            status_before=session.get("status"),
            tickets=[int(leg.get("ticket", 0) or 0) for leg in
                     session["initial"] + session["reentry_orders"] + session.get("race_losers", [])],
        )
        success = True
        for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []):
            self._promote_filled(leg, session)
            if leg.get("pending"):
                if not self._cancel_order(leg):
                    success = False
                continue
            positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
            if not positions and leg.get("comment"):
                positions = tuple(
                    p for p in (mt5.positions_get(symbol=session["symbol"]) or ())
                    if str(getattr(p, "comment", "")) == str(leg["comment"])
                    and int(getattr(p, "magic", 0)) == 71212417
                )
            for pos in positions:
                tick = mt5.symbol_info_tick(pos.symbol)
                if tick is None:
                    success = False
                    continue
                is_buy = pos.type == mt5.POSITION_TYPE_BUY
                req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": pos.symbol,
                       "position": int(pos.ticket), "volume": float(pos.volume),
                       "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
                       "price": float(tick.bid if is_buy else tick.ask), "deviation": 30,
                       "magic": 71212417, "comment": str(cause)[:31],
                       "type_time": mt5.ORDER_TIME_GTC,
                       "type_filling": self.executor._fill_mode(mt5.symbol_info(pos.symbol))}
                result = mt5.order_send(req)
                log_event(
                    "mt5_position_close_request", chat_id=session.get("chat_id"),
                    signal_message_id=session.get("message_id"), group=session.get("group"),
                    session_key=session.get("key"), ticket=int(pos.ticket),
                    cause=str(cause), close_price=req["price"], volume=req["volume"],
                    retcode=getattr(result, "retcode", None),
                    comment=getattr(result, "comment", None),
                    last_error=mt5.last_error() if result is None else None,
                )
                if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
                    success = False
        remaining = True
        for _ in range(10):
            remaining = any(
                mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0))
                or (leg.get("pending") and mt5.orders_get(ticket=int(leg.get("ticket", 0) or 0)))
                for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", [])
            )
            if not remaining:
                break
            time.sleep(.05)
        success = success and not remaining
        log_event(
            "sequence_close_result", chat_id=session.get("chat_id"),
            signal_message_id=session.get("message_id"), group=session.get("group"),
            session_key=session.get("key"), cause=str(cause), success=bool(success),
            remaining=bool(remaining),
        )
        if success:
            session["status"] = "cancelled"
            session["final_cause"] = str(cause)
            session["delete_pending_at"] = None
            session.pop("expert_cancel_pending", None)
            for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []):
                if leg.get("pending") or leg.get("notified_exit"):
                    continue
                details = self._exit_details(leg, session)
                if details:
                    leg["realized_profit"] = float(details.get("profit") or 0)
                    leg["realized_pips"] = float(details.get("pips") or 0)
                    leg["closed_at"] = time.time()
                    leg["exit_reason"] = "signal_closed"
                    if notify_closures:
                        self._emit("visionarios_leg_closed", session, leg,
                                   closure_cause=cause, **details)
                    leg["notified_exit"] = True
            self._save()
        return success

    def _history_reason(self, leg):
        ident = int(leg.get("position_id") or leg.get("ticket") or 0)
        deals = mt5.history_deals_get(position=ident) or ()
        exit_entries = {
            getattr(mt5, "DEAL_ENTRY_OUT", -999),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", -998),
        }
        for deal in sorted(deals, key=lambda x: getattr(x, "time_msc", 0), reverse=True):
            if getattr(deal, "entry", None) not in exit_entries:
                continue
            reason = getattr(deal, "reason", None)
            if reason == getattr(mt5, "DEAL_REASON_SL", -998): return "sl"
            if reason == getattr(mt5, "DEAL_REASON_TP", -997): return "tp"
            if reason in {
                getattr(mt5, "DEAL_REASON_CLIENT", object()),
                getattr(mt5, "DEAL_REASON_MOBILE", object()),
                getattr(mt5, "DEAL_REASON_WEB", object()),
            }:
                return "manual"
        return None

    def _exit_details(self, leg, session):
        ident = int(leg.get("position_id") or leg.get("ticket") or 0)
        deals = mt5.history_deals_get(position=ident) or ()
        exits = [d for d in deals if getattr(d, "entry", None) in {
            getattr(mt5, "DEAL_ENTRY_OUT", -1), getattr(mt5, "DEAL_ENTRY_OUT_BY", -2)
        }]
        if not exits: return {}
        profit = math.fsum(
            float(getattr(d, "profit", 0) or 0)
            + float(getattr(d, "commission", 0) or 0)
            + float(getattr(d, "swap", 0) or 0)
            for d in deals
        )
        exit_price = float(getattr(exits[-1], "price", 0) or 0)
        entry_price = float(leg.get("entry_price") or session["entry"])
        delta = (exit_price-entry_price) if session["side"] == "BUY" else (entry_price-exit_price)
        return {"profit": profit, "exit_price": exit_price,
                "entry_price": entry_price, "pips": delta * PIPS_PER_PRICE_UNIT,
                "currency": str((mt5.account_info() or object()).currency) if mt5.account_info() else "USD"}

    def _promote_filled(self, leg, session=None):
        if leg.get("retry_pending") or not leg.get("pending"): return
        ticket = int(leg["ticket"])
        positions = mt5.positions_get() or ()
        order = mt5.orders_get(ticket=ticket)
        if order: return
        pos = next((p for p in positions if int(getattr(p, "magic", 0)) == 71212417 and
                    str(getattr(p, "comment", "")) == str(leg.get("comment", ""))), None)
        if pos:
            leg["pending"] = False
            leg["ticket"] = int(pos.ticket)
            leg["position_id"] = int(getattr(pos, "identifier", pos.ticket))
            leg["entry_price"] = float(pos.price_open)
            if session is not None and not leg.get("notified_fill"):
                leg["notified_fill"] = True
                self._emit("visionarios_pending_filled", session, leg)
        else:
            history_orders = mt5.history_orders_get(ticket=ticket) or ()
            history_order = history_orders[-1] if history_orders else None
            if history_order is not None:
                position_id = int(getattr(history_order, "position_id", 0) or 0)
                if position_id:
                    leg["position_id"] = position_id
                    leg["pending"] = False
                    leg["ticket"] = position_id
                    if not leg.get("entry_price"):
                        leg["entry_price"] = float(leg.get("pending_price") or 0)
                else:
                    leg["pending"] = False
                    leg["exit_reason"] = "cancelled"

    def _initial_is_pending_or_open(self, session):
        """Whether any initial entry leg can still activate or remains open."""
        for initial_leg in session.get("initial", []):
            ticket = int(initial_leg.get("ticket", 0) or 0)
            if initial_leg.get("pending") and ticket and mt5.orders_get(ticket=ticket):
                return True
            if ticket and mt5.positions_get(ticket=ticket):
                return True
        return False

    def _initial_closed_by_sl(self, session):
        initial = session.get("initial", [])
        if not initial or session.get("cancel_reentry") or session.get("initial_be_triggered"):
            return False
        for leg in initial:
            reason = leg.get("exit_reason") or self._history_reason(leg)
            if reason != "sl":
                return False
            realized_pips = leg.get("realized_pips")
            if realized_pips is None:
                details = self._exit_details(leg, session)
                if not details:
                    return None
                realized_pips = float(details.get("pips") or 0)
                leg["realized_pips"] = realized_pips
                leg["realized_profit"] = float(details.get("profit") or 0)
            if float(realized_pips) >= 0:
                return False
        return True

    @staticmethod
    def _sequence_outcome(session, filled_legs):
        if session.get("final_cause"):
            return str(session["final_cause"])

        reasons = {str(leg.get("exit_reason") or "") for leg in filled_legs}
        if reasons == {"tp_100"}:
            return "TP por +100 pips"
        if reasons == {"tp"}:
            return "TP alcanzado"
        if "cruise" in reasons or "cruise_floor" in reasons:
            return "TP por Crucero"
        if any(
            str(leg.get("stage") or "").casefold() == "reentry"
            and leg.get("exit_reason") in {"manual", "closed"}
            and float(leg.get("realized_profit") or 0) > 0
            for leg in filled_legs
        ):
            return "Cierre"
        if "sl" in reasons and all(
            float(leg.get("realized_pips") or 0) >= 0 for leg in filled_legs
        ):
            return "BreakEven"
        if "sl" in reasons:
            return "SL"
        return "Cierre"

    def _retry_cruise_safety_close(self, session, leg):
        reason = leg.get("cruise_force_close_reason")
        if not reason:
            return False
        positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
        if not positions:
            leg["exit_reason"] = reason
            leg.pop("cruise_force_close_reason", None)
            leg.pop("cruise_force_close_notified_at", None)
            self._emit("visionarios_cruise_safety_close_confirmed", session, leg)
            return True
        if not self._close_position_leg(session, leg, reason):
            now = time.time()
            last_notice = float(leg.get("cruise_force_close_notified_at") or 0)
            if now - last_notice >= CRUISE_CLOSE_NOTICE_INTERVAL_SECONDS:
                leg["cruise_force_close_notified_at"] = now
                self._emit("visionarios_cruise_safety_close_retry", session, leg)
        return True

    def _start_cruise(self, session, leg, floor, market):
        if not self._modify_leg(leg, session, sl=floor, tp=0):
            reason = "cruise_protection_failed"
            leg["cruise_force_close_reason"] = reason
            leg["cruise_force_close_notified_at"] = time.time()
            self._emit(
                "visionarios_cruise_protection_rejected", session, leg,
                floor=float(floor), close_pending=True,
            )
            self._retry_cruise_safety_close(session, leg)
            return False
        leg["sl"] = float(floor)
        leg["cruise"] = True
        leg["cruise_floor"] = float(floor)
        leg["cruise_tp_removed"] = True
        leg["best"] = float(market)
        self._emit("visionarios_cruise", session, leg, floor=float(floor))
        return True

    def _manage_leg(self, session, leg, nowquote, atr):
        if leg.get("retry_pending"):
            return
        if leg.get("cruise_force_close_reason"):
            self._retry_cruise_safety_close(session, leg)
            return
        pending_order_price = float(
            leg.get("pending_price", session.get("pending_ref", session["entry"])) or 0
        )
        pending_expiration_ref = float(
            leg.get("pending_expiration_ref", pending_order_price) or 0
        )
        self._promote_filled(leg, session)
        signal_target = self._signal_target(session, leg)
        signal_target_pips = self._signal_target_pips(session, leg)
        if leg.get("pending"):
            active_target = (
                signal_target if self.cruise_enabled
                or (signal_target_pips is not None and signal_target_pips >= 100)
                else None
            )
            current_target = leg.get("tp")
            targets_match = (
                active_target is None and current_target is None
                or active_target is not None and current_target is not None
                and abs(float(active_target) - float(current_target)) < 1e-8
            )
            if not targets_match:
                previous_target = current_target
                leg["signal_tp"] = signal_target
                leg["tp"] = active_target
                if not self._modify_pending_prices(leg, session, pending_order_price):
                    leg["tp"] = previous_target
                    return
            if leg.get("stage") == "reentry":
                if self._initial_is_pending_or_open(session):
                    # Keep the safety reentry waiting while the initial entry is
                    # still pending or open. Its 40-pip expiry starts only after
                    # the initial sequence has actually closed by SL.
                    return
                initial_sl_confirmed = self._initial_closed_by_sl(session)
                if initial_sl_confirmed is None:
                    return
                if not initial_sl_confirmed:
                    # The initial entry ended without an SL, so this reentry is
                    # no longer a valid safety order.
                    if self._cancel_order(leg):
                        session["cancel_reentry"] = True
                        initial_had_execution = any(
                            item.get("position_id") or item.get("entry_price")
                            for item in session.get("initial", [])
                        )
                        if initial_had_execution:
                            self._emit("visionarios_reentry_cancelled", session, leg)
                    return
            quote = nowquote[1] if session["side"] == "BUY" else nowquote[0]
            if pending_expired(
                session["side"], pending_expiration_ref, quote,
                self.pending_expiration_pips,
            ):
                favorable = (
                    (quote-pending_expiration_ref)
                    if session["side"] == "BUY"
                    else (pending_expiration_ref-quote)
                ) * PIPS_PER_PRICE_UNIT
                if self._cancel_order(leg):
                    leg["exit_reason"] = PENDING_EXPIRATION_EXIT_REASON
                    if session.get("race_active"):
                        session["race_active"] = False
                        if leg.get("stage") == "reentry":
                            # The reentry candidate expired; keep tracking the
                            # initial candidate if it is still pending or open.
                            session["cancel_reentry"] = True
                            if session.get("initial"):
                                session["status"] = "initial_open"
                        else:
                            # The initial candidate expired; the reentry may
                            # still win the race and remains supervised.
                            session["initial_discarded"] = True
                            if session.get("reentry_orders"):
                                session["status"] = "reentry_open"
                    self._emit("visionarios_pending_expired", session, leg, pips=favorable)
            return
        ticket = int(leg.get("ticket", 0) or 0)
        positions = mt5.positions_get(ticket=ticket) or ()
        if not positions:
            detected_reason = leg.get("exit_reason") or self._history_reason(leg) or "closed"
            # MT5 reports a trailing-stop execution as DEAL_REASON_SL too.
            # Once cruise is armed, classify that stop as a cruise close.
            if detected_reason == "sl" and leg.get("cruise"):
                detected_reason = "cruise"
            leg["exit_reason"] = detected_reason
            if not leg.get("notified_exit"):
                details = self._exit_details(leg, session)
                if details:
                    leg["realized_profit"] = float(details.get("profit") or 0)
                    leg["realized_pips"] = float(details.get("pips") or 0)
                    leg["closed_at"] = time.time()
                    self._emit("visionarios_leg_closed", session, leg, **details)
                    leg["notified_exit"] = True
            return
        pos = positions[0]
        entry = float(getattr(pos, "price_open", leg.get("entry_price", 0)))
        leg["position_id"] = int(getattr(pos, "identifier", pos.ticket))
        leg["entry_price"] = entry
        is_buy = session["side"] == "BUY"
        quote = nowquote[0] if is_buy else nowquote[1]
        favorable = (quote - entry) if is_buy else (entry - quote)
        pips = favorable * PIPS_PER_PRICE_UNIT
        info = mt5.symbol_info(session["symbol"])
        point = float(info.point or .001)
        is_reentry = str(leg.get("stage", "")).casefold() == "reentry"
        published_be = session.get(
            "reentry_be_published" if is_reentry else "entry_be_published"
        )
        be_triggered = (
            quote >= float(published_be) if is_buy
            else quote <= float(published_be)
        ) if published_be is not None else pips >= 45
        reentry_target_active = (
            is_reentry and not self.cruise_enabled
            and (leg.get("be_done") or pips >= 45)
        )
        if is_reentry and self.cruise_enabled:
            leg.pop("reentry_tp", None)
        management_target = signal_target
        management_target_pips = signal_target_pips
        if reentry_target_active:
            reentry_target = self._reentry_tp_price(
                session["side"], entry, info.digits,
            )
            if leg.get("be_done") and leg.get("reentry_tp") is not None:
                reentry_target = float(leg["reentry_tp"])
            elif leg.get("be_done"):
                leg["reentry_tp"] = reentry_target
                leg["tp"] = reentry_target
            management_target = reentry_target
            management_target_pips = REENTRY_TP_PIPS
        if (leg.get("target_close_pending") is not None
                and self.cruise_enabled):
            signal_target = float(leg.pop("target_close_pending"))
            leg["signal_tp"] = signal_target
            signal_target_pips = self._signal_target_pips(session, leg)
            management_target = signal_target
            management_target_pips = signal_target_pips
        elif (leg.get("target_close_pending") is not None
                and reentry_target_active):
            leg.pop("target_close_pending", None)
        elif (leg.get("target_close_pending") is not None
                and not self.cruise_enabled
                and (management_target_pips is None or management_target_pips < 100)):
            leg.pop("target_close_pending", None)
        if leg.get("target_close_pending") is not None:
            target = float(leg["target_close_pending"])
            target_quote = nowquote[0] if is_buy else nowquote[1]
            if (target_quote >= target if is_buy else target_quote <= target):
                if self._close_position_leg(session, leg, "tp"):
                    leg.pop("target_close_pending", None)
                return
            if self._modify_leg(leg, session, tp=target):
                leg.pop("target_close_pending", None)
        action_at_100 = (
            "signal_tp" if reentry_target_active
            else cruise_action_at_100(self.cruise_enabled, management_target_pips)
        )
        if pips < 100 and management_target is not None and action_at_100 == "signal_tp":
            target_quote = nowquote[0] if is_buy else nowquote[1]
            target_reached = (
                target_quote >= management_target if is_buy
                else target_quote <= management_target
            )
            if target_reached:
                self._close_position_leg(session, leg, "tp")
                return
        current_tp = float(getattr(pos, "tp", 0) or 0)
        cruise_target_reached = False
        if reentry_target_active:
            desired_tp = management_target
        elif self.cruise_enabled and not leg.get("cruise") and signal_target is not None:
            target_quote = nowquote[0] if is_buy else nowquote[1]
            remaining_pips = (
                (float(signal_target) - target_quote) if is_buy
                else (target_quote - float(signal_target))
            ) * PIPS_PER_PRICE_UNIT
            cruise_target_reached = remaining_pips <= 0
            if remaining_pips <= CRUISE_TP_BUFFER_PIPS:
                desired_tp = None
                if not cruise_target_reached and current_tp > 0:
                    if not self._modify_leg(leg, session, tp=0):
                        return
                    leg["cruise_tp_removed"] = True
                    current_tp = 0
                elif not cruise_target_reached:
                    leg["cruise_tp_removed"] = True
            else:
                desired_tp = (
                    None if leg.get("cruise_tp_removed")
                    else float(signal_target)
                )
        elif self.cruise_enabled:
            desired_tp = None
        else:
            desired_tp = (
                signal_target if signal_target_pips is not None
                and signal_target_pips >= 100 else None
            )
        if desired_tp is None:
            tp_changed = current_tp > 0
        else:
            tp_changed = abs(current_tp - float(desired_tp)) > point * 0.5
        if tp_changed and (self.cruise_enabled or pips < 100) and not cruise_target_reached and not (
            is_reentry and pips >= 45 and not leg.get("be_done")
        ):
            if not self._modify_leg(
                leg, session,
                tp=float(desired_tp) if desired_tp is not None else 0,
            ):
                return
            if is_reentry:
                leg["tp"] = float(desired_tp) if desired_tp is not None else None
        if be_triggered and not leg.get("be_done"):
            if leg in session["initial"]:
                session["initial_be_triggered"] = True
                session["cancel_reentry"] = True
                for pending in session["reentry_orders"]:
                    self._cancel_order(pending)
                for pending in session["initial"]:
                    if pending.get("pending"):
                        self._cancel_order(pending)
            stop = entry
            keep_signal_tp = (
                not self.cruise_enabled and signal_target_pips is not None
                and signal_target_pips >= 100
            )
            if reentry_target_active:
                tp_update = management_target
            elif self.cruise_enabled:
                tp_update = None
            elif keep_signal_tp:
                tp_update = None
            elif float(getattr(pos, "tp", 0) or 0) > 0:
                tp_update = 0
            else:
                tp_update = None
            if self._modify_leg(leg, session, sl=stop, tp=tp_update):
                leg["be_done"] = True
                if reentry_target_active:
                    leg["reentry_tp"] = management_target
                    leg["tp"] = management_target
                elif (
                    is_reentry and self.cruise_enabled
                    and leg.get("cruise_tp_removed")
                ):
                    leg["tp"] = None
                self._emit("visionarios_be", session, leg)

        if self.cruise_enabled and not leg.get("cruise"):
            if signal_target is not None and cruise_target_reached:
                self._start_cruise(
                    session, leg, float(signal_target),
                    nowquote[0] if is_buy else nowquote[1],
                )
                if not leg.get("cruise"):
                    return
            elif signal_target is None and pips >= CRUISE_NO_TP_TRIGGER_PIPS:
                floor = (
                    entry + price_delta_for_pips(CRUISE_NO_TP_TRIGGER_PIPS)
                    if is_buy else
                    entry - price_delta_for_pips(CRUISE_NO_TP_TRIGGER_PIPS)
                )
                self._start_cruise(
                    session, leg, float(floor),
                    nowquote[0] if is_buy else nowquote[1],
                )
                if not leg.get("cruise"):
                    return
        elif not self.cruise_enabled and pips >= 100 and (
            reentry_target_active or not leg.get("cruise")
        ):
            if action_at_100 != "cruise":
                if action_at_100 == "signal_tp":
                    target_quote = nowquote[0] if is_buy else nowquote[1]
                    target_reached = (
                        target_quote >= management_target if is_buy
                        else target_quote <= management_target
                    )
                    if target_reached:
                        self._close_position_leg(session, leg, "tp")
                        return
                    current_tp = float(getattr(pos, "tp", 0) or 0)
                    if abs(current_tp - management_target) > point * 0.5:
                        if not self._modify_leg(leg, session, tp=management_target):
                            return
                        if reentry_target_active:
                            leg["tp"] = management_target
                    return
                self._close_position_leg(session, leg, "tp_100")
                return
        if leg.get("cruise"):
            if atr <= 0:
                return
            favorable_quote = nowquote[0] if is_buy else nowquote[1]
            prior = leg.get("best")
            leg["best"] = max(float(prior), favorable_quote) if is_buy and prior is not None else min(float(prior), favorable_quote) if prior is not None else favorable_quote
            floor = float(
                leg.get("cruise_floor")
                or signal_target
                or (
                    entry + price_delta_for_pips(CRUISE_NO_TP_TRIGGER_PIPS)
                    if is_buy else
                    entry - price_delta_for_pips(CRUISE_NO_TP_TRIGGER_PIPS)
                )
            )
            trailing = float(leg["best"]) - atr * 1.5 if is_buy else float(leg["best"]) + atr * 1.5
            candidate = max(floor, trailing) if is_buy else min(floor, trailing)
            position_sl = float(getattr(pos, "sl", 0) or 0)
            stored_sl = float(leg.get("sl") or 0)
            stop_values = [value for value in (position_sl, stored_sl) if value > 0]
            current_sl = (
                max(stop_values) if is_buy and stop_values
                else min(stop_values) if stop_values else 0
            )
            improve = candidate - current_sl if is_buy else current_sl - candidate
            # Keep the server's stop/freeze constraints and never loosen a stop.
            min_dist = max(float(info.trade_stops_level or 0) * point,
                           float(info.trade_freeze_level or 0) * point, point)
            allowable = quote - min_dist if is_buy else quote + min_dist
            # Never weaken the protected cruise floor to satisfy broker distance limits.
            floor_is_valid = allowable >= floor if is_buy else allowable <= floor
            if not floor_is_valid:
                floor_is_protected = (
                    current_sl >= floor - point * 0.5 if is_buy
                    else current_sl > 0 and current_sl <= floor + point * 0.5
                )
                if not floor_is_protected:
                    self._close_position_leg(session, leg, "cruise_floor")
                return
            candidate = min(candidate, allowable) if is_buy else max(candidate, allowable)
            candidate = max(candidate, current_sl) if is_buy else min(candidate, current_sl)
            if improve >= point:
                if self._modify_leg(leg, session, sl=candidate):
                    leg["sl"] = candidate

    def _apply_initial_be(self, session):
        if not session.get("initial_be_triggered"):
            return
        for leg in session["initial"]:
            if leg.get("pending") or leg.get("be_done"):
                continue
            positions = mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) or ()
            if not positions:
                continue
            entry = float(positions[0].price_open)
            stop = entry
            if self._modify_leg(leg, session, sl=stop):
                leg["be_done"] = True
                self._emit("visionarios_be", session, leg)

    def _emit(self, kind, session, leg=None, **extra):
        log_event(
            "trade_state_event", event_type=kind,
            chat_id=session.get("chat_id"), group=session.get("group"),
            signal_message_id=session.get("message_id"),
            session_key=session.get("key"), side=session.get("side"),
            symbol=session.get("symbol"), extra=extra,
            leg={key: (leg or {}).get(key) for key in (
                "ticket", "stage", "tp_index", "pending", "pending_price",
                "entry_price", "sl", "tp", "signal_tp", "reentry_tp", "exit_reason",
                "realized_profit", "realized_pips", "be_done", "cruise",
                "cruise_floor", "cruise_tp_removed", "cruise_force_close_reason",
                "cruise_force_close_notified_at",
            )},
        )
        if self.notify:
            report_legs = [dict(x) for x in session["initial"] + session["reentry_orders"]]
            tick = mt5.symbol_info_tick(session["symbol"]) if mt5 else None
            quote = None if tick is None else (float(tick.bid) if session["side"] == "BUY" else float(tick.ask))
            for item in report_legs:
                entry = float(item.get("entry_price") or item.get("pending_price") or session.get("entry") or 0)
                try:
                    action = mt5.ORDER_TYPE_BUY if session["side"] == "BUY" else mt5.ORDER_TYPE_SELL
                    stage = str(item.get("stage", "initial")).casefold()
                    published_be = session.get("reentry_be_published") if stage == "reentry" else session.get("entry_be_published")
                    managed_be = entry + (0.3 if session["side"] == "BUY" else -0.3)
                    be_price = float(published_be) if published_be is not None else managed_be
                    item["be_price"] = be_price
                    item["be_published"] = published_be is not None
                    item["be_pips"] = ((be_price-entry) if session["side"] == "BUY" else (entry-be_price)) * PIPS_PER_PRICE_UNIT
                    be_value = mt5.order_calc_profit(action, session["symbol"], float(item.get("volume") or session["volume"]), entry, be_price)
                    item["be_profit_est"] = float(be_value) if be_value is not None else None
                    reentry_tp_active = (
                        str(item.get("stage") or "").casefold() == "reentry"
                        and item.get("be_done") and item.get("reentry_tp") is not None
                    )
                    planned_tp = (
                        item.get("reentry_tp") if reentry_tp_active
                        else item.get("signal_tp") or item.get("tp")
                    )
                    if planned_tp is None:
                        planned_tp = self._target_for_leg(session, item, session.get("targets") or [])
                    if item.get("signal_tp") is None:
                        item["signal_tp"] = planned_tp
                    item["tp_active"] = item.get("tp") is not None
                    if planned_tp is not None:
                        value = mt5.order_calc_profit(action, session["symbol"], float(item.get("volume") or session["volume"]), entry, float(planned_tp))
                        item["tp_profit_est"] = float(value) if value is not None else None
                    if item.get("sl") is not None:
                        value = mt5.order_calc_profit(action, session["symbol"], float(item.get("volume") or session["volume"]), entry, float(item["sl"]))
                        item["sl_profit_est"] = float(value) if value is not None else None
                    if quote is not None and not item.get("pending"):
                        pnl = mt5.order_calc_profit(action, session["symbol"], float(item.get("volume") or session["volume"]), entry, quote)
                        item["floating_profit_est"] = float(pnl) if pnl is not None else None
                        item["floating_pips"] = ((quote-entry) if session["side"] == "BUY" else (entry-quote)) * PIPS_PER_PRICE_UNIT
                    item["entry_price"] = entry
                except Exception:
                    pass
            event_leg = next((item for item in report_legs
                              if leg and item.get("comment") == leg.get("comment")),
                             dict(leg or {}))
            event = {"type": kind, "chat_id": session["chat_id"],
                     "message_id": session["message_id"], "side": session["side"],
                     "symbol": session["symbol"], "volume": session["volume"],
                     "entry": session["entry"], "targets": session["targets"],
                     "reentry": session.get("reentry"),
                     "reentry_sl": session.get("reentry_sl"),
                     "entry_sl": session.get("entry_sl"),
                     "entry_be_published": session.get("entry_be_published"),
                     "reentry_be_published": session.get("reentry_be_published"),
                     "group_name": session.get("group"),
                     "legs": report_legs,
                     "race_active": bool(session.get("race_active")),
                     "race_winner": session.get("race_winner"),
                     "activation_role": session.get("race_winner"),
                     "currency": str((mt5.account_info() or object()).currency) if mt5 and mt5.account_info() else "USD",
                     "leg": event_leg, "strategy": "visionarios", **extra}
            if quote is not None:
                event["market_price"] = quote
                event["market_price_basis"] = "Bid" if session["side"] == "BUY" else "Ask"
                info = mt5.symbol_info(session["symbol"])
                if info is not None:
                    event["market_price_digits"] = int(info.digits)
            self.notify(event)

    def _terminal_recovery_role(self, session):
        """Find an MT5 execution that a terminal local session failed to report."""
        if not mt5:
            return None
        stages = (
            ("initial", session.get("initial", [])),
            ("reentry", session.get("reentry_orders", [])),
            ("initial", session.get("race_losers", [])),
        )
        for role, legs in stages:
            for leg in legs:
                ticket = int(leg.get("ticket", 0) or 0)
                if not ticket:
                    continue
                if mt5.positions_get(ticket=ticket):
                    return role
                if leg.get("pending"):
                    if mt5.orders_get(ticket=ticket):
                        return role
                    history_orders = mt5.history_orders_get(ticket=ticket) or ()
                    if any(int(getattr(order, "position_id", 0) or 0) for order in history_orders):
                        return role
                if leg.get("position_id") or leg.get("entry_price"):
                    if leg.get("notified_exit"):
                        return role
                    if self._exit_details(leg, session):
                        return role
        return None

    def live_status(self):
        """Read a compact MT5 snapshot for active signal sequences."""
        with self.lock:
            snapshots = []
            for session in self.sessions.values():
                if session.get("status") in {"closed", "cancelled"}:
                    continue
                try:
                    _account, _symbol_info = self._demo(
                        session["symbol"], session.get("account_login"),
                        session.get("account_server"),
                    )
                    tick = mt5.symbol_info_tick(session["symbol"])
                    info = mt5.symbol_info(session["symbol"])
                    if tick is None or info is None:
                        raise RuntimeError(f"sin cotización disponible para {session['symbol']}")
                    side = str(session.get("side") or "").upper()
                    quote = float(tick.bid if side == "BUY" else tick.ask)
                    action = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
                    legs = []
                    all_legs = (session.get("initial", []) + session.get("reentry_orders", [])
                                + session.get("race_losers", []))
                    for leg in all_legs:
                        if leg.get("retry_pending"):
                            stage = str(leg.get("stage", "initial"))
                            reference = (
                                session.get("reentry") if stage == "reentry"
                                else session.get("entry")
                            )
                            entry = float(leg.get("pending_price") or reference or 0)
                            published_be = (
                                session.get("reentry_be_published")
                                if stage == "reentry"
                                else session.get("entry_be_published")
                            )
                            be_price = float(published_be) if published_be is not None else (
                                entry + (0.3 if side == "BUY" else -0.3)
                            )
                            signal_tp = (
                                leg.get("signal_tp") or leg.get("tp")
                                or self._target_for_leg(
                                    session, leg, session.get("targets") or [],
                                )
                            )
                            legs.append({
                                "ticket": 0,
                                "volume": float(leg.get("volume") or session.get("volume") or 0),
                                "stage": stage,
                                "tp_index": int(leg.get("tp_index") or 1),
                                "state": "pending",
                                "entry": entry,
                                "tp": float(signal_tp) if signal_tp is not None else None,
                                "tp_active": leg.get("tp") is not None,
                                "sl": float(leg["sl"]) if leg.get("sl") is not None else None,
                                "be": be_price,
                                "be_published": published_be is not None,
                                "be_done": bool(leg.get("be_done")),
                                "cruise": bool(leg.get("cruise")),
                                "cruise_floor": (
                                    float(leg["cruise_floor"])
                                    if leg.get("cruise_floor") is not None else None
                                ),
                                "market_price": quote,
                                "digits": int(info.digits),
                                "pips": ((quote-entry) if side == "BUY" else (entry-quote))
                                * PIPS_PER_PRICE_UNIT,
                                "profit": None,
                                "retrying": True,
                                "retry_count": int(leg.get("retry_count") or 0),
                                "retry_at": float(leg.get("retry_at") or 0),
                            })
                            continue
                        ticket = int(leg.get("ticket", 0) or 0)
                        pending = bool(leg.get("pending") and ticket
                                       and (mt5.orders_get(ticket=ticket) or ()))
                        positions = mt5.positions_get(ticket=ticket) or () if ticket else ()
                        position = positions[0] if positions else None
                        if not pending and position is None:
                            continue
                        entry = float(position.price_open if position is not None
                                      else leg.get("pending_price") or session.get("entry") or 0)
                        sl = float(position.sl) if position is not None and position.sl else leg.get("sl")
                        live_tp = float(position.tp) if position is not None and position.tp else None
                        reentry_tp_active = (
                            str(leg.get("stage") or "").casefold() == "reentry"
                            and leg.get("be_done") and leg.get("reentry_tp") is not None
                        )
                        signal_tp = (
                            leg.get("reentry_tp") if reentry_tp_active
                            else leg.get("signal_tp") or live_tp or leg.get("tp")
                        )
                        if signal_tp is None:
                            signal_tp = self._target_for_leg(session, leg, session.get("targets") or [])
                        published_be = (session.get("reentry_be_published")
                                        if str(leg.get("stage", "initial")) == "reentry"
                                        else session.get("entry_be_published"))
                        be_price = float(published_be) if published_be is not None else (
                            entry + (0.3 if side == "BUY" else -0.3)
                        )
                        leg_data = {
                            "ticket": ticket,
                            "volume": float(position.volume if position is not None
                                            else leg.get("volume") or session.get("volume") or 0),
                            "stage": str(leg.get("stage") or "initial"),
                            "tp_index": int(leg.get("tp_index") or 1),
                            "state": "pending" if pending else "open",
                            "entry": entry,
                            "tp": float(signal_tp) if signal_tp is not None else None,
                            "tp_active": live_tp is not None if position is not None else leg.get("tp") is not None,
                            "sl": float(sl) if sl is not None else None,
                            "be": be_price,
                            "be_published": published_be is not None,
                            "be_done": bool(leg.get("be_done")),
                            "cruise": bool(leg.get("cruise")),
                            "cruise_floor": (
                                float(leg["cruise_floor"])
                                if leg.get("cruise_floor") is not None else None
                            ),
                            "market_price": quote,
                            "digits": int(info.digits),
                            "pips": ((quote-entry) if side == "BUY" else (entry-quote)) * PIPS_PER_PRICE_UNIT,
                            "profit": None,
                        }
                        volume = float(position.volume if position is not None
                                       else leg.get("volume") or session.get("volume") or 0)
                        for field, price in (("tp_profit", signal_tp), ("sl_profit", sl),
                                             ("be_profit", be_price)):
                            if price is None:
                                leg_data[field] = None
                                continue
                            try:
                                result = mt5.order_calc_profit(
                                    action, session["symbol"], volume, entry, float(price),
                                )
                                leg_data[field] = float(result) if result is not None else None
                            except Exception:
                                leg_data[field] = None
                        if position is not None:
                            try:
                                result = mt5.order_calc_profit(
                                    action, session["symbol"], float(position.volume), entry, quote,
                                )
                                leg_data["profit"] = float(result) if result is not None else None
                            except Exception:
                                pass
                        else:
                            leg_data["distance_pips"] = ((quote-entry) if side == "BUY" else (entry-quote)) * PIPS_PER_PRICE_UNIT
                        legs.append(leg_data)

                    if not legs:
                        waiting_reentry = bool(session.get("waiting_reentry"))
                        entry = float((session.get("reentry") if waiting_reentry else session.get("entry")) or 0)
                        legs.append({
                            "stage": "reentry" if waiting_reentry else "initial",
                            "tp_index": 1, "state": "waiting",
                            "entry": entry,
                            "tp": None,
                            "tp_active": False,
                            "sl": session.get("reentry_sl") if waiting_reentry else session.get("entry_sl"),
                            "be": (session.get("reentry_be_published") if waiting_reentry
                                   else session.get("entry_be_published")) or entry + (0.3 if side == "BUY" else -0.3),
                            "be_published": (session.get("reentry_be_published") if waiting_reentry
                                             else session.get("entry_be_published")) is not None,
                            "market_price": quote, "digits": int(info.digits),
                            "distance_pips": ((quote-entry) if side == "BUY" else (entry-quote)) * PIPS_PER_PRICE_UNIT,
                        })
                    if not legs:
                        continue
                    snapshots.append({
                        "session_key": str(session.get("key") or ""),
                        "chat_id": int(session["chat_id"]),
                        "message_id": int(session["message_id"]),
                        "group_name": str(session.get("group") or ""),
                        "side": side,
                        "symbol": str(session["symbol"]),
                        "status": str(session.get("status") or "active"),
                        "target_count": len(session.get("targets") or []),
                        "currency": str((mt5.account_info() or object()).currency) if mt5.account_info() else "USD",
                        "market_price": quote,
                        "digits": int(info.digits),
                        "legs": legs,
                    })
                except Exception as exc:
                    raise RuntimeError(
                        f"No pude leer el estado en MT5 para {session.get('group', 'la señal')}: {exc}"
                    ) from exc
            return snapshots

    def poll(self):
        with self.lock:
            outcomes = []
            for session in list(self.sessions.values()):
                was_terminal = session.get("status") in {"closed", "cancelled"}
                if was_terminal and (session.get("close_notified") or session.get("final_cause")):
                    continue
                try:
                    _account, _symbol_info = self._demo(
                        session["symbol"], session.get("account_login"),
                        session.get("account_server"),
                    )
                    if session.get("expert_cancel_pending"):
                        if self._retry_expert_cancellation(session):
                            continue
                        outcomes.append(
                            f"{session['group']} · no se confirmó la cancelación del experto; "
                            "reintentaré el cierre."
                        )
                    if was_terminal:
                        recovery_role = self._terminal_recovery_role(session)
                        if not recovery_role:
                            continue
                        # Older versions could mark a whole race as cancelled
                        # when only one pending leg expired. Resume MT5
                        # reconciliation so its fill/exit is recorded once.
                        session["status"] = f"{recovery_role}_open"
                        session["race_active"] = False
                    delete_at = session.get("delete_pending_at")
                    if delete_at and time.time() - float(delete_at) >= 60:
                        replacement = any(other is not session and other["chat_id"] == session["chat_id"]
                                          and other["side"] == session["side"]
                                          and float(other.get("created_at", 0)) >= float(delete_at)
                                          and other.get("status") not in {"closed", "cancelled"}
                                          for other in self.sessions.values())
                        if replacement:
                            session["delete_pending_at"] = None
                        else:
                            if self._close_session(session, "Señal Eliminada"):
                                self._emit("visionarios_deleted", session)
                                continue
                            outcomes.append(f"{session['group']} · no se confirmó el cierre por señal eliminada; reintentaré.")
                    tick = mt5.symbol_info_tick(session["symbol"])
                    if tick is None: continue
                    quote = (float(tick.bid), float(tick.ask))
                    session.setdefault("race_losers", [])
                    session.setdefault("race_active", False)
                    self._resolve_entry_race(session)
                    self._cleanup_race_losers(session)
                    rates = mt5.copy_rates_from_pos(session["symbol"], mt5.TIMEFRAME_M5, 1, 15)
                    if rates is None or len(rates) < 15: atr = 0.0
                    else:
                        tr=[]
                        for i in range(1,len(rates)):
                            pc=float(rates[i-1]["close"]); hi=float(rates[i]["high"]); lo=float(rates[i]["low"])
                            tr.append(max(hi-lo,abs(hi-pc),abs(lo-pc)))
                        atr=math.fsum(tr)/len(tr)
                    for leg in session["initial"] + session["reentry_orders"]:
                        self._manage_leg(session, leg, quote, atr)
                    self._apply_initial_be(session)
                    if session.get("targets"):
                        target_values = [float(t) for t in session["targets"] if t is not None]
                        if target_values:
                            close_quote = quote[0] if session["side"] == "BUY" else quote[1]
                            first_target = min(target_values) if session["side"] == "BUY" else max(target_values)
                            reached = close_quote >= first_target if session["side"] == "BUY" else close_quote <= first_target
                            if reached:
                                for leg in session["initial"] + session["reentry_orders"]:
                                    if leg.get("pending") and self._cancel_order(leg):
                                        leg["exit_reason"] = "target_before_fill"
                                        self._emit("visionarios_target_before_fill", session, leg,
                                                   target=first_target)
                                session["cancel_reentry"] = True
                    retry_quote = quote[1] if session["side"] == "BUY" else quote[0]
                    for leg in session["initial"] + session["reentry_orders"]:
                        retry_result = self._retry_pending_entry_leg(
                            session, leg, retry_quote,
                        )
                        if retry_result == "retry":
                            outcomes.append(
                                f"{session['group']} · {session['side']} · MT5 sigue rechazando "
                                f"Invalid price; reintento {int(leg.get('retry_count') or 0)} "
                                "en 10 segundos."
                            )
                        elif retry_result == "placed":
                            outcomes.append(
                                f"{session['group']} · {session['side']} · MT5 aceptó el reintento "
                                f"de {leg.get('stage', 'initial')}."
                            )
                        elif retry_result == "failed":
                            outcomes.append(
                                f"{session['group']} · {session['side']} · se detuvo el reintento "
                                f"de {leg.get('stage', 'initial')}: {leg.get('retry_error', 'error MT5')}."
                            )
                    initial = session["initial"]
                    if session.get("status", "").startswith("initial"):
                        reasons = [leg.get("exit_reason") or (self._history_reason(leg) if not leg.get("pending") else None) for leg in initial]
                        if (initial and all(not leg.get("pending") and reasons[i] == "sl" for i,leg in enumerate(initial))
                                and not session.get("cancel_reentry") and not session.get("reentry_orders")):
                            if session.get("reentry") is not None and session.get("reentry_sl") is not None:
                                session["status"] = "reentry_wait"
                                session["waiting_reentry"] = True
                            else:
                                session["status"] = "closed"
                        elif initial and all(not leg.get("pending") and reasons[i] == "tp" for i,leg in enumerate(initial)):
                            session["status"] = "closed"
                            session["cancel_reentry"] = True
                        elif session.get("cancel_reentry"):
                            session["status"] = "initial_open"
                        if initial and all(leg.get("exit_reason") in {PENDING_EXPIRATION_EXIT_REASON, "cancelled", "target_before_fill"}
                                           for leg in initial) and not any(
                                               mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) for leg in initial
                                           ):
                            session["status"] = "cancelled"
                    if (session.get("waiting_reentry") and not session.get("cancel_reentry")
                            and not session.get("reentry_orders") and not session.get("initial_discarded")
                            and not session.get("race_losers")):
                        if session.get("single_order_mode"):
                            nearest = self._target_for_leg(
                                session,
                                {"stage": "reentry", "tp_index": 1,
                                 "pending_price": float(session["reentry"]),
                                 "entry_price": float(session["reentry"])},
                                session["targets"],
                            )
                            reentry_targets = [nearest] if nearest is not None else []
                        else:
                            reentry_targets = list(session["targets"])
                        decision = entry_action(
                            session["side"], float(session["reentry"]),
                            float(quote[1] if session["side"] == "BUY" else quote[0]),
                            self.max_immediate_entry_pips,
                        )
                        reentry_legs = self._make_legs(
                            "reentry", session["reentry_sl"], reentry_targets,
                        )
                        for leg in reentry_legs:
                            self._send_entry(
                                session, leg, session["symbol"], float(session["volume"]),
                                decision.get("price") if decision["kind"] == "limit" else None,
                            )
                            session["reentry_orders"].append(leg)
                        session["waiting_reentry"] = False
                        session["status"] = "reentry_pending" if decision["kind"] == "limit" else "reentry_open"
                        session["reentry_decision"] = decision
                        self._emit("visionarios_reentry_pending" if decision["kind"] == "limit"
                                   else "visionarios_reentry_opened", session)
                    pending_all=session["initial"]+session["reentry_orders"]
                    if session.get("reentry_orders") and all(
                        leg.get("exit_reason") in {PENDING_EXPIRATION_EXIT_REASON, "cancelled", "target_before_fill"} and not leg.get("pending")
                        for leg in session["reentry_orders"]
                    ) and not any(mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)) for leg in session["reentry_orders"]):
                        initial_has_execution = any(
                            leg.get("pending") or leg.get("position_id") or leg.get("entry_price")
                            or mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0))
                            for leg in session["initial"]
                        )
                        if initial_has_execution:
                            # A cancelled reentry does not terminate an initial
                            # order that is still live or needs exit reporting.
                            if session["initial"]:
                                session["status"] = "initial_open"
                        else:
                            session["status"] = "cancelled"
                    if (pending_all and not session.get("race_losers")
                            and all((not leg.get("pending") and (leg.get("exit_reason") or self._history_reason(leg))) for leg in pending_all)
                            and not session.get("waiting_reentry")):
                        had_position = any(
                            leg.get("position_id") or leg.get("entry_price")
                            for leg in pending_all
                        )
                        details_ready = all(
                            not (leg.get("position_id") or leg.get("entry_price"))
                            or leg.get("notified_exit")
                            for leg in pending_all
                        )
                        if had_position and not details_ready:
                            session["status"] = "closing"
                        else:
                            session["status"] = "closed"
                        if details_ready and not session.get("close_notified"):
                            if had_position:
                                filled_legs = [
                                    leg for leg in pending_all
                                    if leg.get("position_id") or leg.get("entry_price")
                                ]
                                outcome = self._sequence_outcome(session, filled_legs)
                                self._emit(
                                    "visionarios_closed", session,
                                    profit=math.fsum(float(leg.get("realized_profit") or 0)
                                                     for leg in pending_all),
                                    total_pips=math.fsum(float(leg.get("realized_pips") or 0)
                                                         for leg in pending_all),
                                    closed_at=datetime.now().astimezone().isoformat(),
                                    outcome=outcome,
                                )
                            else:
                                self._emit("visionarios_cancelled", session)
                            session["close_notified"] = True
                    self._save()
                except Exception as exc:
                    outcomes.append(f"VISIONARIOS · {session['side']} · {exc}")
            return " | ".join(outcomes) if outcomes else None

    def has_message(self, chat_id, message_id):
        return any(s["chat_id"] == int(chat_id) and int(s.get("message_id", -1)) == int(message_id)
                   and s.get("status") not in {"closed", "cancelled"} for s in self.sessions.values())

    def active_summary(self):
        with self.lock:
            rows = []
            for session in self.sessions.values():
                if session.get("status") in {"closed", "cancelled"}:
                    continue
                legs = session["initial"] + session["reentry_orders"] + session.get("race_losers", [])
                pending = sum(bool(leg.get("pending")) for leg in legs)
                opened = sum(not leg.get("pending") and bool(mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0)))
                             for leg in legs) if mt5 else 0
                rows.append(f"{session['group']} · {session['side']} {session['symbol']} · abiertas {opened}, pendientes {pending}")
            return "\n".join(rows) if rows else "Sin secuencias activas ni pendientes."

    def pending_rows(self):
        with self.lock:
            rows = []
            for session in self.sessions.values():
                if session.get("status") in {"closed", "cancelled"}:
                    continue
                legs = [leg for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []) if leg.get("pending")]
                if not legs:
                    continue
                pending_id = hashlib.blake2s(str(session["key"]).encode(), digest_size=6).hexdigest()
                rows.append({
                    "chat_id": pending_id,
                    "group": str(session["group"]),
                    "side": str(session["side"]),
                    "symbol": str(session["symbol"]),
                    "entry": " / ".join(
                        f"{'Reentrada' if leg.get('stage') == 'reentry' else 'Entrada'} {float(leg.get('pending_price') or 0):g}"
                        for leg in legs
                    ),
                    "pending_count": len(legs),
                    "sl": " / ".join(f"{float(leg.get('sl') or 0):g}" for leg in legs),
                    "tp": " / ".join("—" if leg.get("tp") is None else f"{float(leg['tp']):g}" for leg in legs),
                    "created": time.strftime("%H:%M:%S", time.localtime(session.get("created_at", 0))),
                })
            return rows

    def cancel_pending_session(self, session_key):
        with self.lock:
            session = self.sessions.get(str(session_key))
            if session is None:
                session = next((item for item in self.sessions.values()
                                if hashlib.blake2s(str(item["key"]).encode(), digest_size=6).hexdigest()
                                == str(session_key)), None)
            if not session or session.get("status") in {"closed", "cancelled"}:
                return "No encontré esa señal pendiente."
            cancelled = 0
            for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []):
                if leg.get("pending") and self._cancel_order(leg):
                    leg["exit_reason"] = "cancelled"
                    cancelled += 1
            if cancelled:
                session["cancel_reentry"] = True
                live = any(mt5.positions_get(ticket=int(leg.get("ticket", 0) or 0))
                           for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []) if not leg.get("pending"))
                session["status"] = "initial_open" if live else "cancelled"
                self._save()
                return f"Cancelé {cancelled} orden(es) pendiente(s) de {session['group']} {session['side']}."
            return "Esa secuencia ya no tiene órdenes pendientes."

    def cancel_all_pending(self):
        with self.lock:
            keys = [str(session["key"]) for session in self.sessions.values()
                    if session.get("status") not in {"closed", "cancelled"}
                    and any(leg.get("pending") for leg in session["initial"] + session["reentry_orders"] + session.get("race_losers", []))]
            results = [self.cancel_pending_session(key) for key in keys]
            return " · ".join(results) if results else "No hay órdenes pendientes de Visionarios."

    @property
    def is_busy(self):
        with self.lock:
            return any(s.get("status") not in {"closed", "cancelled"}
                       for s in self.sessions.values())

    def active_chat_ids(self):
        with self.lock:
            return {
                int(session["chat_id"])
                for session in self.sessions.values()
                if session.get("status") not in {"closed", "cancelled"}
            }

    def history_state_for_message(self, chat_id, message_id):
        with self.lock:
            session = next((item for item in self.sessions.values()
                            if item["chat_id"] == int(chat_id)
                            and int(item.get("message_id", -1)) == int(message_id)), None)
            if session is None:
                return None
            legs = session.get("initial", []) + session.get("reentry_orders", []) + session.get("race_losers", [])
            has_pending = any(leg.get("pending") for leg in legs)
            had_orders = any(leg.get("ticket") or leg.get("position_id") for leg in legs)
            if has_pending:
                return "pending"
            if session.get("status") not in {"closed", "cancelled"}:
                return "in_progress"
            return "closed" if had_orders else "ignored"
