"""Visionarios-only Telegram signal copier for OroTelegramV2.

Telegram credentials are entered at runtime. The authorized Telethon session is
kept under the current user's AppData, never beside the project files.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import copy
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import select
import secrets
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
import unicodedata
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

try:
    from telethon import TelegramClient, events
    from telethon.errors import SessionPasswordNeededError
except ImportError:  # Provide a helpful screen when setup has not been run.
    TelegramClient = events = None
    SessionPasswordNeededError = Exception

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

try:
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageGrab, ImageOps, ImageStat, ImageTk
    import pytesseract
except ImportError:
    Image = ImageChops = ImageDraw = ImageEnhance = ImageFilter = ImageGrab = ImageOps = ImageStat = ImageTk = pytesseract = None

try:
    import qrcode
except ImportError:
    qrcode = None

try:
    from telegram_trading import TelegramTradeExecutor
except ImportError:
    TelegramTradeExecutor = None

try:
    from local_secrets import (
        delete_control_bot_config,
        load_control_bot_config,
        load_login_template,
        save_control_bot_config,
        save_login_template,
    )
except ImportError:
    load_login_template = save_login_template = None
    load_control_bot_config = save_control_bot_config = delete_control_bot_config = None

from sticker_actions import find_sticker_action, save_sticker_action as persist_sticker_action
from group_rules import (
    create_rule,
    empty_store,
    load_group_rules,
    resolve_rules,
    rule_matches,
    save_group_rules,
)
from telegram_control import CONTROL_POLL_STALE_SECONDS, TelegramControlBot
from trade_history import TradeHistory, format_history_timestamp
from diagnostics import log_event
from visionarios import (
    PIPS_PER_PRICE_UNIT, VisionariosTradeManager, parse_visionarios_signal,
    price_delta_for_pips,
    parse_target_update, uses_visionarios_strategy,
)


APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
CANCEL_CONFIRMATION_GRACE_SECONDS = 60.0
LISTENER_HEALTH_INTERVAL_SECONDS = 30.0
SESSION_FILE = APP_DIR / "telegram_user"
MEDIA_DIR = APP_DIR / "media"
UI_PREFERENCES_FILE = APP_DIR / "ui_preferences.json"
STICKER_TEMPLATE_DIR = Path(__file__).resolve().parent / "sticker_templates"
STICKER_ACTIONS_FILE = APP_DIR / "sticker_actions.json"
GROUP_RULES_FILE = APP_DIR / "group_rules.json"
MOBILE_WORKER_URL_FILE = APP_DIR / "mobile_widget_worker.url"
MOBILE_WORKER_PUBLISH_TOKEN_FILE = APP_DIR / "mobile_widget_worker.token"
MOBILE_WORKER_REFRESH_MS = 12 * 60 * 60 * 1000
MOBILE_STREAM_POLL_SECONDS = 0.5
MOBILE_STREAM_HEARTBEAT_SECONDS = 20.0
MOBILE_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _encode_mobile_websocket_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray((0x80 | opcode,))
    length = len(payload)
    if length <= 125:
        header.append(length)
    elif length <= 0xFFFF:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


def _consume_mobile_websocket_frames(connection, pending: bytearray) -> bool:
    try:
        readable, _, _ = select.select([connection], [], [], 0)
        if not readable:
            return True
        chunk = connection.recv(4096)
    except OSError:
        return False
    if not chunk:
        return False
    pending.extend(chunk)

    while len(pending) >= 2:
        first, second = pending[0], pending[1]
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        offset = 2
        if (
            first & 0x70
            or not masked
            or (opcode >= 0x8 and (not (first & 0x80) or length > 125))
        ):
            connection.sendall(_encode_mobile_websocket_frame(0x8, struct.pack("!H", 1002)))
            return False
        if length == 126:
            if len(pending) < offset + 2:
                return True
            length = struct.unpack("!H", pending[offset:offset + 2])[0]
            offset += 2
        elif length == 127:
            if len(pending) < offset + 8:
                return True
            length = struct.unpack("!Q", pending[offset:offset + 8])[0]
            offset += 8
        if length > 65536:
            connection.sendall(_encode_mobile_websocket_frame(0x8, struct.pack("!H", 1009)))
            return False
        if len(pending) < offset + 4 + length:
            return True

        mask = pending[offset:offset + 4]
        offset += 4
        payload = bytes(
            value ^ mask[index % 4]
            for index, value in enumerate(pending[offset:offset + length])
        )
        del pending[:offset + length]

        if opcode == 0x8:
            connection.sendall(_encode_mobile_websocket_frame(0x8, payload[:125]))
            return False
        if opcode == 0x9:
            if len(payload) > 125:
                connection.sendall(_encode_mobile_websocket_frame(0x8, struct.pack("!H", 1002)))
                return False
            connection.sendall(_encode_mobile_websocket_frame(0xA, payload))
        elif opcode != 0xA:
            connection.sendall(_encode_mobile_websocket_frame(0x8, struct.pack("!H", 1003)))
            return False
    return True


def _normalize_mobile_worker_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or not parsed.hostname.lower().endswith(".workers.dev")
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Usa la URL HTTPS del Worker, por ejemplo https://mi-puente.mi-cuenta.workers.dev.")
    return f"https://{parsed.netloc}".rstrip("/")


CONFIGURATION_STATUS = {
    "unconfigured": ("○ SIN CONFIGURAR", "message"),
    "one_off": ("✓ ASIGNADO A ESTE MENSAJE", "configured"),
    "group_rule": ("↻ REGLA DEL GRUPO", "group_rule"),
    "conflict": ("⚠ CONFLICTO", "error"),
    "profile_disabled": ("⏸ PERFIL OFF · LECTOR ACTUAL", "disabled"),
}

RULE_ACTION_LABELS = {
    "BUY_IMMEDIATE": "BUY inmediato",
    "SELL_IMMEDIATE": "SELL inmediato",
    "BUY_PROGRAMMED": "BUY programado",
    "SELL_PROGRAMMED": "SELL programado",
    "TP1": "TP1",
    "TP2": "TP2",
    "TP3": "TP3",
}


def _is_manual_breakeven_text(text):
    normalized = unicodedata.normalize("NFKC", str(text or "")).upper()
    normalized = re.sub(r"\s+", " ", normalized)
    return bool(re.search(
        r"\b(?:COLOQUEN|COLOCAMOS)\s+(?:BE|BREAKEVEN)\b|\bBREAK\b",
        normalized,
    ))


def _is_cancel_signal_text(text):
    normalized = unicodedata.normalize("NFKC", str(text or "")).upper()
    return bool(re.search(r"\b(?:CANCELADA|CANCELEN)\b", normalized))


def _contains_dentro_word(text):
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return bool(re.search(r"\bdentro\b", normalized))


def _is_invalidation_text(text):
    normalized = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", str(text or "")))
    normalized = "".join(char for char in normalized if not unicodedata.combining(char)).casefold()
    return bool(re.search(r"\b(?:invalida|invalidada)\b", normalized))

RULE_ACTIONS_BY_LABEL = {
    label: action for action, label in RULE_ACTION_LABELS.items()
}


def _missing_programmed_fields(signal: dict | None) -> list[str]:
    if not signal:
        return ["SL", "TP1", "TP2", "TP3"]
    missing = []
    if signal.get("sl") is None:
        missing.append("SL")
    targets = signal.get("tp") or []
    for level in range(1, 3):
        if len(targets) < level or targets[level - 1] is None:
            missing.append(f"TP{level}")
    if (int(signal.get("order_count", 3)) != 2
            and (len(targets) < 3 or targets[2] is None)
            and not signal.get("tp3_open")):
        missing.append("TP3")
    return missing


def _signal_values_from_fields(values: dict[str, str], direction: str) -> dict:
    def numeric(field: str) -> float | None:
        raw = values.get(field, "").strip()
        if not raw:
            return None
        try:
            value = float(raw.replace(",", "."))
        except ValueError as exc:
            raise ValueError(f"{field} debe ser un precio numérico.") from exc
        if not math.isfinite(value):
            raise ValueError(f"{field} debe ser un precio finito.")
        return value

    entry_low = numeric("entry_low")
    entry_high = numeric("entry_high")
    if entry_low is None and entry_high is not None:
        entry_low = entry_high
    if entry_high is None and entry_low is not None:
        entry_high = entry_low
    tp3_open = values.get("tp3", "").strip().upper() == "OPEN"
    targets = [numeric("tp1"), numeric("tp2"), None if tp3_open else numeric("tp3")]
    return {
        "direction": direction,
        "entry_low": entry_low,
        "entry_high": entry_high,
        "sl": numeric("sl"),
        "tp": targets,
        "tp3_open": tp3_open,
    }


def _derive_signal_capture_indices(
    text: str, parsed_signal: dict | None, configured_signal: dict,
) -> dict:
    if (configured_signal.get("tp3_open")
            and not (parsed_signal or {}).get("tp3_open")):
        raise ValueError(
            "TP3 solo puede ser Open en una regla reutilizable si el mensaje también dice Open."
        )
    normalized = _normalize_signal_text(text)
    tokens = [
        float(match.group(0))
        for match in re.finditer(
            r"(?<![A-Z0-9])\d{3,5}(?:[.,]\d+)?(?![A-Z0-9])",
            normalized,
        )
    ]
    parsed_targets = (parsed_signal or {}).get("tp") or []
    configured_targets = configured_signal.get("tp") or []
    field_values = {
        "entry_low": (
            (parsed_signal or {}).get("entry_low"),
            configured_signal.get("entry_low"),
        ),
        "entry_high": (
            (parsed_signal or {}).get("entry_high"),
            configured_signal.get("entry_high"),
        ),
        "sl": (
            (parsed_signal or {}).get("sl"),
            configured_signal.get("sl"),
        ),
        "tp1": (
            parsed_targets[0] if parsed_targets else None,
            configured_targets[0] if configured_targets else None,
        ),
        "tp2": (
            parsed_targets[1] if len(parsed_targets) > 1 else None,
            configured_targets[1] if len(configured_targets) > 1 else None,
        ),
        "tp3": (
            parsed_targets[2] if len(parsed_targets) > 2 else None,
            configured_targets[2] if len(configured_targets) > 2 else None,
        ),
    }
    indices = {}
    used = set()
    for field, (parsed_value, configured_value) in field_values.items():
        candidate = parsed_value if parsed_value is not None else configured_value
        if candidate is None:
            continue
        matching = [
            index for index, token in enumerate(tokens)
            if abs(token - float(candidate)) < 0.000001
        ]
        index = next((item for item in matching if item not in used), None)
        if index is None and matching:
            index = matching[0]
        if index is None:
            raise ValueError(
                f"No pude asociar {field} con un precio variable del mensaje. "
                "Usa una regla solo para este mensaje o conserva el valor detectado."
            )
        indices[field] = index
        used.add(index)
    return {
        "indices": indices,
        "tp3_open": bool(configured_signal.get("tp3_open")),
    }


def _apply_rule_signal(rule: dict, text: str, signal: dict | None) -> dict | None:
    if rule.get("source") != "text":
        return None
    if rule.get("scope") == "message" and isinstance(rule.get("signal_override"), dict):
        return dict(rule["signal_override"])
    captures = rule.get("signal_field_captures")
    if not isinstance(captures, dict):
        return signal
    tokens = [
        float(match.group(0).replace(",", "."))
        for match in re.finditer(
            r"(?<![A-Z0-9])\d{3,5}(?:[.,]\d+)?(?![A-Z0-9])",
            _normalize_signal_text(text),
        )
    ]
    result = dict(signal or {
        "direction": None,
        "entry_low": None,
        "entry_high": None,
        "sl": None,
        "tp": [None, None, None],
    })
    targets = list(result.get("tp") or [None, None, None])
    targets.extend([None] * (3 - len(targets)))
    field_targets = {
        "entry_low": result,
        "entry_high": result,
        "sl": result,
        "tp1": targets,
        "tp2": targets,
        "tp3": targets,
    }
    for field, index in captures.get("indices", {}).items():
        if not isinstance(index, int) or index < 0 or index >= len(tokens):
            continue
        value = tokens[index]
        if field in {"tp1", "tp2", "tp3"}:
            field_targets[field][int(field[-1]) - 1] = value
        else:
            field_targets[field][field] = value
    if captures.get("tp3_open"):
        targets[2] = None
        result["tp3_open"] = True
    result["tp"] = targets[:3]
    return result


def _route_group_rule(
    profile_active: bool,
    rule_result: dict,
    signal: dict | None,
    text: str,
    alert_direction: str | None,
    tp_hit: int | None,
    history_direction: str | None,
    signal_conflict: bool,
    sticker_error: str | None,
) -> dict:
    action = rule_result.get("action")
    rule = rule_result.get("rule") or {}
    conflict = profile_active and rule_result.get("status") == "conflict"
    if not profile_active:
        return {
            "signal": signal,
            "alert_direction": alert_direction,
            "tp_hit": tp_hit,
            "history_direction": history_direction,
            "signal_conflict": signal_conflict,
            "sticker_error": sticker_error,
            "action": action,
            "source": rule.get("source"),
            "conflict": False,
        }
    if conflict or not action:
        return {
            "signal": None,
            "alert_direction": None,
            "tp_hit": None,
            "history_direction": None,
            "signal_conflict": False,
            "sticker_error": sticker_error,
            "action": action,
            "source": rule.get("source"),
            "conflict": conflict,
        }
    if action.endswith("_IMMEDIATE"):
        return {
            "signal": None,
            "alert_direction": action.split("_", 1)[0],
            "tp_hit": None,
            "history_direction": action.split("_", 1)[0],
            "signal_conflict": False,
            "sticker_error": None,
            "action": action,
            "source": rule.get("source"),
            "conflict": False,
        }
    if action.endswith("_PROGRAMMED"):
        direction = action.split("_", 1)[0]
        configured_signal = _apply_rule_signal(rule, text, signal)
        if configured_signal is not None:
            configured_signal["direction"] = direction
        return {
            "signal": configured_signal,
            "alert_direction": None,
            "tp_hit": None,
            "history_direction": direction,
            "signal_conflict": False,
            "sticker_error": None,
            "action": action,
            "source": rule.get("source"),
            "conflict": False,
        }
    return {
        "signal": None,
        "alert_direction": None,
        "tp_hit": int(action[2:]),
        "history_direction": None,
        "signal_conflict": False,
        "sticker_error": None,
        "action": action,
        "source": rule.get("source"),
        "conflict": False,
    }


def _normalize_signal_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").upper().replace(",", ".")


def _provider_order_count(provider_name: str | None) -> int:
    return 2 if "LOS VISIONARIOS CLUB" in _normalize_signal_text(provider_name or "") else 3


def _signal_directions(
    text: str, include_localized: bool = False, allow_market_bias: bool = False,
) -> set[str]:
    """Return recognized directions only when the message names GOLD or XAUUSD."""
    normalized = _normalize_signal_text(text)
    if not re.search(r"(?<![A-Z0-9])(?:GOLD|XAUUSD)(?![A-Z0-9])", normalized):
        return set()

    directions = set()
    if re.search(r"(?<![A-Z0-9])BUY(?![A-Z0-9])", normalized):
        directions.add("BUY")
    if re.search(r"(?<![A-Z0-9])SELL(?![A-Z0-9])", normalized):
        directions.add("SELL")
    if allow_market_bias:
        if re.search(r"(?<![A-Z0-9])BEARISH(?![A-Z0-9])", normalized):
            directions.add("SELL")
        if re.search(r"(?<![A-Z0-9])BULLISH(?![A-Z0-9])", normalized):
            directions.add("BUY")
    if include_localized:
        if re.search(r"\bCOMPRA|\bCOMPRAR", normalized):
            directions.add("BUY")
        if re.search(r"\bVENTA|\bVENDER", normalized):
            directions.add("SELL")
    return directions


def extract_signal(text: str, provider_name: str | None = None) -> dict | None:
    """Parse the group's plain-text XAUUSD signal format without trading."""
    normalized = _normalize_signal_text(text)
    is_swiss = "SWISS CAPITAL TRADING" in _normalize_signal_text(provider_name or "")
    provider_order_count = _provider_order_count(provider_name)
    directions = _signal_directions(
        normalized, include_localized=True, allow_market_bias=is_swiss,
    )
    if len(directions) != 1:
        return None
    direction = "BUY" if "BUY" in directions else "SELL"

    def level(label_pattern: str) -> float | None:
        match = re.search(rf"\b(?:{label_pattern})\b\s*[:=\-]?\s*(\d{{3,5}}(?:\.\d+)?)", normalized)
        return float(match.group(1)) if match else None

    stop = level(r"STOP\s*LOSS|SL")
    targets = [
        level(rf"(?:TP\s*{n}|{n}\s*(?:ST|ND|RD|TH)\s*TP)")
        for n in range(1, 4)
    ]
    tp3_open = bool(re.search(
        r"\b(?:TP\s*3|3\s*(?:ST|ND|RD|TH)?\s*TP)\b\s*[:=\-]?\s*OPEN\b",
        normalized,
    ))
    if tp3_open:
        targets[2] = None
    order_count = (
        2 if provider_order_count == 2 and targets[2] is None and not tp3_open
        else 3
    )
    if order_count == 2:
        targets = targets[:2]
    entry_pattern = r"(?:ENTRY(?:\s*PRICE)?|ENTRADA)\s*[:=]?\s*(\d{3,5}(?:\.\d+)?)(?:\s*[-–]\s*(\d{3,5}(?:\.\d+)?))?"
    if is_swiss:
        entry_pattern = r"(?:(?:ENTRY(?:\s*PRICE)?|ENTRADA)|(?:BUY|SELL)\s+ZONE)\s*[:=]?\s*(\d{3,5}(?:\.\d+)?)(?:\s*[-–]\s*(\d{3,5}(?:\.\d+)?))?"
    entry = re.search(entry_pattern, normalized)
    signal = {
        "direction": direction,
        "entry_low": float(entry.group(1)) if entry else None,
        "entry_high": float(entry.group(2) or entry.group(1)) if entry else None,
        "sl": stop,
        "tp": targets,
    }
    if order_count == 2:
        signal["order_count"] = 2
    if tp3_open:
        signal["tp3_open"] = True
    return signal


def _format_signal_targets(signal: dict) -> str | None:
    targets = signal.get("tp") or []
    if (int(signal.get("order_count", 3)) == 2 and len(targets) == 2
            and targets[0] is not None and targets[1] is not None):
        return " / ".join(str(value) for value in targets)
    if (len(targets) != 3 or targets[0] is None or targets[1] is None
            or (targets[2] is None and not signal.get("tp3_open"))):
        return None
    return " / ".join(
        "Open" if value is None else str(value) for value in targets
    )


def _is_sticker_media(document, downloaded_path: str) -> bool:
    has_sticker_attribute = any(
        attribute.__class__.__name__ == "DocumentAttributeSticker"
        for attribute in getattr(document, "attributes", [])
    ) if document else False
    return has_sticker_attribute or Path(downloaded_path).suffix.lower() == ".webp"


def _is_tgs_sticker(document) -> bool:
    """Identify Telegram animated stickers before media is downloaded."""
    if document is None:
        return False
    mime_type = str(getattr(document, "mime_type", "") or "").lower()
    if mime_type in {"application/x-tgsticker", "application/x-tgs"}:
        return True
    for attribute in getattr(document, "attributes", []):
        filename = str(getattr(attribute, "file_name", "") or "")
        if filename.lower().endswith(".tgs"):
            return True
    return False


def _should_show_in_activity(message: dict) -> bool:
    return bool(
        (message.get("text") or "").strip()
        or message.get("is_sticker")
        or message.get("tp_hit")
    )


def extract_alert_direction(text: str, provider_name: str | None = None) -> str | None:
    """Recognize gold alerts naming the instrument or the explicit BUY/SELL NOW phrase."""
    is_swiss = "SWISS CAPITAL TRADING" in _normalize_signal_text(provider_name or "")
    # Swiss sends a structured setup after its confirmation sticker; its
    # BEARISH/BULLISH text alone must not be treated as a standalone entry.
    if is_swiss:
        return None
    directions = _signal_directions(text, allow_market_bias=is_swiss)
    if len(directions) == 1:
        return directions.pop()
    if directions:
        return None

    normalized = _normalize_signal_text(text)
    immediate = {
        side for side in ("BUY", "SELL")
        if re.search(rf"(?<![A-Z0-9]){side}\s+NOW(?![A-Z0-9])", normalized)
    }
    if _provider_order_count(provider_name) == 2:
        if re.search(r"(?<![A-Z0-9])COMPRAR\s+AHORA(?![A-Z0-9])", normalized):
            immediate.add("BUY")
        if re.search(r"(?<![A-Z0-9])VENDER\s+AHORA(?![A-Z0-9])", normalized):
            immediate.add("SELL")
    return immediate.pop() if len(immediate) == 1 else None


def extract_text_tp_hit(text: str) -> int | None:
    """Recognize TP hit notices in message text or image captions."""
    match = re.search(
        r"(?<![A-Z0-9])TP\s*([1-3])\s*HIT(?![A-Z0-9])",
        _normalize_signal_text(text),
    )
    return int(match.group(1)) if match else None


def recognize_tp_sticker(path: str) -> int | None:
    """Identify the known TP stickers by image, with OCR as a fallback."""
    if not path or Image is None:
        return None
    try:
        with Image.open(path) as source:
            image = _normalized_sticker(source)

        # Telegram stickers are fixed artwork with highly stylized lettering.
        # Pixel comparison is more reliable than OCR for the known TP1/TP2/TP3.
        if image is not None and ImageChops is not None and ImageStat is not None:
            best_level = None
            best_error = float("inf")
            for level in (1, 2, 3):
                template_path = STICKER_TEMPLATE_DIR / f"tp{level}.webp"
                if not template_path.is_file():
                    continue
                with Image.open(template_path) as template_source:
                    template = _normalized_sticker(template_source)
                if template is None:
                    continue
                diff = ImageChops.difference(image, template)
                error = sum(ImageStat.Stat(diff).mean) / (4 * 255)
                if error < best_error:
                    best_level, best_error = level, error
            # Exact Telegram sticker files normally match nearly pixel-for-pixel.
            if best_level is not None and best_error <= 0.018:
                return best_level

        if pytesseract is None or ImageEnhance is None or ImageFilter is None or ImageOps is None:
            return None
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
            # Flatten transparency over white so OCR does not interpret transparent
            # pixels as a gray background.
            background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            background.alpha_composite(rgba)
            image = ImageOps.grayscale(background.convert("RGB"))
            image = ImageEnhance.Contrast(image).enhance(2.0)
            image = image.resize((image.width * 3, image.height * 3))
            image = image.filter(ImageFilter.SHARPEN)
            tesseract_path = shutil.which("tesseract")
            if not tesseract_path:
                for candidate in (
                    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe",
                ):
                    if candidate.is_file():
                        tesseract_path = str(candidate)
                        break
            if not tesseract_path:
                return None
            pytesseract.pytesseract.tesseract_cmd = tesseract_path
            for psm in (6, 11, 12):
                text = pytesseract.image_to_string(image, config=f"--psm {psm}").upper()
                text = text.replace("H1T", "HIT").replace("TPI", "TP1")
                match = re.search(r"\bTP\s*([1-3])\s*HIT\b[!?.]*", text)
                if match:
                    return int(match.group(1))
        return None
    except Exception:
        return None


def recognize_sticker_action(path: str, document_id: int | str | None = None) -> str | None:
    """Use a saved label first, then the built-in TP sticker recognition."""
    action = find_sticker_action(path, document_id, STICKER_ACTIONS_FILE)
    if action:
        return action
    tp_level = recognize_tp_sticker(path)
    return f"TP{tp_level}" if tp_level else None


def _normalized_sticker(source):
    """Crop transparent padding and fit artwork into a stable comparison canvas."""
    try:
        rgba = source.convert("RGBA")
        alpha = rgba.getchannel("A")
        bbox = alpha.point(lambda value: 255 if value > 20 else 0).getbbox()
        if bbox:
            rgba = rgba.crop(bbox)
        rgba.thumbnail((128, 128), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        canvas.alpha_composite(rgba, ((128 - rgba.width) // 2, (128 - rgba.height) // 2))
        return canvas
    except Exception:
        return None


class TelegramMonitor:
    def __init__(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        self.root = tk.Tk()
        self.root.title("OroTelegramV2 · Visionarios · Lector de señales")
        self.root.geometry("1260x820")
        self.root.minsize(720, 560)
        self.root.configure(bg="#080d0c")
        self._layout_mode: str | None = None
        self._layout_after = None
        self.theme_mode = self._load_theme_mode()
        self.screen_capture_enabled = self._load_screen_capture_preference()
        self.screen_capture_var = tk.BooleanVar(value=self.screen_capture_enabled)
        self._theme_roles = {}
        self._themed_windows = set()
        self.events: queue.Queue = queue.Queue()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client = None
        self.dialogs: list = []
        self.selected_dialogs: list = []
        self.listener_active = False
        self.listener_health_task = None
        self.last_received_message_ids: dict[int, int | None] = {}
        self.listener_health_errors: dict[int, str] = {}
        self.pending_code = False
        self.pending_password = False
        self.message_handlers: dict[int, object] = {}
        self.edited_handlers: dict[int, object] = {}
        self.pending_cancel_message_tasks: dict[tuple[int, int], asyncio.Task] = {}
        self.pending_cancel_message_deadlines: dict[tuple[int, int], float] = {}
        self.pending_cancel_message_targets: dict[tuple[int, int], int] = {}
        self.deletion_handler = None
        self.telegram_update_lock = None
        self.mt5_monitor_task = None
        self.last_market_poll_message = None
        self.trade_executor = TelegramTradeExecutor() if TelegramTradeExecutor else None
        self.visionarios_manager = VisionariosTradeManager(
            self.trade_executor,
            notify=self._on_visionarios_notification,
        ) if self.trade_executor else None
        self.visionarios_cruise_var = tk.BooleanVar(
            value=(self.visionarios_manager.cruise_enabled
                   if self.visionarios_manager else True),
        )
        self.max_immediate_entry_pips_var = tk.StringVar(
            value=(f"{self.visionarios_manager.max_immediate_entry_pips:.1f}"
                   if self.visionarios_manager else "9.0"),
        )
        self.pending_expiration_pips_var = tk.StringVar(
            value=(f"{self.visionarios_manager.pending_expiration_pips:.1f}"
                   if self.visionarios_manager else "40.0"),
        )
        self.trade_history = TradeHistory()
        self.mobile_httpd = None
        self.mobile_stream_stop = threading.Event()
        self.mobile_tunnel = None
        self.mobile_token = self._load_mobile_widget_token()
        self.mobile_worker_url = self._load_mobile_worker_url()
        self.mobile_worker_publish_token = self._load_mobile_worker_publish_token()
        self.mobile_tunnel_url = ""
        self.mobile_url = (
            self.mobile_worker_url
            if self.mobile_worker_url and self.mobile_worker_publish_token
            else ""
        )
        self.mobile_bridge_status = "Iniciando conexión para la APK…"
        self.mobile_token_visible = False
        self.group_rules_error = None
        try:
            self.group_rules = load_group_rules(GROUP_RULES_FILE)
        except (OSError, ValueError) as exc:
            self.group_rules = empty_store()
            self.group_rules_error = str(exc)
        self.history_window = None
        self.history_tree = None
        self.history_page = 0
        self.history_previous_button = None
        self.history_next_button = None
        if self.trade_executor:
            self.trade_executor.notification_callback = lambda event: self.events.put(
                ("trade_notification", event)
            )
            self.trade_executor.balance_callback = self.trade_history.initialize_balance
        self.control_bot = None
        self.control_task = None
        self.control_config = None
        self.control_health_alert_marker = None
        self.copy_armed = False
        self.copy_armed_at = None
        self.trade_symbol_var = tk.StringVar(value="XAUUSD-VIP")
        self.trade_volume_var = tk.StringVar(value="0.01")
        self.active_trade_symbol = "XAUUSD-VIP"
        self.active_trade_volume = 0.01
        self._build_ui()
        self._apply_theme_to(self.root, register=True)
        self.root.bind_all("<Map>", self._theme_mapped_window, add="+")
        if self.group_rules_error:
            self.root.after(
                100,
                lambda: messagebox.showerror(
                    "No se pudieron cargar las reglas por grupo",
                    f"El modo personalizado está desactivado hasta corregir el archivo:\n{self.group_rules_error}",
                    parent=self.root,
                ),
            )
        self._restore_login_template()
        self._restore_control_bot_config()
        self._start_mobile_widget_access()
        self.root.after(1000, self._refresh_mobile_widget_status)
        self.root.after(MOBILE_WORKER_REFRESH_MS, self._refresh_mobile_worker_registration)
        self.root.after(150, self._drain_events)
        self.root.after(700, self._start_saved_control_bot)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self._run_loop, daemon=True).start()

    @staticmethod
    def _load_mobile_widget_token() -> str:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        path = APP_DIR / "mobile_widget.token"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if len(value) >= 32:
                return value
        except OSError:
            pass
        value = secrets.token_urlsafe(36)
        path.write_text(value, encoding="utf-8")
        return value

    @staticmethod
    def _load_mobile_worker_url() -> str:
        try:
            return _normalize_mobile_worker_url(
                MOBILE_WORKER_URL_FILE.read_text(encoding="utf-8"),
            )
        except (OSError, ValueError):
            return ""

    @staticmethod
    def _load_mobile_worker_publish_token() -> str:
        try:
            token = MOBILE_WORKER_PUBLISH_TOKEN_FILE.read_text(encoding="utf-8").strip()
            return token if len(token) >= 32 else ""
        except OSError:
            return ""

    def _configure_mobile_worker(self) -> None:
        if not self.mobile_worker_publish_token:
            self.mobile_worker_publish_token = secrets.token_urlsafe(36)
            try:
                APP_DIR.mkdir(parents=True, exist_ok=True)
                MOBILE_WORKER_PUBLISH_TOKEN_FILE.write_text(
                    self.mobile_worker_publish_token, encoding="utf-8",
                )
            except OSError as exc:
                messagebox.showerror(
                    "No se pudo crear la clave de publicación", str(exc), parent=self.root,
                )
                self.mobile_worker_publish_token = ""
                return
        dialog = tk.Toplevel(self.root)
        dialog.title("Conexión automática gratuita")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.configure(bg="#101817")
        dialog.grab_set()
        panel = tk.Frame(dialog, bg="#101817", padx=18, pady=16)
        panel.pack(fill="both", expand=True)
        tk.Label(
            panel,
            text=(
                "El Worker debe tener un KV BRIDGE_STATE y los secretos "
                "MOBILE_API_TOKEN y BRIDGE_PUBLISH_TOKEN."
            ),
            bg="#101817", fg="#c7d4cd", wraplength=430, justify="left",
            font=("Segoe UI", 9),
        ).pack(fill="x", pady=(0, 10))
        tk.Label(
            panel, text="HOST DEL WORKER HTTPS (.workers.dev)", bg="#101817", fg="#9aada4",
            font=("Segoe UI", 8, "bold"),
        ).pack(anchor="w")
        worker_url_entry = tk.Entry(
            panel, bg="#080d0c", fg="#edf4ef", insertbackground="white",
            relief="flat", font=("Segoe UI", 9), width=54,
        )
        worker_url_entry.pack(fill="x", pady=(3, 9), ipady=4)
        worker_url_entry.insert(0, self.mobile_worker_url)
        tk.Label(
            panel, text="CLAVE BRIDGE_PUBLISH_TOKEN", bg="#101817", fg="#9aada4",
            font=("Segoe UI", 8, "bold"),
        ).pack(anchor="w")
        token_row = tk.Frame(panel, bg="#101817")
        token_row.pack(fill="x", pady=(3, 4))
        publish_token_entry = tk.Entry(
            token_row, bg="#080d0c", fg="#edf4ef", insertbackground="white",
            relief="flat", font=("Segoe UI", 9), show="•",
        )
        publish_token_entry.pack(side="left", fill="x", expand=True, ipady=4)
        publish_token_entry.insert(0, self.mobile_worker_publish_token)
        tk.Button(
            token_row, text="COPIAR",
            command=lambda: self._copy_mobile_worker_publish_token(
                publish_token_entry.get().strip(),
            ),
            bg="#344454", activebackground="#405363", fg="white",
            relief="flat", padx=7, font=("Segoe UI", 7, "bold"),
        ).pack(side="left", padx=(5, 0))
        tk.Label(
            panel,
            text=(
                "Copia esta clave al secreto BRIDGE_PUBLISH_TOKEN del Worker. "
                "MOBILE_API_TOKEN debe ser el token que se copia a OroTradeWidget."
            ),
            bg="#101817", fg="#9aada4", wraplength=430, justify="left",
            font=("Segoe UI", 8),
        ).pack(fill="x", pady=(0, 10))
        buttons = tk.Frame(panel, bg="#101817")
        buttons.pack(fill="x")

        def save_configuration() -> None:
            try:
                worker_url = _normalize_mobile_worker_url(worker_url_entry.get())
                publish_token = publish_token_entry.get().strip()
                if len(publish_token) < 32:
                    raise ValueError("La clave BRIDGE_PUBLISH_TOKEN debe tener al menos 32 caracteres.")
                APP_DIR.mkdir(parents=True, exist_ok=True)
                MOBILE_WORKER_PUBLISH_TOKEN_FILE.write_text(publish_token, encoding="utf-8")
                MOBILE_WORKER_URL_FILE.write_text(worker_url, encoding="utf-8")
            except (OSError, ValueError) as exc:
                messagebox.showerror("Configuración no guardada", str(exc), parent=dialog)
                return
            self.mobile_worker_url = worker_url
            self.mobile_worker_publish_token = publish_token
            self.mobile_url = worker_url
            self.mobile_bridge_status = "Conexión automática configurada · esperando el túnel del PC…"
            dialog.destroy()
            if self.mobile_tunnel_url:
                threading.Thread(
                    target=self._publish_mobile_tunnel_url,
                    args=(self.mobile_tunnel_url,),
                    daemon=True,
                ).start()
            elif not self.mobile_tunnel or self.mobile_tunnel.poll() is not None:
                self._start_mobile_widget_access()

        def use_temporary_tunnel() -> None:
            if not messagebox.askyesno(
                "Desactivar conexión automática",
                "El celular volverá a necesitar el enlace temporal nuevo después de cada inicio.",
                parent=dialog,
            ):
                return
            try:
                MOBILE_WORKER_URL_FILE.unlink(missing_ok=True)
                MOBILE_WORKER_PUBLISH_TOKEN_FILE.unlink(missing_ok=True)
            except OSError as exc:
                messagebox.showerror("No se pudo cambiar la conexión", str(exc), parent=dialog)
                return
            self.mobile_worker_url = ""
            self.mobile_worker_publish_token = ""
            self.mobile_url = self.mobile_tunnel_url
            self.mobile_bridge_status = (
                "Enlace temporal listo · configura este enlace en OroTradeWidget."
                if self.mobile_tunnel_url else "Esperando enlace HTTPS temporal de Cloudflare…"
            )
            dialog.destroy()

        tk.Button(
            buttons, text="GUARDAR WORKER", command=save_configuration,
            bg="#50dea0", activebackground="#69e8ad", fg="#07110d",
            relief="flat", padx=10, pady=6, font=("Segoe UI", 8, "bold"),
        ).pack(side="right")
        tk.Button(
            buttons, text="CANCELAR", command=dialog.destroy,
            bg="#344454", activebackground="#405363", fg="white",
            relief="flat", padx=10, pady=6, font=("Segoe UI", 8, "bold"),
        ).pack(side="right", padx=(0, 6))
        tk.Button(
            buttons, text="USAR ENLACE TEMPORAL", command=use_temporary_tunnel,
            bg="#344454", activebackground="#405363", fg="white",
            relief="flat", padx=10, pady=6, font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        worker_url_entry.focus_set()

    def _copy_mobile_worker_publish_token(self, token: str) -> None:
        if not token:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(token)
        self.mobile_bridge_status = "Clave BRIDGE_PUBLISH_TOKEN copiada."
        if hasattr(self, "mobile_status_label"):
            self.mobile_status_label.configure(text=self.mobile_bridge_status, fg="#57d99a")

    def _mobile_status_payload(self) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        mt5_error = ""
        try:
            terminal = mt5.terminal_info() if mt5 is not None else None
            account = mt5.account_info() if mt5 is not None else None
        except Exception as exc:
            terminal = account = None
            mt5_error = f" · Error MT5: {exc}"
        if terminal is None or account is None or not bool(getattr(terminal, "connected", True)):
            return {"ok": False, "error": "MT5 desconectado en este PC", "trades": [], "updated": now}
        try:
            snapshots = self.visionarios_manager.live_status() if self.visionarios_manager else []
        except Exception as exc:
            return {"ok": False, "error": f"No se pudo leer MT5: {exc}", "trades": [], "updated": now}
        trades = []
        for session in snapshots:
            side = str(session.get("side") or "BUY").upper()
            for index, leg in enumerate(session.get("legs") or []):
                entry = float(leg.get("entry") or 0)
                market = float(leg.get("market_price") or session.get("market_price") or 0)
                sl = float(leg.get("sl") or 0)
                tp = float(leg.get("tp") or 0)
                favorable = ((market - entry) if side == "BUY" else (entry - market)) * PIPS_PER_PRICE_UNIT
                stop_pips = ((sl - entry) if side == "BUY" else (entry - sl)) * PIPS_PER_PRICE_UNIT
                be_trigger = (
                    float(leg["be"])
                    if leg.get("be_published") and leg.get("be") is not None
                    else entry + price_delta_for_pips(45) * (1 if side == "BUY" else -1)
                )
                default_cruise_floor = (
                    tp if tp > 0 else
                    entry + price_delta_for_pips(100) * (1 if side == "BUY" else -1)
                )
                cruise_floor = float(leg.get("cruise_floor") or default_cruise_floor)
                if bool(leg.get("cruise")):
                    phase = "cruise"
                elif bool(leg.get("be_done")):
                    phase = "protected"
                else:
                    phase = "active"
                status = str(leg.get("state") or "open").upper()
                trades.append({
                    "ticket": str(leg.get("ticket") or f"{session.get('session_key','')}-{index}"),
                    "session_key": str(session.get("session_key") or ""),
                    "symbol": str(session.get("symbol") or ""), "side": side,
                    "stage": str(leg.get("stage") or "initial"), "status": status,
                    "volume": float(leg.get("volume") or 0.01),
                    "entry": entry, "sl": sl, "tp": tp if phase != "cruise" else 0,
                    "be_trigger": be_trigger,
                    "market": market, "profit": float(leg.get("profit") or 0),
                    "digits": int(leg.get("digits") or session.get("digits") or 2),
                    "phase": phase, "show_entry": phase == "active",
                    "sl_label": (
                        "Piso TP señal" if phase == "cruise" and tp > 0
                        else "Piso +100 pips" if phase == "cruise"
                        else "BE (entrada)" if phase == "protected" else "SL"
                    ),
                    "tp_label": "TP de señal" if phase != "cruise" else "",
                    "pips": favorable, "stop_pips": stop_pips,
                    "be_trigger": be_trigger, "cruise_floor": cruise_floor,
                    "gap_pips": max(0.0, favorable - stop_pips),
                    "progress": 50,
                    "retrying": bool(leg.get("retrying")),
                    "retry_count": int(leg.get("retry_count") or 0),
                    "retry_at": float(leg.get("retry_at") or 0),
                })
        return {
            "ok": True, "account": str(account.login), "server": str(account.server),
            "currency": str(account.currency), "trades": trades, "updated": now,
        }

    def _serve_mobile_websocket(self, handler: BaseHTTPRequestHandler) -> None:
        key = handler.headers.get("Sec-WebSocket-Key", "")
        try:
            decoded_key = base64.b64decode(key, validate=True)
        except (ValueError, TypeError):
            decoded_key = b""
        connection_header = {
            part.strip().casefold()
            for part in handler.headers.get("Connection", "").split(",")
        }
        if (
            handler.headers.get("Upgrade", "").casefold() != "websocket"
            or "upgrade" not in connection_header
            or handler.headers.get("Sec-WebSocket-Version") != "13"
            or len(decoded_key) != 16
        ):
            handler.send_error(400, "Invalid WebSocket handshake")
            return

        accept = base64.b64encode(
            hashlib.sha1(
                (key + MOBILE_WEBSOCKET_GUID).encode("ascii"),
            ).digest(),
        ).decode("ascii")
        handler.send_response(101, "Switching Protocols")
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept)
        handler.end_headers()
        handler.close_connection = True
        self._stream_mobile_status(handler.connection)

    def _stream_mobile_status(self, connection) -> None:
        pending = bytearray()
        last_signature = None
        last_sent = time.monotonic()
        try:
            while not self.mobile_stream_stop.is_set():
                payload = self._mobile_status_payload()
                signature_payload = dict(payload)
                signature_payload.pop("updated", None)
                signature = json.dumps(
                    signature_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                now = time.monotonic()
                if signature != last_signature:
                    message = json.dumps(
                        payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    connection.sendall(_encode_mobile_websocket_frame(0x1, message))
                    last_signature = signature
                    last_sent = now
                elif now - last_sent >= MOBILE_STREAM_HEARTBEAT_SECONDS:
                    connection.sendall(
                        _encode_mobile_websocket_frame(
                            0x1,
                            b'{"type":"heartbeat"}',
                        ),
                    )
                    last_sent = now

                if not _consume_mobile_websocket_frames(connection, pending):
                    return
                self.mobile_stream_stop.wait(MOBILE_STREAM_POLL_SECONDS)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return
        except Exception:
            logging.getLogger(__name__).exception("Mobile WebSocket stream failed")
            try:
                reason = "Mobile stream unavailable".encode("utf-8")
                close_payload = struct.pack("!H", 1011) + reason
                connection.sendall(_encode_mobile_websocket_frame(0x8, close_payload))
            except OSError:
                pass
        finally:
            if self.mobile_stream_stop.is_set():
                try:
                    close_payload = struct.pack("!H", 1001) + b"PC shutting down"
                    connection.sendall(_encode_mobile_websocket_frame(0x8, close_payload))
                except OSError:
                    pass

    def _mobile_history_payload(self, page: int) -> dict:
        page_size = 100
        entries, total = self.trade_history.list_recent(
            limit=page_size, offset=page * page_size, closed_only=True,
        )
        public_fields = (
            "id", "signal_at", "group_name", "side", "symbol", "execution_status",
            "execution_reason", "trade_status", "progress", "close_reason",
            "close_type", "closed_at", "lot_size", "realized_profit",
            "realized_pips", "currency", "details", "events",
        )
        public_entries = [
            {field: entry[field] for field in public_fields}
            for entry in entries
        ]
        return {
            "ok": True,
            "entries": public_entries,
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_more": (page + 1) * page_size < total,
            "summary": self.trade_history.mobile_history_summary(),
        }

    def _start_mobile_widget_access(self) -> None:
        if self.mobile_httpd is None:
            owner = self

            class MobileHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def do_GET(self):
                    parsed_url = urlparse(self.path)
                    if parsed_url.path not in ("/api/status", "/api/history", "/api/live"):
                        self.send_error(404)
                        return
                    if not owner.mobile_token or not secrets.compare_digest(
                        self.headers.get("Authorization", ""), f"Bearer {owner.mobile_token}"
                    ):
                        self.send_error(401, "Unauthorized")
                        return
                    if parsed_url.path == "/api/live":
                        owner._serve_mobile_websocket(self)
                        return
                    if parsed_url.path == "/api/history":
                        query = parse_qs(parsed_url.query, keep_blank_values=True)
                        page_values = query.get("page", ["0"])
                        if (
                            len(page_values) != 1
                            or not re.fullmatch(r"[0-9]{1,9}", page_values[0])
                        ):
                            self.send_error(400, "Invalid history page")
                            return
                        page = int(page_values[0])
                    else:
                        page = 0
                    try:
                        payload = (
                            owner._mobile_status_payload()
                            if parsed_url.path == "/api/status"
                            else owner._mobile_history_payload(page)
                        )
                        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body)
                    except Exception:
                        self.send_error(503, "Mobile read-only API unavailable")

                def log_message(self, _fmt, *_args):
                    return

            class MobileHTTPServer(ThreadingHTTPServer):
                daemon_threads = True
                block_on_close = False

            try:
                self.mobile_httpd = MobileHTTPServer(("127.0.0.1", 8766), MobileHandler)
                threading.Thread(target=self.mobile_httpd.serve_forever, daemon=True).start()
                self.mobile_bridge_status = "API local activa · solo lectura. Buscando túnel seguro…"
            except OSError as exc:
                self.mobile_bridge_status = f"No se pudo abrir la API local: {exc}"
                return
        tunnel_exe = (
            Path(__file__).resolve().parent.parent / "OroTradeWidget" / "bridge" / "cloudflared.exe"
        )
        tunnel_cmd = str(tunnel_exe) if tunnel_exe.is_file() else shutil.which("cloudflared")
        if not tunnel_cmd:
            self.mobile_bridge_status = "API local activa, pero falta cloudflared.exe para generar el enlace HTTPS."
            return
        if self.mobile_tunnel and self.mobile_tunnel.poll() is None:
            return
        self.mobile_url = (
            self.mobile_worker_url
            if self.mobile_worker_url and self.mobile_worker_publish_token
            else ""
        )
        self.mobile_bridge_status = "API local activa · esperando enlace temporal de Cloudflare…"
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.mobile_tunnel = subprocess.Popen(
                [tunnel_cmd, "tunnel", "--url", "http://127.0.0.1:8766"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", creationflags=creation_flags,
            )
            threading.Thread(
                target=self._read_mobile_tunnel_output,
                args=(self.mobile_tunnel,),
                daemon=True,
            ).start()
        except OSError as exc:
            self.mobile_bridge_status = f"No se pudo iniciar Cloudflare Tunnel: {exc}"

    def _read_mobile_tunnel_output(self, process) -> None:
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            if process is not self.mobile_tunnel:
                return
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line, re.I)
            if match:
                self.mobile_tunnel_url = match.group(0)
                if self.mobile_worker_url and self.mobile_worker_publish_token:
                    self.mobile_url = self.mobile_worker_url
                    self.mobile_bridge_status = "Enviando el enlace nuevo a la conexión automática…"
                    threading.Thread(
                        target=self._publish_mobile_tunnel_url,
                        args=(self.mobile_tunnel_url,),
                        daemon=True,
                    ).start()
                else:
                    self.mobile_url = self.mobile_tunnel_url
                    self.mobile_bridge_status = (
                        "Enlace temporal listo · configura este enlace en OroTradeWidget."
                    )
        if process is self.mobile_tunnel and process.poll() is not None:
            self.mobile_bridge_status = "El túnel de Cloudflare se desconectó. Reinicia OroTelegramV2."

    def _publish_mobile_tunnel_url(self, tunnel_url: str) -> None:
        worker_url = self.mobile_worker_url
        publish_token = self.mobile_worker_publish_token
        if not worker_url or not publish_token:
            return
        request = Request(
            f"{worker_url}/api/register",
            data=json.dumps({"url": tunnel_url}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {publish_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "OroTelegramV2/1.0",
            },
            method="POST",
        )
        last_error = "sin respuesta"
        for attempt, delay in enumerate((0, 2, 5)):
            if (
                self.mobile_tunnel_url != tunnel_url
                or self.mobile_worker_url != worker_url
            ):
                return
            if delay:
                threading.Event().wait(delay)
            try:
                with urlopen(request, timeout=10) as response:
                    result = json.loads(response.read().decode("utf-8"))
                    if response.status != 200:
                        raise ValueError(f"Worker respondió HTTP {response.status}.")
                    if not isinstance(result, dict) or not result.get("ok"):
                        raise ValueError("Worker rechazó el registro del enlace.")
                if (
                    self.mobile_tunnel_url == tunnel_url
                    and self.mobile_worker_url == worker_url
                ):
                    self.mobile_bridge_status = (
                        "Conexión automática lista · OroTradeWidget usa la dirección estable."
                    )
                return
            except (OSError, URLError, ValueError) as exc:
                code = getattr(exc, "code", None)
                last_error = f"HTTP {code}" if code else str(getattr(exc, "reason", exc))
                if isinstance(exc, ValueError) or (code and 400 <= code < 500) or attempt == 2:
                    break
        if (
            self.mobile_tunnel_url == tunnel_url
            and self.mobile_worker_url == worker_url
        ):
            self.mobile_bridge_status = (
                f"No se pudo actualizar el enlace en el Worker ({last_error}). "
                "Revisa su URL, KV y secretos."
            )

    def _refresh_mobile_worker_registration(self) -> None:
        if not self.root.winfo_exists():
            return
        if (
            self.mobile_worker_url
            and self.mobile_worker_publish_token
            and self.mobile_tunnel_url
            and self.mobile_tunnel
            and self.mobile_tunnel.poll() is None
        ):
            threading.Thread(
                target=self._publish_mobile_tunnel_url,
                args=(self.mobile_tunnel_url,),
                daemon=True,
            ).start()
        self.root.after(
            MOBILE_WORKER_REFRESH_MS,
            self._refresh_mobile_worker_registration,
        )

    def _refresh_mobile_widget_status(self) -> None:
        if not self.root.winfo_exists():
            return
        if hasattr(self, "mobile_status_label"):
            active = bool(self.mobile_tunnel and self.mobile_tunnel.poll() is None)
            status = self.mobile_bridge_status.lower()
            connected = active and bool(self.mobile_url) and (
                "conexión automática lista" in status or "enlace temporal listo" in status
            )
            color = "#57d99a" if connected else "#e0a34a"
            self.mobile_status_label.configure(text=self.mobile_bridge_status, fg=color)
            self._set_readonly_entry(self.mobile_url_entry, self.mobile_url or "Esperando enlace HTTPS…")
            self._set_readonly_entry(self.mobile_token_entry, self.mobile_token)
        self.root.after(1000, self._refresh_mobile_widget_status)

    @staticmethod
    def _set_readonly_entry(entry, value: str) -> None:
        entry.configure(state="normal")
        if entry.get() != value:
            entry.delete(0, "end")
            entry.insert(0, value)
        entry.configure(state="readonly")

    def _copy_mobile_value(self, value: str) -> None:
        if not value:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.mobile_bridge_status = "Copiado al portapapeles."
        self.mobile_status_label.configure(text=self.mobile_bridge_status, fg="#57d99a")

    def _toggle_mobile_token_visibility(self) -> None:
        self.mobile_token_visible = not self.mobile_token_visible
        self.mobile_token_entry.configure(show="" if self.mobile_token_visible else "•")
        self.mobile_token_visibility_button.configure(
            text="OCULTAR" if self.mobile_token_visible else "MOSTRAR",
        )

    @staticmethod
    def _read_app_version() -> str:
        try:
            text = (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
        return "1.56"

    def _register_role(self, widget, role: str):
        self._theme_roles[widget] = role
        return widget

    def _build_ui(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "TCombobox", fieldbackground="#0b1211", background="#16221f",
            foreground="#edf4ef", arrowcolor="#edf4ef",
        )
        style.configure(
            "Treeview",
            background="#101817",
            fieldbackground="#101817",
            foreground="#edf4ef",
            rowheight=28,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Orders.Treeview",
            background="#101817",
            fieldbackground="#101817",
            foreground="#edf4ef",
            rowheight=30,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background="#16221f",
            foreground="#edf4ef",
            font=("Segoe UI", 8, "bold"),
        )
        style.map(
            "Treeview",
            background=[("selected", "#153629")],
            foreground=[("selected", "#edf4ef")],
        )
        style.map(
            "Orders.Treeview",
            background=[("selected", "#153629")],
            foreground=[("selected", "#edf4ef")],
        )

        # ---- Header ----
        header = self._register_role(tk.Frame(self.root, bg="#080d0c"), "window")
        header.pack(fill="x", padx=20, pady=(12, 8))

        logo = self._register_role(
            tk.Label(
                header, text="O", bg="#153629", fg="#50dea0",
                font=("Segoe UI", 15, "bold"), width=2, pady=3,
            ),
            "badge_green",
        )
        logo.pack(side="left", padx=(0, 12))

        brand = self._register_role(tk.Frame(header, bg="#080d0c"), "window")
        brand.pack(side="left")
        brand_top = self._register_role(tk.Frame(brand, bg="#080d0c"), "window")
        brand_top.pack(anchor="w")
        self._register_role(
            tk.Label(
                brand_top, text="OroTelegramV2", bg="#080d0c", fg="#edf4ef",
                font=("Segoe UI", 16, "bold"),
            ),
            "window_text",
        ).pack(side="left")
        version_text = f"v{self._read_app_version()}"
        self._register_role(
            tk.Label(
                brand_top, text=version_text, bg="#153629", fg="#50dea0",
                font=("Segoe UI", 8, "bold"), padx=6, pady=1,
            ),
            "badge_green",
        ).pack(side="left", padx=(8, 0), pady=(2, 0))
        self._register_role(
            tk.Label(
                brand, text="VISIONARIOS · LECTOR DE SEÑALES Y CONTROL MT5",
                bg="#080d0c", fg="#93a89e", font=("Segoe UI", 8, "bold"),
            ),
            "window_muted",
        ).pack(anchor="w")

        self._register_role(
            tk.Label(
                header, text="● SOLO MT5 DEMO", bg="#153629", fg="#50dea0",
                font=("Segoe UI", 8, "bold"), padx=11, pady=6,
            ),
            "badge_green",
        ).pack(side="right")
        self.theme_button = self._register_role(
            tk.Button(
                header, command=self._toggle_theme,
                text="☀ MODO CLARO" if self.theme_mode == "dark" else "☾ MODO OSCURO",
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=11, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.theme_button.pack(side="right", padx=(0, 8))

        # ---- Unified 4-tab workspace ----
        style.configure(
            "Oro.TNotebook", background="#080d0c", borderwidth=0,
            tabmargins=(0, 4, 0, 0),
        )
        style.configure(
            "Oro.TNotebook.Tab", background="#16221f", foreground="#93a89e",
            padding=(18, 9), font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Oro.TNotebook.Tab",
            background=[("selected", "#153629"), ("active", "#1e2f2a")],
            foreground=[("selected", "#50dea0"), ("active", "#edf4ef")],
        )
        self.workspace = ttk.Notebook(self.root, style="Oro.TNotebook")
        self.workspace.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        self.summary_page = self._register_role(tk.Frame(self.workspace, bg="#080d0c"), "window")
        self.orders_page = self._register_role(tk.Frame(self.workspace, bg="#080d0c"), "window")
        self.activity_page = self._register_role(tk.Frame(self.workspace, bg="#080d0c"), "window")
        self.settings_page = self._register_role(tk.Frame(self.workspace, bg="#080d0c"), "window")
        # Alias kept for compatibility with any existing references to telegram_page.
        self.telegram_page = self.settings_page
        for page, title in (
            (self.summary_page, "RESUMEN"),
            (self.orders_page, "ÓRDENES"),
            (self.activity_page, "ACTIVIDAD"),
            (self.settings_page, "AJUSTES"),
        ):
            self.workspace.add(page, text=title)

        # ---- AJUSTES (Telegram + Grupos arriba | Operación y control centro | APK abajo) ----
        self.settings_page.grid_columnconfigure(0, weight=1)
        self.settings_page.grid_rowconfigure(0, weight=1)
        self.settings_canvas = self._register_role(
            tk.Canvas(self.settings_page, bg="#080d0c", highlightthickness=0, bd=0),
            "canvas",
        )
        self.settings_scrollbar = ttk.Scrollbar(
            self.settings_page, orient="vertical", command=self.settings_canvas.yview,
        )
        self.settings_canvas.configure(yscrollcommand=self.settings_scrollbar.set)
        self.settings_canvas.grid(row=0, column=0, sticky="nsew")
        self.settings_scrollbar.grid(row=0, column=1, sticky="ns")
        self.settings_body = self._register_role(tk.Frame(self.settings_canvas, bg="#080d0c"), "window")
        self._settings_canvas_window = self.settings_canvas.create_window(
            (0, 0), window=self.settings_body, anchor="nw",
        )
        self.settings_body.bind(
            "<Configure>",
            lambda _e: self.settings_canvas.configure(scrollregion=self.settings_canvas.bbox("all")),
        )
        self.settings_canvas.bind("<Configure>", self._on_settings_canvas_configure)
        self.settings_canvas.bind("<Enter>", lambda _e: self._bind_settings_mousewheel(True))
        self.settings_canvas.bind("<Leave>", lambda _e: self._bind_settings_mousewheel(False))

        # Keep existing warning banner as requested
        warning = self._register_role(
            tk.Frame(
                self.settings_body, bg="#2f2818", highlightthickness=1,
                highlightbackground="#514126",
            ),
            "warning",
        )
        warning.pack(fill="x", padx=4, pady=(12, 10))
        self.warning_label = self._register_role(
            tk.Label(
                warning,
                text="Las señales se ejecutan sin comparar el precio actual con sus niveles. MT5 aún puede rechazar SL/TP inválidos.",
                bg="#2f2818", fg="#e5bf69", font=("Segoe UI", 8),
                anchor="w", padx=12, pady=6, wraplength=1000, justify="left",
            ),
            "warning",
        )
        self.warning_label.pack(fill="x")

        # QR login image (shown above top row only when requested)
        self.qr_view = self._register_role(tk.Label(self.settings_body, bg="#080d0c"), "window")
        self.qr_image_ref = None
        self.qr_view.pack_forget()

        # BLOQUE 1 (ARRIBA): Conexión Telegram + Grupos y lectura (compactos)
        self.settings_top_row = self._register_role(tk.Frame(self.settings_body, bg="#080d0c"), "window")
        self.settings_top_row.pack(fill="x", padx=4, pady=(0, 12))

        auth = self._register_role(
            tk.Frame(
                self.settings_top_row, bg="#101817", padx=14, pady=12,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.auth_panel = auth
        auth_head = self._register_role(tk.Frame(auth, bg="#101817"), "panel")
        auth_head.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self._register_role(
            tk.Label(
                auth_head, text="CONEXIÓN TELEGRAM", bg="#101817", fg="#edf4ef",
                font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(side="left")
        self._register_role(
            tk.Label(
                auth_head, text="Credenciales cifradas en DPAPI", bg="#101817", fg="#6f847b",
                font=("Segoe UI", 8),
            ),
            "dim",
        ).pack(side="right")

        auth_fields = self._register_role(tk.Frame(auth, bg="#101817"), "panel")
        auth_fields.grid(row=1, column=0, columnspan=3, sticky="ew")
        auth_fields.grid_columnconfigure(0, weight=2)
        auth_fields.grid_columnconfigure(1, weight=4)
        auth_fields.grid_columnconfigure(2, weight=3)
        self.api_id = self._field(auth_fields, "API ID", 0, width=12)
        self.api_hash = self._field(auth_fields, "API HASH", 1, width=26, show="•")
        self.phone = self._field(auth_fields, "TELÉFONO (+57...)", 2, width=18, pad_right=0)
        for field_widget in (self.api_id, self.api_hash, self.phone):
            self._register_role(field_widget, "field")
            self._register_role(field_widget.master, "panel")
            for sibling in field_widget.master.winfo_children():
                if sibling is not field_widget:
                    self._register_role(sibling, "muted")

        auth_actions = self._register_role(tk.Frame(auth, bg="#101817"), "panel")
        auth_actions.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.save_template_button = self._register_role(
            tk.Button(
                auth_actions, text="GUARDAR PLANTILLA", command=self.save_login_template,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.save_template_button.pack(side="left")
        self.qr_button = self._register_role(
            tk.Button(
                auth_actions, text="INICIAR CON QR", command=self.start_qr_login,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.qr_button.pack(side="left", padx=(6, 0))
        self.auth_button = self._register_role(
            tk.Button(
                auth_actions, text="CONECTAR TELEGRAM", command=self.connect,
                bg="#197a55", activebackground="#238f65", fg="#ffffff",
                activeforeground="#ffffff", relief="flat", padx=13, pady=5,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "green",
        )
        self.auth_button.pack(side="right")

        self.status = self._register_role(
            tk.Label(
                auth, text="Desconectado", bg="#101817", fg="#e5bf69",
                anchor="w", font=("Segoe UI", 8),
            ),
            "panel_text",
        )
        self.status.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 0))

        self.prompt = self._register_role(
            tk.Entry(
                auth, bg="#0b1211", fg="#edf4ef", insertbackground="#edf4ef",
                relief="flat", font=("Segoe UI", 9),
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.prompt.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0), ipady=4)
        self.prompt_button = self._register_role(
            tk.Button(
                auth, text="ENVIAR CÓDIGO / CONTRASEÑA", command=self.submit_prompt,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.prompt_button.grid(row=4, column=2, padx=(6, 0), sticky="ew", pady=(6, 0))
        self.resend_button = self._register_role(
            tk.Button(
                auth, text="SOLICITAR CÓDIGO NUEVO", command=self.resend_code,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.resend_button.grid(row=5, column=0, columnspan=3, sticky="e", pady=(6, 0))
        self.prompt.grid_remove()
        self.prompt_button.grid_remove()
        self.resend_button.grid_remove()

        self._register_role(
            tk.Label(
                auth, text="El campo de código / 2FA solo aparece cuando Telegram lo solicita.",
                bg="#101817", fg="#6f847b", anchor="w", font=("Segoe UI", 8),
            ),
            "dim",
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))
        auth.grid_columnconfigure(0, weight=1)
        auth.grid_columnconfigure(1, weight=1)
        auth.grid_columnconfigure(2, weight=1)

        # Grupos y lectura (panel compacto)
        group = self._register_role(
            tk.Frame(
                self.settings_top_row, bg="#101817", padx=14, pady=12,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.group_panel = group
        group.grid_columnconfigure(0, weight=1)
        group.grid_rowconfigure(1, weight=1)
        group_head = self._register_role(tk.Frame(group, bg="#101817"), "panel")
        group_head.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self._register_role(
            tk.Label(
                group_head, text="GRUPOS Y LECTURA",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(side="left")
        self._register_role(
            tk.Label(
                group_head, text="Ctrl / Shift para varios",
                bg="#101817", fg="#93a89e", font=("Segoe UI", 8),
            ),
            "muted",
        ).pack(side="right")
        self.group_listbox = self._register_role(
            tk.Listbox(
                group, selectmode=tk.EXTENDED, height=4, exportselection=False,
                bg="#0b1211", fg="#edf4ef", selectbackground="#153629",
                selectforeground="#50dea0", relief="flat", activestyle="none",
                font=("Segoe UI", 9), highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.group_listbox.grid(row=1, column=0, sticky="nsew")
        group_scrollbar = ttk.Scrollbar(
            group, orient="vertical", command=self.group_listbox.yview,
        )
        group_scrollbar.grid(row=1, column=1, sticky="ns")
        self.group_listbox.configure(yscrollcommand=group_scrollbar.set, state="disabled")
        self.listen_button = self._register_role(
            tk.Button(
                group, text="INICIAR\nLECTURA", command=self.toggle_listener,
                state="disabled", bg="#197a55", activebackground="#238f65",
                fg="#ffffff", activeforeground="#ffffff", relief="flat",
                padx=12, pady=6, font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "green",
        )
        self.listen_button.grid(row=1, column=2, padx=(8, 0), sticky="ns")
        self.group_modes_button = self._register_role(
            tk.Button(
                group, text="CONFIGURAR MODO: OPERABLE / SOLO LECTURA",
                command=self.configure_group_modes, state="disabled",
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.group_modes_button.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))

        # BLOQUE 2 (CENTRO): Operación y control
        controls_card = self._register_role(
            tk.Frame(
                self.settings_body, bg="#101817", padx=16, pady=14,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.controls_card = controls_card
        controls_card.pack(fill="x", padx=4, pady=(0, 12))

        ops_head = self._register_role(tk.Frame(controls_card, bg="#101817"), "panel")
        ops_head.pack(fill="x", pady=(0, 10))
        ops_title_box = self._register_role(tk.Frame(ops_head, bg="#101817"), "panel")
        ops_title_box.pack(side="left")
        self._register_role(
            tk.Label(
                ops_title_box, text="OPERACIÓN Y CONTROL",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(side="left")
        self._register_role(
            tk.Label(
                ops_title_box, text="DEMO", bg="#153629", fg="#50dea0",
                font=("Segoe UI", 8, "bold"), padx=7, pady=1,
            ),
            "badge_green",
        ).pack(side="left", padx=(8, 0))
        self.trade_status = self._register_role(
            tk.Label(
                controls_card,
                text=self.trade_executor.active_summary() if self.trade_executor else "MT5 no disponible",
                bg="#101817", fg="#e5bf69", anchor="w",
                font=("Segoe UI", 8), wraplength=900, justify="left",
            ),
            "panel_text",
        )
        self.trade_status.pack(fill="x", pady=(0, 10))

        self.mt5_row = self._register_role(tk.Frame(controls_card, bg="#101817"), "panel")
        self.mt5_row.pack(fill="x")
        sym_box = self._register_role(tk.Frame(self.mt5_row, bg="#101817"), "panel")
        self._register_role(
            tk.Label(
                sym_box, text="SÍMBOLO MT5", bg="#101817", fg="#93a89e",
                font=("Segoe UI", 8, "bold"),
            ),
            "muted",
        ).pack(anchor="w", pady=(0, 3))
        self.trade_symbol_entry = self._register_role(
            tk.Entry(
                sym_box, textvariable=self.trade_symbol_var, width=14,
                bg="#0b1211", fg="#edf4ef", insertbackground="#edf4ef",
                relief="flat", justify="center", font=("Segoe UI", 9, "bold"),
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.trade_symbol_entry.pack(fill="x", ipady=4)

        vol_box = self._register_role(tk.Frame(self.mt5_row, bg="#101817"), "panel")
        self._register_role(
            tk.Label(
                vol_box, text="LOTE POR ORDEN", bg="#101817", fg="#93a89e",
                font=("Segoe UI", 8, "bold"),
            ),
            "muted",
        ).pack(anchor="w", pady=(0, 3))
        self.trade_volume_entry = self._register_role(
            tk.Entry(
                vol_box, textvariable=self.trade_volume_var, width=8,
                bg="#0b1211", fg="#edf4ef", insertbackground="#edf4ef",
                relief="flat", justify="center", font=("Segoe UI", 9, "bold"),
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.trade_volume_entry.pack(fill="x", ipady=4)

        self.trade_button = self._register_role(
            tk.Button(
                self.mt5_row, text="ARMAR COPIA DEMO", command=self.toggle_copy,
                bg="#197a55", activebackground="#238f65", fg="#ffffff",
                activeforeground="#ffffff", relief="flat", padx=14, pady=6,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "green",
        )
        self.scheduled_signals_button = self._register_role(
            tk.Button(
                self.mt5_row, text="ENTRADAS PENDIENTES MT5",
                command=self.show_scheduled_signals,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=12, pady=6,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
                state="normal" if self.trade_executor else "disabled",
            ),
            "button",
        )
        self.screen_capture_toggle = self._register_role(
            tk.Checkbutton(
                self.mt5_row, text="Capturar escritorio al recibir mensajes",
                variable=self.screen_capture_var, command=self._toggle_screen_capture,
                bg="#101817", fg="#93a89e", activebackground="#101817",
                activeforeground="#edf4ef", selectcolor="#0b1211",
                font=("Segoe UI", 8), cursor="hand2", relief="flat",
            ),
            "muted_check",
        )
        self._mt5_cells = (
            sym_box, vol_box, self.trade_button,
            self.scheduled_signals_button, self.screen_capture_toggle,
        )

        self._register_role(tk.Frame(controls_card, bg="#1a2924", height=1), "divider").pack(fill="x", pady=12)

        # Reglas Visionarios V2 en 3 tarjetas compactas (reflow automático)
        self.rules_row = self._register_role(tk.Frame(controls_card, bg="#101817"), "panel")
        self.rules_row.pack(fill="x")

        cruise_box = self._register_role(
            tk.Frame(
                self.rules_row, bg="#0b1211", padx=12, pady=8,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field_card",
        )
        self.visionarios_cruise_toggle = self._register_role(
            tk.Checkbutton(
                cruise_box, text=self._visionarios_cruise_label(
                    bool(self.visionarios_cruise_var.get()),
                ),
                variable=self.visionarios_cruise_var,
                command=self._toggle_visionarios_cruise,
                bg="#0b1211", fg="#edf4ef", activebackground="#0b1211",
                activeforeground="#50dea0", selectcolor="#101817",
                font=("Segoe UI", 8, "bold"), cursor="hand2", relief="flat",
                anchor="w", state="normal" if self.visionarios_manager else "disabled",
            ),
            "field_check",
        )
        self.visionarios_cruise_toggle.pack(anchor="w", fill="x")
        self._register_role(
            tk.Label(
                cruise_box, text="Piso +90 y ATR(14) M5 en +100 pips",
                bg="#0b1211", fg="#6f847b", font=("Segoe UI", 8), anchor="w",
            ),
            "field_dim",
        ).pack(anchor="w", padx=(20, 0))

        entry_box = self._register_role(
            tk.Frame(
                self.rules_row, bg="#0b1211", padx=12, pady=8,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field_card",
        )
        entry_info = self._register_role(tk.Frame(entry_box, bg="#0b1211"), "field_card")
        entry_info.pack(side="left", fill="x", expand=True)
        self._register_role(
            tk.Label(
                entry_info, text="MÁX. PIPS ENTRADA INMEDIATA",
                bg="#0b1211", fg="#93a89e", font=("Segoe UI", 8, "bold"), anchor="w",
            ),
            "field_muted",
        ).pack(anchor="w")
        self._register_role(
            tk.Label(
                entry_info, text="Rango 0.0 – 15.0 pips",
                bg="#0b1211", fg="#6f847b", font=("Segoe UI", 8), anchor="w",
            ),
            "field_dim",
        ).pack(anchor="w")
        self.max_immediate_entry_pips_button = self._register_role(
            tk.Button(
                entry_box, text="APLICAR",
                command=self._save_max_immediate_entry_pips,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
                state="normal" if self.visionarios_manager else "disabled",
            ),
            "button",
        )
        self.max_immediate_entry_pips_button.pack(side="right", padx=(6, 0))
        self.max_immediate_entry_pips_spinbox = self._register_role(
            tk.Spinbox(
                entry_box, from_=0, to=15, increment=0.1,
                textvariable=self.max_immediate_entry_pips_var,
                format="%.1f", width=6, justify="center",
                bg="#101817", fg="#edf4ef", insertbackground="#edf4ef",
                buttonbackground="#16221f", relief="flat",
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 9, "bold"),
                state="normal" if self.visionarios_manager else "disabled",
            ),
            "panel_input",
        )
        self.max_immediate_entry_pips_spinbox.pack(side="right", ipady=3)

        exp_box = self._register_role(
            tk.Frame(
                self.rules_row, bg="#0b1211", padx=12, pady=8,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field_card",
        )
        exp_info = self._register_role(tk.Frame(exp_box, bg="#0b1211"), "field_card")
        exp_info.pack(side="left", fill="x", expand=True)
        self._register_role(
            tk.Label(
                exp_info, text="MÁX. PIPS CADUCIDAD PENDIENTE",
                bg="#0b1211", fg="#93a89e", font=("Segoe UI", 8, "bold"), anchor="w",
            ),
            "field_muted",
        ).pack(anchor="w")
        self._register_role(
            tk.Label(
                exp_info, text="Alejamiento en pips (def. 40.0)",
                bg="#0b1211", fg="#6f847b", font=("Segoe UI", 8), anchor="w",
            ),
            "field_dim",
        ).pack(anchor="w")
        self.pending_expiration_pips_button = self._register_role(
            tk.Button(
                exp_box, text="APLICAR",
                command=self._save_pending_expiration_pips,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
                state="normal" if self.visionarios_manager else "disabled",
            ),
            "button",
        )
        self.pending_expiration_pips_button.pack(side="right", padx=(6, 0))
        self.pending_expiration_pips_spinbox = self._register_role(
            tk.Spinbox(
                exp_box, from_=0, to=1000, increment=0.1,
                textvariable=self.pending_expiration_pips_var,
                format="%.1f", width=6, justify="center",
                bg="#101817", fg="#edf4ef", insertbackground="#edf4ef",
                buttonbackground="#16221f", relief="flat",
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 9, "bold"),
                state="normal" if self.visionarios_manager else "disabled",
            ),
            "panel_input",
        )
        self.pending_expiration_pips_spinbox.pack(side="right", ipady=3)
        self._rule_boxes = (cruise_box, entry_box, exp_box)

        self._register_role(tk.Frame(controls_card, bg="#1a2924", height=1), "divider").pack(fill="x", pady=12)

        # Bot de control remoto en Telegram
        self.remote_row = self._register_role(tk.Frame(controls_card, bg="#101817"), "panel")
        self.remote_row.pack(fill="x")
        remote_info = self._register_role(tk.Frame(self.remote_row, bg="#101817"), "panel")
        self._register_role(
            tk.Label(
                remote_info, text="BOT REMOTO TELEGRAM", bg="#101817", fg="#edf4ef",
                font=("Segoe UI", 8, "bold"), anchor="w",
            ),
            "panel_text",
        ).pack(anchor="w")
        self._register_role(
            tk.Label(
                remote_info, text="Control privado y tarjetas en vivo",
                bg="#101817", fg="#6f847b", font=("Segoe UI", 8), anchor="w",
            ),
            "dim",
        ).pack(anchor="w")
        self.control_token_entry = self._register_role(
            tk.Entry(
                self.remote_row, width=26, show="•", bg="#0b1211", fg="#edf4ef",
                insertbackground="#edf4ef", relief="flat", font=("Segoe UI", 9),
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.control_bot_button = self._register_role(
            tk.Button(
                self.remote_row, text="VINCULAR BOT", command=self.toggle_control_bot,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=12, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.control_status = self._register_role(
            tk.Label(
                controls_card, text="Control remoto desconectado.",
                bg="#101817", fg="#93a89e", anchor="w",
                font=("Segoe UI", 8), wraplength=900, justify="left",
            ),
            "muted",
        )
        self.control_status.pack(fill="x", pady=(6, 0))
        self._remote_cells = (remote_info, self.control_token_entry, self.control_bot_button)

        # BLOQUE 3 (ABAJO): Conexión APK · solo lectura
        apk_card = self._register_role(
            tk.Frame(
                self.settings_body, bg="#101817", padx=16, pady=14,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.apk_card = apk_card
        apk_card.pack(fill="x", padx=4, pady=(0, 14))
        apk_head = self._register_role(tk.Frame(apk_card, bg="#101817"), "panel")
        apk_head.pack(fill="x", pady=(0, 10))
        self._register_role(
            tk.Label(
                apk_head, text="CONEXIÓN APK · SOLO LECTURA",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(side="left")
        self._register_role(
            tk.Button(
                apk_head, text="CONFIGURAR ENLACE AUTOMÁTICO",
                command=self._configure_mobile_worker,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=12, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        ).pack(side="right")

        self.apk_fields_row = self._register_role(tk.Frame(apk_card, bg="#101817"), "panel")
        self.apk_fields_row.pack(fill="x")

        url_box = self._register_role(tk.Frame(self.apk_fields_row, bg="#101817"), "panel")
        self._register_role(
            tk.Label(
                url_box, text="URL ESTABLE DEL WORKER (OROTRADEWIDGET)",
                bg="#101817", fg="#93a89e", font=("Segoe UI", 8, "bold"), anchor="w",
            ),
            "muted",
        ).pack(anchor="w", pady=(0, 3))
        mobile_url_row = self._register_role(tk.Frame(url_box, bg="#101817"), "panel")
        mobile_url_row.pack(fill="x")
        self.mobile_url_entry = self._register_role(
            tk.Entry(
                mobile_url_row, bg="#0b1211", fg="#edf4ef", relief="flat",
                font=("Segoe UI", 9), state="readonly",
                readonlybackground="#0b1211",
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field_readonly",
        )
        self.mobile_url_entry.pack(side="left", fill="x", expand=True, ipady=4)
        self._register_role(
            tk.Button(
                mobile_url_row, text="COPIAR", command=lambda: self._copy_mobile_value(self.mobile_url),
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        ).pack(side="left", padx=(6, 0))

        token_box = self._register_role(tk.Frame(self.apk_fields_row, bg="#101817"), "panel")
        self._register_role(
            tk.Label(
                token_box, text="TOKEN DE ACCESO (MOBILE_API_TOKEN)",
                bg="#101817", fg="#93a89e", font=("Segoe UI", 8, "bold"), anchor="w",
            ),
            "muted",
        ).pack(anchor="w", pady=(0, 3))
        mobile_token_row = self._register_role(tk.Frame(token_box, bg="#101817"), "panel")
        mobile_token_row.pack(fill="x")
        self.mobile_token_entry = self._register_role(
            tk.Entry(
                mobile_token_row, bg="#0b1211", fg="#edf4ef", relief="flat",
                font=("Segoe UI", 9), show="•", state="readonly",
                readonlybackground="#0b1211",
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field_readonly",
        )
        self.mobile_token_entry.pack(side="left", fill="x", expand=True, ipady=4)
        self.mobile_token_visibility_button = self._register_role(
            tk.Button(
                mobile_token_row, text="MOSTRAR", command=self._toggle_mobile_token_visibility,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=9, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.mobile_token_visibility_button.pack(side="left", padx=(6, 0))
        self._register_role(
            tk.Button(
                mobile_token_row, text="COPIAR TOKEN", command=lambda: self._copy_mobile_value(self.mobile_token),
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        ).pack(side="left", padx=(6, 0))
        self._apk_boxes = (url_box, token_box)

        self.mobile_status_label = self._register_role(
            tk.Label(
                apk_card, text=self.mobile_bridge_status, bg="#101817", fg="#93a89e",
                anchor="w", font=("Segoe UI", 8), wraplength=900, justify="left",
            ),
            "muted",
        )
        self.mobile_status_label.pack(fill="x", pady=(8, 0))
        self._register_role(
            tk.Label(
                apk_card,
                text="Al reiniciar OroTelegramV2 se publica automáticamente la nueva URL temporal de Cloudflare en el Worker.",
                bg="#101817", fg="#6f847b", anchor="w", font=("Segoe UI", 8),
            ),
            "dim",
        ).pack(anchor="w", pady=(2, 0))

        # ---- ACTIVIDAD ----
        activity = self._register_role(
            tk.Frame(
                self.activity_page, bg="#101817", padx=14, pady=12,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.activity = activity
        activity_header = self._register_role(tk.Frame(activity, bg="#101817"), "panel")
        activity_header.pack(fill="x", pady=(0, 6))
        self._register_role(
            tk.Label(
                activity_header, text="ACTIVIDAD RECIENTE",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(side="left")
        self.activity_filter_var = tk.StringVar(value="Todos")
        self.activity_filter = self._register_role(
            tk.Button(
                activity_header, text="Todos  ▾", command=self._show_activity_filter_menu,
                bg="#0b1211", activebackground="#16221f", fg="#93a89e",
                activeforeground="#edf4ef", relief="flat", padx=10, pady=4,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.activity_filter.pack(side="right")
        self.activity_filter_menu = tk.Menu(
            self.root, tearoff=0, bg="#101817", fg="#edf4ef",
            activebackground="#153629", activeforeground="#edf4ef",
            relief="flat", borderwidth=1,
        )
        self.activity_filter_options = (
            "Todos", "Sin configurar", "Asignado a este mensaje",
            "Regla del grupo", "Conflicto", "Perfil desactivado",
        )
        for option in self.activity_filter_options:
            self.activity_filter_menu.add_command(
                label=option,
                command=lambda value=option: self._set_activity_filter(value),
            )
        self._register_role(
            tk.Label(
                activity, text="Filtra por configuración · el punto indica el estado",
                bg="#101817", fg="#93a89e", font=("Segoe UI", 8),
            ),
            "muted",
        ).pack(anchor="w", pady=(0, 6))
        activity_log = self._register_role(tk.Frame(activity, bg="#0b1211"), "field")
        activity_log.pack(fill="both", expand=True, pady=(0, 8))
        style.configure(
            "Activity.Treeview",
            background="#0b1211", fieldbackground="#0b1211",
            foreground="#edf4ef", rowheight=30, font=("Segoe UI", 9),
        )
        style.map(
            "Activity.Treeview",
            background=[("selected", "#153629")],
            foreground=[("selected", "#edf4ef")],
        )
        self.log = ttk.Treeview(
            activity_log, style="Activity.Treeview", show="tree",
            height=6, selectmode="browse",
        )
        self.log.column("#0", width=520, stretch=True)
        self.log.tag_configure("error", foreground="#edf4ef")
        self.log.tag_configure("signal", foreground="#edf4ef")
        self.log.tag_configure("message", foreground="#edf4ef")
        self.log.tag_configure("configured", foreground="#edf4ef")
        self.log.tag_configure("group_rule", foreground="#edf4ef")
        self.log.tag_configure("disabled", foreground="#edf4ef")
        activity_scroll = ttk.Scrollbar(
            activity_log, orient="vertical", command=self.log.yview,
        )
        self.log.configure(yscrollcommand=activity_scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        activity_scroll.pack(side="right", fill="y")
        self._activity_messages = {}
        self._activity_images = {}
        self._activity_filtered_out = set()

        self.activity_tools = self._register_role(tk.Frame(activity, bg="#101817"), "panel")
        self.activity_tools.pack(fill="x")
        self.activity_rule_tools = self._register_role(tk.Frame(self.activity_tools, bg="#101817"), "panel")
        self.classify_selected_sticker_button = self._register_role(
            tk.Button(
                self.activity_rule_tools, text="CLASIFICAR STICKER",
                command=self.classify_selected_sticker, state="disabled",
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=9, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.classify_selected_sticker_button.pack(side="left")
        self.configure_message_button = self._register_role(
            tk.Button(
                self.activity_rule_tools, text="CONFIGURAR MENSAJE",
                command=self.configure_selected_message, state="disabled",
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=9, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.configure_message_button.pack(side="left", padx=(6, 0))
        self.group_rules_button = self._register_role(
            tk.Button(
                self.activity_rule_tools, text="REGLAS DEL GRUPO",
                command=self.manage_selected_group_rules, state="disabled",
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=9, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.group_rules_button.pack(side="left", padx=(6, 0))
        self.classify_saved_sticker_button = self._register_role(
            tk.Button(
                self.activity_rule_tools, text="ABRIR STICKER…",
                command=self.choose_saved_sticker, bg="#16221f",
                activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#edf4ef", relief="flat", padx=9, pady=5,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        )
        self.classify_saved_sticker_button.pack(side="left", padx=(6, 0))
        self.history_button = self._register_role(
            tk.Button(
                self.activity_tools, text="HISTORIAL COMPLETO", command=self.show_history,
                bg="#197a55", activebackground="#238f65", fg="#ffffff",
                activeforeground="#ffffff", relief="flat", padx=12, pady=5,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "green",
        )

        self.detail_panel = self._register_role(
            tk.Frame(
                self.activity_page, bg="#101817", padx=14, pady=12,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self._register_role(
            tk.Label(
                self.detail_panel, text="REGISTRO DEL MENSAJE",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 9, "bold"),
            ),
            "panel_text",
        ).pack(anchor="w", pady=(0, 6))
        self.detail = self._register_role(
            tk.Text(
                self.detail_panel, height=10, bg="#0b1211", fg="#edf4ef",
                font=("Segoe UI", 9), relief="flat", wrap="word",
                borderwidth=0, padx=12, pady=10, spacing1=2,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "field",
        )
        self.detail.pack(fill="both", expand=True)
        self._set_detail(
            "Selecciona un mensaje de Actividad reciente para ver aquí su grupo, contenido, datos reconocidos y resultado.\n\n"
            "Los mensajes de texto y stickers aparecen en la actividad; las imágenes comunes se omiten."
        )
        self.log.bind("<<TreeviewSelect>>", self.show_selected)
        self.log.bind("<Double-1>", self.configure_selected_message)
        self.log.bind("<Button-3>", self._show_activity_context_menu)

        self._build_dashboard_page()
        self._build_orders_page()
        self._apply_responsive_layout(force=True)
        self.root.bind("<Configure>", self._schedule_responsive_layout, add="+")
        self._select_panel_page(self.summary_page)
        self.root.after(500, self._refresh_operations_view)

    def _on_settings_canvas_configure(self, event) -> None:
        self.settings_canvas.itemconfigure(self._settings_canvas_window, width=event.width)

    def _on_settings_mousewheel(self, event) -> None:
        if not hasattr(self, "settings_canvas") or not self.settings_canvas.winfo_exists():
            return
        if hasattr(self, "group_listbox") and event.widget is self.group_listbox:
            return
        try:
            delta = int(-1 * (event.delta / 120))
            if delta:
                self.settings_canvas.yview_scroll(delta, "units")
        except (tk.TclError, ZeroDivisionError):
            return

    def _bind_settings_mousewheel(self, enable: bool) -> None:
        if enable:
            self.root.bind_all("<MouseWheel>", self._on_settings_mousewheel)
        else:
            self.root.unbind_all("<MouseWheel>")

    def _schedule_responsive_layout(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        pending = getattr(self, "_layout_after", None)
        if pending:
            try:
                self.root.after_cancel(pending)
            except tk.TclError:
                pass
        self._layout_after = self.root.after(45, self._apply_responsive_layout)

    def _apply_responsive_layout(self, force: bool = False) -> None:
        self._layout_after = None
        if not self.root.winfo_exists():
            return
        width = max(self.root.winfo_width(), 720)
        if width <= 1:
            width = 1260
        mode = "wide" if width >= 980 else "narrow"
        content_w = max(360, width - 84)

        # Keep wrapping labels synced with the live window width
        for label, offset in (
            (getattr(self, "warning_label", None), 40),
            (getattr(self, "trade_status", None), 48),
            (getattr(self, "control_status", None), 48),
            (getattr(self, "mobile_status_label", None), 48),
            (getattr(self, "summary_trade_detail", None), 60),
            (getattr(self, "summary_status", None), 60),
        ):
            if label is not None and label.winfo_exists():
                self._safe_widget_configure(label, wraplength=max(240, content_w - offset))

        if not force and mode == self._layout_mode:
            return
        self._layout_mode = mode

        # --- AJUSTES: Top row (Telegram + Grupos) ---
        for child in (self.auth_panel, self.group_panel):
            child.grid_forget()
        if mode == "wide":
            self.settings_top_row.grid_columnconfigure(0, weight=7, uniform="top_pair")
            self.settings_top_row.grid_columnconfigure(1, weight=5, uniform="top_pair")
            self.auth_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=0)
            self.group_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=0)
        else:
            self.settings_top_row.grid_columnconfigure(0, weight=1, uniform="")
            self.settings_top_row.grid_columnconfigure(1, weight=0, uniform="")
            self.auth_panel.grid(row=0, column=0, sticky="ew", padx=0, pady=(0, 10))
            self.group_panel.grid(row=1, column=0, sticky="ew", padx=0, pady=0)

        # --- AJUSTES: MT5 row ---
        sym_box, vol_box, trade_btn, sched_btn, capture_chk = self._mt5_cells
        for w in self._mt5_cells:
            w.grid_forget()
        for col in range(5):
            self.mt5_row.grid_columnconfigure(col, weight=0)
        if mode == "wide":
            self.mt5_row.grid_columnconfigure(0, weight=2)
            self.mt5_row.grid_columnconfigure(1, weight=1)
            self.mt5_row.grid_columnconfigure(4, weight=2)
            sym_box.grid(row=0, column=0, sticky="ew", padx=(0, 8))
            vol_box.grid(row=0, column=1, sticky="ew", padx=(0, 8))
            trade_btn.grid(row=0, column=2, sticky="sew", padx=(0, 8))
            sched_btn.grid(row=0, column=3, sticky="sew", padx=(0, 12))
            capture_chk.grid(row=0, column=4, sticky="se")
        else:
            self.mt5_row.grid_columnconfigure(0, weight=2)
            self.mt5_row.grid_columnconfigure(1, weight=1)
            self.mt5_row.grid_columnconfigure(2, weight=2)
            sym_box.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))
            vol_box.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(0, 8))
            trade_btn.grid(row=0, column=2, sticky="sew", pady=(0, 8))
            sched_btn.grid(row=1, column=0, columnspan=2, sticky="w", padx=(0, 8))
            capture_chk.grid(row=1, column=2, sticky="e")

        # --- AJUSTES: Reglas Visionarios V2 ---
        for w in self._rule_boxes:
            w.grid_forget()
        for col in range(3):
            self.rules_row.grid_columnconfigure(col, weight=0, uniform="")
        if mode == "wide":
            for col in range(3):
                self.rules_row.grid_columnconfigure(col, weight=1, uniform="rules")
            self._rule_boxes[0].grid(row=0, column=0, sticky="nsew", padx=(0, 6))
            self._rule_boxes[1].grid(row=0, column=1, sticky="nsew", padx=6)
            self._rule_boxes[2].grid(row=0, column=2, sticky="nsew", padx=(6, 0))
        else:
            self.rules_row.grid_columnconfigure(0, weight=1)
            self._rule_boxes[0].grid(row=0, column=0, sticky="ew", pady=(0, 6))
            self._rule_boxes[1].grid(row=1, column=0, sticky="ew", pady=(0, 6))
            self._rule_boxes[2].grid(row=2, column=0, sticky="ew")

        # --- AJUSTES: Bot remoto ---
        remote_info, token_entry, bot_btn = self._remote_cells
        for w in self._remote_cells:
            w.grid_forget()
        for col in range(3):
            self.remote_row.grid_columnconfigure(col, weight=0)
        if mode == "wide":
            self.remote_row.grid_columnconfigure(1, weight=1)
            remote_info.grid(row=0, column=0, sticky="w", padx=(0, 12))
            token_entry.grid(row=0, column=1, sticky="ew", ipady=4, padx=(0, 8))
            bot_btn.grid(row=0, column=2, sticky="e")
        else:
            self.remote_row.grid_columnconfigure(0, weight=1)
            remote_info.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
            token_entry.grid(row=1, column=0, sticky="ew", ipady=4, padx=(0, 8))
            bot_btn.grid(row=1, column=1, sticky="e")

        # --- AJUSTES: Conexión APK ---
        for w in self._apk_boxes:
            w.grid_forget()
        self.apk_fields_row.grid_columnconfigure(0, weight=0, uniform="")
        self.apk_fields_row.grid_columnconfigure(1, weight=0, uniform="")
        if mode == "wide":
            self.apk_fields_row.grid_columnconfigure(0, weight=1, uniform="apk")
            self.apk_fields_row.grid_columnconfigure(1, weight=1, uniform="apk")
            self._apk_boxes[0].grid(row=0, column=0, sticky="ew", padx=(0, 8))
            self._apk_boxes[1].grid(row=0, column=1, sticky="ew", padx=(8, 0))
        else:
            self.apk_fields_row.grid_columnconfigure(0, weight=1)
            self._apk_boxes[0].grid(row=0, column=0, sticky="ew", pady=(0, 8))
            self._apk_boxes[1].grid(row=1, column=0, sticky="ew")

        # --- RESUMEN: KPIs (4 cols wide, 2x2 narrow) + bottom row ---
        for card in self.summary_kpi_frames:
            card.grid_forget()
        for col in range(4):
            self.summary_kpi_row.grid_columnconfigure(col, weight=0, uniform="")
        if mode == "wide":
            for col in range(4):
                self.summary_kpi_row.grid_columnconfigure(col, weight=1, uniform="kpi")
                self.summary_kpi_frames[col].grid(
                    row=0, column=col, sticky="nsew",
                    padx=(0 if col == 0 else 6, 0 if col == 3 else 6),
                )
        else:
            for col in range(2):
                self.summary_kpi_row.grid_columnconfigure(col, weight=1, uniform="kpi")
            for idx, card in enumerate(self.summary_kpi_frames):
                card.grid(
                    row=idx // 2, column=idx % 2, sticky="nsew",
                    padx=(0 if idx % 2 == 0 else 6, 0 if idx % 2 == 1 else 6),
                    pady=(0 if idx < 2 else 8, 0),
                )

        self.summary_focus_card.grid_forget()
        self.summary_bottom_row.grid_columnconfigure(0, weight=1)
        self.summary_bottom_row.grid_rowconfigure(0, weight=1)
        self.summary_focus_card.grid(row=0, column=0, sticky="nsew")

        # --- ACTIVIDAD: split pane + wrapping action bar ---
        self.activity.grid_forget()
        self.detail_panel.grid_forget()
        for col in range(2):
            self.activity_page.grid_columnconfigure(col, weight=0, uniform="")
        for row in range(2):
            self.activity_page.grid_rowconfigure(row, weight=0)
        if mode == "wide":
            self.activity_page.grid_columnconfigure(0, weight=3, uniform="activity")
            self.activity_page.grid_columnconfigure(1, weight=2, uniform="activity")
            self.activity_page.grid_rowconfigure(0, weight=1)
            self.activity.grid(row=0, column=0, sticky="nsew", padx=(4, 6), pady=12)
            self.detail_panel.grid(row=0, column=1, sticky="nsew", padx=(6, 4), pady=12)
            self.activity_rule_tools.pack_forget()
            self.history_button.pack_forget()
            self.activity_rule_tools.pack(side="left")
            self.history_button.pack(side="right")
        else:
            self.activity_page.grid_columnconfigure(0, weight=1)
            self.activity_page.grid_rowconfigure(0, weight=3)
            self.activity_page.grid_rowconfigure(1, weight=2)
            self.activity.grid(row=0, column=0, sticky="nsew", padx=4, pady=(12, 6))
            self.detail_panel.grid(row=1, column=0, sticky="nsew", padx=4, pady=(6, 12))
            self.activity_rule_tools.pack_forget()
            self.history_button.pack_forget()
            self.activity_rule_tools.pack(anchor="w", pady=(0, 6))
            self.history_button.pack(anchor="e")

    def _select_panel_page(self, page) -> None:
        if hasattr(self, "workspace") and self.workspace.winfo_exists():
            self.workspace.select(page)

    def _build_dashboard_page(self) -> None:
        page = self.summary_page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(3, weight=1)
        self._register_role(
            tk.Label(
                page, text="CENTRO DE CONTROL", bg="#080d0c", fg="#93a89e",
                font=("Segoe UI", 8, "bold"),
            ),
            "window_muted",
        ).grid(row=0, column=0, sticky="w", padx=4, pady=(14, 2))
        self._register_role(
            tk.Label(
                page, text="Operaciones y seguimiento", bg="#080d0c", fg="#edf4ef",
                font=("Segoe UI", 19, "bold"),
            ),
            "window_text",
        ).grid(row=1, column=0, sticky="w", padx=4, pady=(0, 12))

        self.summary_kpi_row = self._register_role(tk.Frame(page, bg="#080d0c"), "window")
        self.summary_kpi_row.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 12))

        cards = (
            ("ÓRDENES ACTIVAS", "Posiciones abiertas", "00", "panel_text", "summary_active_value"),
            ("PROGRAMADAS", "Pendientes en MT5", "00", "amber_value", "summary_pending_value"),
            ("P/L ABIERTO", "Cuenta MT5 · moneda local", "$0.00", "accent_value", "summary_profit_value"),
            ("ESTADO MT5", "Terminal y puente", "COMPROBANDO", "muted", "summary_connection_value"),
        )
        color_map = {
            "panel_text": "#edf4ef",
            "amber_value": "#e5bf69",
            "accent_value": "#50dea0",
            "muted": "#93a89e",
        }
        kpi_frames = []
        for idx, (heading, detail, initial, role, attribute) in enumerate(cards):
            card = self._register_role(
                tk.Frame(
                    self.summary_kpi_row, bg="#101817", padx=16, pady=14,
                    highlightthickness=1, highlightbackground="#243731",
                ),
                "panel",
            )
            self._register_role(
                tk.Label(
                    card, text=heading, bg="#101817", fg="#93a89e",
                    font=("Segoe UI", 8, "bold"),
                ),
                "muted",
            ).pack(anchor="w")
            value = self._register_role(
                tk.Label(
                    card, text=initial, bg="#101817", fg=color_map[role],
                    font=("Segoe UI", 22 if idx < 3 else 15, "bold"),
                ),
                role,
            )
            setattr(self, attribute, value)
            value.pack(anchor="w", pady=(6, 2))
            self._register_role(
                tk.Label(
                    card, text=detail, bg="#101817", fg="#6f847b",
                    font=("Segoe UI", 8),
                ),
                "dim",
            ).pack(anchor="w")
            kpi_frames.append(card)
        self.summary_kpi_frames = tuple(kpi_frames)

        self.summary_bottom_row = self._register_role(tk.Frame(page, bg="#080d0c"), "window")
        self.summary_bottom_row.grid(row=3, column=0, sticky="nsew", padx=4, pady=(0, 8))

        focus = self._register_role(
            tk.Frame(
                self.summary_bottom_row, bg="#101817", padx=20, pady=18,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        self.summary_focus_card = focus
        self._register_role(
            tk.Label(
                focus, text="SEGUIMIENTO EN VIVO", bg="#101817", fg="#93a89e",
                font=("Segoe UI", 9, "bold"),
            ),
            "muted",
        ).pack(anchor="w")
        self.summary_trade_title = self._register_role(
            tk.Label(
                focus, text="Sin operaciones activas ni programadas",
                bg="#101817", fg="#edf4ef", font=("Segoe UI", 17, "bold"),
                anchor="w", justify="left",
            ),
            "panel_text",
        )
        self.summary_trade_title.pack(anchor="w", pady=(10, 6))
        self.summary_trade_detail = self._register_role(
            tk.Label(
                focus, text="Conecta MT5 para ver el estado de tus órdenes.",
                bg="#101817", fg="#93a89e", font=("Segoe UI", 10),
                anchor="w", justify="left", wraplength=600,
            ),
            "muted",
        )
        self.summary_trade_detail.pack(anchor="w")
        self.summary_status = self._register_role(
            tk.Label(
                focus, text="Los datos de ejemplo no sustituyen el estado de MT5.",
                bg="#101817", fg="#6f847b", font=("Segoe UI", 9),
                anchor="w", justify="left", wraplength=600,
            ),
            "dim",
        )
        self.summary_status.pack(anchor="w", pady=(22, 0))

    def _build_orders_page(self) -> None:
        page = self.orders_page
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(2, weight=1)
        header = self._register_role(tk.Frame(page, bg="#080d0c"), "window")
        header.grid(row=0, column=0, sticky="ew", padx=4, pady=(14, 10))
        title_box = self._register_role(tk.Frame(header, bg="#080d0c"), "window")
        title_box.pack(side="left")
        self._register_role(
            tk.Label(
                title_box, text="ÓRDENES MT5", bg="#080d0c", fg="#93a89e",
                font=("Segoe UI", 8, "bold"),
            ),
            "window_muted",
        ).pack(anchor="w")
        self._register_role(
            tk.Label(
                title_box, text="Activas y programadas", bg="#080d0c", fg="#edf4ef",
                font=("Segoe UI", 19, "bold"),
            ),
            "window_text",
        ).pack(anchor="w")

        toolbar = self._register_role(tk.Frame(page, bg="#080d0c"), "window")
        toolbar.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 8))
        self.order_filter_var = tk.StringVar(value="Todas")
        self.order_filter_buttons = {}
        for name in ("Todas", "Activas", "Programadas"):
            active = name == "Todas"
            button = self._register_role(
                tk.Button(
                    toolbar, text=name.upper(),
                    command=lambda selected=name: self._set_order_filter(selected),
                    bg="#153629" if active else "#16221f",
                    activebackground="#153629",
                    fg="#50dea0" if active else "#93a89e",
                    activeforeground="#50dea0", relief="flat", padx=14, pady=6,
                    highlightthickness=1, highlightbackground="#243731",
                    font=("Segoe UI", 8, "bold"), cursor="hand2",
                ),
                "badge_green" if active else "button",
            )
            button.pack(side="left", padx=(0, 6))
            self.order_filter_buttons[name] = button
        self._register_role(
            tk.Button(
                toolbar, text="↻ ACTUALIZAR", command=self._refresh_operations_now,
                bg="#16221f", activebackground="#1e2f2a", fg="#edf4ef",
                activeforeground="#50dea0", relief="flat", padx=14, pady=6,
                highlightthickness=1, highlightbackground="#243731",
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "button",
        ).pack(side="right")

        table_card = self._register_role(
            tk.Frame(
                page, bg="#101817", padx=12, pady=12,
                highlightthickness=1, highlightbackground="#243731",
            ),
            "panel",
        )
        table_card.grid(row=2, column=0, sticky="nsew", padx=4, pady=(0, 8))
        table_card.grid_columnconfigure(0, weight=1)
        table_card.grid_rowconfigure(0, weight=1)
        columns = ("symbol", "side", "volume", "entry", "market", "phase", "result", "state")
        self.orders_tree = self._register_role(
            ttk.Treeview(
                table_card, columns=columns, show="headings", selectmode="browse",
                style="Orders.Treeview",
            ),
            "tree",
        )
        for key, title, width in (
            ("symbol", "PAR", 125), ("side", "LADO", 85), ("volume", "LOTE", 75),
            ("entry", "ENTRADA", 110), ("market", "MERCADO", 110),
            ("phase", "FASE", 115), ("result", "P/L · PIPS", 160),
            ("state", "ESTADO", 120),
        ):
            self.orders_tree.heading(key, text=title)
            self.orders_tree.column(key, width=width, minwidth=70, anchor="center", stretch=True)
        self.orders_tree.tag_configure("open", foreground="#50dea0")
        self.orders_tree.tag_configure("pending", foreground="#e5bf69")
        self.orders_tree.tag_configure("waiting", foreground="#93a89e")
        vertical = ttk.Scrollbar(table_card, orient="vertical", command=self.orders_tree.yview)
        horizontal = ttk.Scrollbar(table_card, orient="horizontal", command=self.orders_tree.xview)
        self.orders_tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.orders_tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.orders_tree.bind("<<TreeviewSelect>>", self._on_order_selection)

        footer = self._register_role(tk.Frame(table_card, bg="#101817"), "panel")
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.scheduled_signals_status = self._register_role(
            tk.Label(
                footer, text="Cargando estado de MT5…", bg="#101817", fg="#93a89e",
                anchor="w", font=("Segoe UI", 9),
            ),
            "muted",
        )
        self.scheduled_signals_status.pack(side="left", fill="x", expand=True)
        self.cancel_selected_order_button = self._register_role(
            tk.Button(
                footer, text="CANCELAR PENDIENTE",
                command=self._cancel_selected_scheduled_signal, state="disabled",
                bg="#2f2818", activebackground="#4b4128", fg="#e5bf69",
                activeforeground="#edf4ef", relief="flat", padx=12, pady=6,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "warning",
        )
        self.cancel_selected_order_button.pack(side="right", padx=(6, 0))
        self._register_role(
            tk.Button(
                footer, text="CANCELAR TODAS",
                command=self._cancel_all_scheduled_signals,
                bg="#4f2229", activebackground="#702f39", fg="#f07886",
                activeforeground="#ffffff", relief="flat", padx=12, pady=6,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
            ),
            "danger_soft",
        ).pack(side="right")
        self._order_session_by_iid = {}
        self._order_state_by_iid = {}
        self.scheduled_signals_window = page

    def _select_order_filter(self, selected: str) -> None:
        self.order_filter_var.set(selected)
        colors = self._theme_colors()
        for name, button in self.order_filter_buttons.items():
            active = name == selected
            self._theme_roles[button] = "badge_green" if active else "button"
            button.configure(
                bg=colors["selected"] if active else colors["control"],
                fg=colors["green_text"] if active else colors["muted"],
            )
        self._refresh_operations_now()

    def _set_order_filter(self, selected: str) -> None:
        self._select_order_filter(selected)

    def _on_order_selection(self, _event=None) -> None:
        selection = self.orders_tree.selection() if hasattr(self, "orders_tree") else ()
        selected = selection[0] if selection else None
        can_cancel = bool(
            selected and self._order_state_by_iid.get(selected) == "pending"
            and self._order_session_by_iid.get(selected)
        )
        self.cancel_selected_order_button.configure(
            state="normal" if can_cancel else "disabled",
        )

    def _refresh_operations_now(self) -> None:
        pending = getattr(self, "_operations_refresh_after", None)
        if pending:
            try:
                self.root.after_cancel(pending)
            except tk.TclError:
                pass
        self._operations_refresh_after = None
        self._refresh_operations_view()

    def _refresh_operations_view(self) -> None:
        self._operations_refresh_after = None
        if not self.root.winfo_exists() or not hasattr(self, "orders_tree"):
            return
        colors = self._theme_colors()
        try:
            snapshots = self.visionarios_manager.live_status() if self.visionarios_manager else []
        except Exception as exc:
            message = f"No se pudo leer el estado de MT5: {exc}"
            self.scheduled_signals_status.configure(text=message, fg=colors["red_text"])
            self.summary_connection_value.configure(text="ERROR MT5", fg=colors["red_text"])
            self.summary_status.configure(text=message, fg=colors["red_text"])
            self._operations_refresh_after = self.root.after(2000, self._refresh_operations_view)
            return

        rows = []
        active_count = 0
        pending_count = 0
        total_profit = 0.0
        for snapshot in snapshots:
            for index, leg in enumerate(snapshot.get("legs") or []):
                state = str(leg.get("state") or "waiting")
                if state not in {"open", "pending", "waiting"}:
                    continue
                if state == "open":
                    active_count += 1
                    profit = leg.get("profit")
                    if profit is not None:
                        total_profit += float(profit)
                else:
                    pending_count += 1
                phase = (
                    "CRUCERO" if leg.get("cruise")
                    else "BE (entrada)" if leg.get("be_done")
                    else "REENTRADA" if leg.get("stage") == "reentry"
                    else "SL / BE"
                )
                digits = max(0, min(8, int(leg.get("digits") or snapshot.get("digits") or 2)))
                entry = leg.get("entry")
                market = leg.get("market_price", snapshot.get("market_price"))
                price_text = lambda value: "—" if value is None else f"{float(value):.{digits}f}"
                result = (
                    f"{float(leg['profit']):+.2f} {snapshot.get('currency') or 'USD'}"
                    if state == "open" and leg.get("profit") is not None
                    else f"{float(leg.get('pips') or leg.get('distance_pips') or 0):+.1f} pips"
                )
                iid = f"{snapshot.get('session_key', '')}:{leg.get('ticket', index)}:{index}"
                rows.append({
                    "iid": iid,
                    "session_key": str(snapshot.get("session_key") or ""),
                    "state": state,
                    "values": (
                        str(snapshot.get("symbol") or "—"),
                        str(snapshot.get("side") or "—"),
                        f"{float(leg.get('volume') or 0):g}",
                        price_text(entry),
                        price_text(market),
                        phase,
                        result,
                        {"open": "ABIERTA", "pending": "PROGRAMADA", "waiting": "EN ESPERA"}[state],
                    ),
                })

        tree = self.orders_tree
        selected = tree.selection()
        for item in tree.get_children():
            tree.delete(item)
        self._order_session_by_iid.clear()
        self._order_state_by_iid.clear()
        filter_value = self.order_filter_var.get()
        for row in rows:
            if filter_value == "Activas" and row["state"] != "open":
                continue
            if filter_value == "Programadas" and row["state"] == "open":
                continue
            tree.insert("", "end", iid=row["iid"], values=row["values"], tags=(row["state"],))
            self._order_session_by_iid[row["iid"]] = row["session_key"]
            self._order_state_by_iid[row["iid"]] = row["state"]
        for iid in selected:
            if tree.exists(iid):
                tree.selection_set(iid)
        self._on_order_selection()

        self.summary_active_value.configure(text=f"{active_count:02d}")
        self.summary_pending_value.configure(text=f"{pending_count:02d}")
        currency = next((str(item.get("currency") or "USD") for item in snapshots), "USD")
        self.summary_profit_value.configure(text=f"{total_profit:+.2f} {currency}")
        mt5_error = ""
        try:
            terminal = mt5.terminal_info() if mt5 is not None else None
            account = mt5.account_info() if mt5 is not None else None
        except Exception as exc:
            terminal = account = None
            mt5_error = f" · Error MT5: {exc}"
        connected = bool(terminal and account and getattr(terminal, "connected", True))
        self.summary_connection_value.configure(
            text="CONECTADO" if connected else "DESCONECTADO",
            fg=colors["green_text"] if connected else colors["amber_text"],
        )
        if rows:
            lead = rows[0]
            self.summary_trade_title.configure(
                text=f"{lead['values'][0]} · {lead['values'][1]} · {lead['values'][7]}",
            )
            self.summary_trade_detail.configure(
                text=f"Entrada {lead['values'][3]}  ·  Mercado {lead['values'][4]}  ·  "
                     f"{lead['values'][5]}  ·  {lead['values'][6]}",
            )
        else:
            self.summary_trade_title.configure(text="Sin operaciones activas ni programadas")
            self.summary_trade_detail.configure(
                text="Las nuevas operaciones y órdenes pendientes aparecerán aquí.",
            )
        connection_text = (
            "MT5 conectado" if connected else "MT5 desconectado"
        ) + (" · Telegram leyendo" if self.listener_active else " · Telegram detenido") + mt5_error
        self.summary_status.configure(
            text=connection_text,
            fg=colors["red_text"] if mt5_error else colors["muted"],
        )
        if not self.visionarios_manager:
            self.scheduled_signals_status.configure(
                text="Gestor de operaciones no disponible.", fg=colors["amber_text"],
            )
        elif not rows:
            self.scheduled_signals_status.configure(
                text="No hay órdenes activas ni programadas en MT5.", fg=colors["muted"],
            )
        else:
            self.scheduled_signals_status.configure(
                text=f"{active_count} activa(s) · {pending_count} programada(s) o en espera.",
                fg=colors["muted"],
            )
        self._operations_refresh_after = self.root.after(2000, self._refresh_operations_view)

    def _activity_status_color(self, status: str) -> tuple[str, str]:
        colors = self._theme_colors()
        if status == "one_off":
            return "#173F8A", "#173F8A"
        if status == "group_rule":
            return colors["green_text"], colors["green_text"]
        if status == "conflict":
            return colors["red_text"], colors["red_text"]
        if status == "profile_disabled":
            return "", colors["amber_text"]
        return colors["muted"], colors["muted"]

    def _make_activity_image(self, msg: dict):
        """Create a status dot, optionally paired with the sticker thumbnail."""
        if Image is None or ImageDraw is None or ImageTk is None:
            return None
        status = msg.get("configuration_status", "unconfigured")
        fill, outline = self._activity_status_color(status)
        try:
            dot = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
            draw = ImageDraw.Draw(dot)
            outline_rgb = tuple(int(outline[i:i + 2], 16) for i in (1, 3, 5))
            draw.ellipse((2, 2, 9, 9), outline=outline_rgb, width=2)
            if fill:
                fill_rgb = tuple(int(fill[i:i + 2], 16) for i in (1, 3, 5))
                draw.ellipse((4, 4, 7, 7), fill=fill_rgb)
            media_path = msg.get("path")
            if msg.get("is_sticker") and media_path and Path(media_path).is_file():
                with Image.open(media_path) as source:
                    preview = source.convert("RGBA")
                preview.thumbnail((22, 22))
                image = Image.new("RGBA", (38, 24), (0, 0, 0, 0))
                image.alpha_composite(dot, (0, 6))
                image.alpha_composite(preview, (15, (24 - preview.height) // 2))
            else:
                image = Image.new("RGBA", (14, 24), (0, 0, 0, 0))
                image.alpha_composite(dot, (1, 6))
            return ImageTk.PhotoImage(image)
        except (OSError, ValueError):
            return None

    def _show_activity_filter_menu(self) -> None:
        try:
            self.activity_filter_menu.tk_popup(
                self.activity_filter.winfo_rootx(),
                self.activity_filter.winfo_rooty() + self.activity_filter.winfo_height(),
            )
        finally:
            self.activity_filter_menu.grab_release()

    def _set_activity_filter(self, selected: str) -> None:
        self.activity_filter_var.set(selected)
        label = "Todos" if selected == "Todos" else selected
        if len(label) > 23:
            label = label[:20] + "…"
        self.activity_filter.configure(text=f"{label}  ▾")
        self._refresh_activity_filter()

    def _refresh_activity_filter(self, _event=None) -> None:
        selected = self.activity_filter_var.get()
        status_by_filter = {
            "Sin configurar": "unconfigured",
            "Asignado a este mensaje": "one_off",
            "Regla del grupo": "group_rule",
            "Conflicto": "conflict",
            "Perfil desactivado": "profile_disabled",
        }
        wanted = status_by_filter.get(selected)
        for item_id, msg in self._activity_messages.items():
            if not self.log.exists(item_id):
                continue
            matches = wanted is None or msg.get("configuration_status") == wanted
            if matches:
                self.log.move(item_id, "", "end")
                self._activity_filtered_out.discard(item_id)
            else:
                self.log.detach(item_id)
                self._activity_filtered_out.add(item_id)

    @staticmethod
    def _load_theme_mode() -> str:
        try:
            saved = json.loads(UI_PREFERENCES_FILE.read_text(encoding="utf-8"))
            return "light" if saved.get("theme") == "light" else "dark"
        except (OSError, ValueError, TypeError, AttributeError):
            return "dark"

    @staticmethod
    def _load_screen_capture_preference() -> bool:
        try:
            saved = json.loads(UI_PREFERENCES_FILE.read_text(encoding="utf-8"))
            return bool(saved.get("capture_desktop_on_message", False))
        except (OSError, ValueError, TypeError, AttributeError):
            return False

    def _save_ui_preferences(self) -> None:
        try:
            saved = json.loads(UI_PREFERENCES_FILE.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                saved = {}
        except (OSError, ValueError, TypeError):
            saved = {}
        saved["theme"] = self.theme_mode
        saved["capture_desktop_on_message"] = bool(self.screen_capture_var.get())
        APP_DIR.mkdir(parents=True, exist_ok=True)
        UI_PREFERENCES_FILE.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    def _toggle_screen_capture(self) -> None:
        self.screen_capture_enabled = bool(self.screen_capture_var.get())
        try:
            self._save_ui_preferences()
        except OSError as exc:
            self.events.put(("trade_status", f"No pude guardar la preferencia de capturas: {exc}"))

    @staticmethod
    def _visionarios_cruise_label(enabled: bool) -> str:
        return f"MODO CRUCERO (+100 PIPS): {'ACTIVADO' if enabled else 'DESACTIVADO'}"

    def _set_visionarios_cruise_control(self, enabled: bool) -> None:
        self.visionarios_cruise_var.set(bool(enabled))
        self.visionarios_cruise_toggle.configure(
            text=self._visionarios_cruise_label(bool(enabled)),
        )

    def _toggle_visionarios_cruise(self) -> None:
        if not self.visionarios_manager:
            return
        enabled = bool(self.visionarios_cruise_var.get())
        try:
            self.visionarios_manager.set_cruise_enabled(enabled)
        except OSError as exc:
            self._set_visionarios_cruise_control(
                self.visionarios_manager.cruise_enabled,
            )
            self.events.put(("trade_status", f"No pude guardar el modo crucero: {exc}"))
            return
        self._set_visionarios_cruise_control(enabled)
        self.events.put((
            "trade_status",
            f"MODO CRUCERO {'ACTIVADO' if enabled else 'DESACTIVADO'} · "
            "la opción se aplicará cuando cada operación alcance +100 pips.",
        ))

    def _save_max_immediate_entry_pips(self) -> None:
        if not self.visionarios_manager:
            return
        try:
            value = self.visionarios_manager.set_max_immediate_entry_pips(
                self.max_immediate_entry_pips_var.get(),
            )
        except ValueError as exc:
            value = self.visionarios_manager.max_immediate_entry_pips
            self.max_immediate_entry_pips_var.set(f"{value:.1f}")
            self.events.put(("trade_status", str(exc)))
            return
        except OSError as exc:
            value = self.visionarios_manager.max_immediate_entry_pips
            self.max_immediate_entry_pips_var.set(f"{value:.1f}")
            self.events.put((
                "trade_status", f"No pude guardar el máximo de entrada inmediata: {exc}",
            ))
            return
        self.max_immediate_entry_pips_var.set(f"{value:.1f}")
        self.events.put((
            "trade_status",
            f"Máximo de entrada inmediata actualizado a {value:.1f} pips. "
            "Se aplicará a las próximas decisiones de entrada.",
        ))

    def _save_pending_expiration_pips(self) -> None:
        if not self.visionarios_manager:
            return
        try:
            value = self.visionarios_manager.set_pending_expiration_pips(
                self.pending_expiration_pips_var.get(),
            )
        except ValueError as exc:
            value = self.visionarios_manager.pending_expiration_pips
            self.pending_expiration_pips_var.set(f"{value:.1f}")
            self.events.put(("trade_status", str(exc)))
            return
        except OSError as exc:
            value = self.visionarios_manager.pending_expiration_pips
            self.pending_expiration_pips_var.set(f"{value:.1f}")
            self.events.put((
                "trade_status", f"No pude guardar el vencimiento de pendientes: {exc}",
            ))
            return
        self.pending_expiration_pips_var.set(f"{value:.1f}")
        self.events.put((
            "trade_status",
            f"Vencimiento de entradas pendientes actualizado a {value:.1f} pips.",
        ))

    @staticmethod
    def _capture_desktop(chat_id: int, message_id: int, is_edit: bool = False) -> str:
        if ImageGrab is None:
            raise RuntimeError("Pillow ImageGrab no está disponible; instala/actualiza Pillow.")
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        stamp = now.strftime("%Y-%m-%d_%H-%M-%S")
        millis = now.microsecond // 1000
        suffix = "_edit" if is_edit else ""
        target = MEDIA_DIR / f"{stamp}_{millis:03d}_{int(chat_id)}_{int(message_id)}{suffix}.png"
        ImageGrab.grab(all_screens=True).save(target, format="PNG")
        return str(target)

    def _schedule_screen_capture(self, chat_id: int, message_id: int, is_edit: bool = False) -> None:
        if not self.screen_capture_enabled:
            return

        async def capture():
            try:
                await asyncio.to_thread(self._capture_desktop, chat_id, message_id, is_edit)
            except Exception as exc:
                self.events.put(("trade_status", f"No se pudo guardar la captura del escritorio: {exc}"))

        asyncio.create_task(capture())

    def _theme_colors(self) -> dict[str, str]:
        if self.theme_mode == "light":
            return {
                "window": "#F1F4F6", "panel": "#FFFFFF", "field": "#F6F8FA",
                "control": "#E8EDF1", "control_hover": "#DCE4EA",
                "border": "#CDD6DE", "divider": "#E2E8ED",
                "text": "#16212A", "muted": "#5C6975", "dim": "#7B8894",
                "selected": "#DCF3E8", "green": "#137A4A",
                "green_text": "#0F7648", "red": "#A6333E", "red_soft": "#FBE6E8",
                "red_text": "#A6333E", "amber": "#FFF3D1", "amber_text": "#8A5A00",
                "blue_text": "#246B9A", "input_text": "#16212A",
                "selection_text": "#0F7648", "tree_heading": "#E8EDF1",
            }
        return {
            "window": "#080D0C", "panel": "#101817", "field": "#0B1211",
            "control": "#16221F", "control_hover": "#1E2F2A",
            "border": "#243731", "divider": "#1A2924",
            "text": "#EDF4EF", "muted": "#93A89E", "dim": "#6F847B",
            "selected": "#153629", "green": "#197A55",
            "green_text": "#50DEA0", "red": "#702F39", "red_soft": "#4F2229",
            "red_text": "#F07886", "amber": "#2F2818", "amber_text": "#E5BF69",
            "blue_text": "#88B8FF", "input_text": "#EDF4EF",
            "selection_text": "#EDF4EF", "tree_heading": "#16221F",
        }

    def _infer_theme_role(self, widget) -> str:
        widget_class = widget.winfo_class()
        if widget is self.root or widget_class == "Toplevel":
            return "window"
        try:
            background = str(widget.cget("bg")).lower()
        except tk.TclError:
            background = ""
        background_roles = {
            "#10151b": "window", "#18212a": "panel", "#111820": "field",
            "#202a34": "field", "#303943": "border",
            "#514126": "border", "#2c2518": "warning", "#19382f": "green",
            "#197a55": "green", "#238f65": "green", "#8d3540": "red",
            "#344454": "button", "#405363": "button",
            "#080d0c": "window", "#101817": "panel", "#141f1c": "button",
            "#0b1211": "field", "#16221f": "button", "#1e2f2a": "button",
            "#243731": "border", "#283a33": "border", "#1a2924": "divider",
            "#153629": "badge_green", "#16382b": "badge_green",
            "#2f2818": "warning", "#322c1b": "warning", "#4f2229": "danger_soft",
        }
        if widget_class in {"Entry", "Text", "Listbox"}:
            return "field"
        if widget_class == "Treeview":
            return "tree"
        if widget_class == "Button":
            return background_roles.get(background, "button")
        if widget_class in {"Frame", "Labelframe", "TFrame", "Toplevel"}:
            return background_roles.get(background, "panel")
        if widget_class == "Label":
            return background_roles.get(background, "panel")
        return background_roles.get(background, "panel")

    def _register_theme_tree(self, widget) -> None:
        try:
            self._theme_roles.setdefault(widget, self._infer_theme_role(widget))
            children = widget.winfo_children()
        except tk.TclError:
            return
        for child in children:
            self._register_theme_tree(child)

    @staticmethod
    def _safe_widget_configure(widget, **options) -> None:
        for option, value in options.items():
            try:
                widget.configure(**{option: value})
            except tk.TclError:
                continue

    def _apply_theme_to(self, widget, register: bool = False) -> None:
        colors = self._theme_colors()
        if register:
            self._register_theme_tree(widget)
        try:
            descendants = widget.winfo_children()
            widget_class = widget.winfo_class()
        except tk.TclError:
            return

        role = self._theme_roles.get(widget, self._infer_theme_role(widget))
        self._theme_roles[widget] = role
        background_key = {
            "window": "window", "window_text": "window", "window_muted": "window",
            "canvas": "window", "panel": "panel", "panel_text": "panel",
            "panel_input": "panel", "muted": "panel", "dim": "panel",
            "muted_check": "panel", "amber_value": "panel",
            "accent_value": "panel", "field": "field", "field_readonly": "field",
            "field_card": "field", "field_muted": "field", "field_dim": "field",
            "field_check": "field", "button": "control", "green": "green",
            "red": "red", "danger_soft": "red_soft", "warning": "amber",
            "badge_green": "selected", "border": "border", "divider": "divider",
            "tree": "panel",
        }.get(role, "panel")
        options = {"bg": colors[background_key], "highlightbackground": colors["border"]}
        if widget_class in {"Entry", "Text", "Listbox", "Label", "Button", "Checkbutton", "Spinbox", "Treeview", "Toplevel", "Tk"}:
            options["fg"] = colors["text"]
        if role in {"muted", "window_muted", "field_muted", "muted_check"}:
            options["fg"] = colors["muted"]
        elif role in {"dim", "field_dim"}:
            options["fg"] = colors["dim"]
        elif role == "badge_green" or role == "accent_value":
            options["fg"] = colors["green_text"]
        elif role == "amber_value" or role == "warning":
            options["fg"] = colors["amber_text"]
        elif role == "danger_soft":
            options["fg"] = colors["red_text"]
        elif role == "green" or role == "red":
            options["fg"] = "#FFFFFF"
        if role == "field_readonly":
            options["readonlybackground"] = colors["field"]
        if role in {"field", "field_readonly", "panel_input"}:
            options["highlightcolor"] = colors["green_text"]
        if widget_class == "Label" and role not in {
            "muted", "window_muted", "field_muted", "dim", "field_dim",
            "badge_green", "accent_value", "amber_value", "warning", "danger_soft",
        }:
            try:
                old_fg = str(widget.cget("fg")).lower()
            except tk.TclError:
                old_fg = ""
            semantic = {
                "#57d99a": colors["green_text"], "#50dea0": colors["green_text"],
                "#ff7777": colors["red_text"], "#f07886": colors["red_text"],
                "#e0a34a": colors["amber_text"], "#e5bf69": colors["amber_text"],
                "#67b8ff": colors["blue_text"], "#88b8ff": colors["blue_text"],
                "#137a4a": colors["green_text"], "#0f7648": colors["green_text"],
                "#a6333e": colors["red_text"], "#8a5a00": colors["amber_text"],
                "#246b9a": colors["blue_text"],
            }
            if old_fg in semantic:
                options["fg"] = semantic[old_fg]
        self._safe_widget_configure(widget, **options)

        if widget_class in {"Entry", "Text", "Spinbox"}:
            self._safe_widget_configure(widget, insertbackground=colors["text"])
        if widget_class == "Spinbox":
            self._safe_widget_configure(widget, buttonbackground=colors["control"])
        if widget_class == "Listbox":
            self._safe_widget_configure(
                widget, selectbackground=colors["selected"],
                selectforeground=colors["green_text"],
            )
        if widget_class in {"Button", "Checkbutton"}:
            active_bg = colors["control_hover"] if role == "button" else colors[background_key]
            self._safe_widget_configure(
                widget, activebackground=active_bg,
                activeforeground=options.get("fg", colors["text"]),
            )
            if widget_class == "Checkbutton":
                self._safe_widget_configure(widget, selectcolor=colors["field"])

        for child in descendants:
            self._apply_theme_to(child, register=register)

        if widget is self.root:
            style = ttk.Style()
            style.configure(
                "TCombobox", fieldbackground=colors["field"],
                background=colors["control"], foreground=colors["text"],
                arrowcolor=colors["text"],
            )
            for tree_style in ("Treeview", "Activity.Treeview", "Orders.Treeview"):
                tree_bg = colors["field"] if tree_style == "Activity.Treeview" else colors["panel"]
                style.configure(
                    tree_style, background=tree_bg,
                    fieldbackground=tree_bg, foreground=colors["text"],
                    rowheight=30 if tree_style in {"Activity.Treeview", "Orders.Treeview"} else 28,
                    font=("Segoe UI", 9),
                )
                style.map(
                    tree_style,
                    background=[("selected", colors["selected"])],
                    foreground=[("selected", colors["text"])],
                )
            style.configure(
                "Treeview.Heading", background=colors["tree_heading"],
                foreground=colors["text"], font=("Segoe UI", 8, "bold"),
            )
            style.configure(
                "Oro.TNotebook", background=colors["window"], borderwidth=0,
                tabmargins=(0, 4, 0, 0),
            )
            style.configure(
                "Oro.TNotebook.Tab", background=colors["control"],
                foreground=colors["muted"], padding=(18, 9),
                font=("Segoe UI", 9, "bold"),
            )
            style.map(
                "Oro.TNotebook.Tab",
                background=[("selected", colors["selected"]), ("active", colors["control_hover"])],
                foreground=[("selected", colors["green_text"]), ("active", colors["text"])],
            )
            style.configure(
                "Vertical.TScrollbar", background=colors["control"],
                troughcolor=colors["panel"], arrowcolor=colors["muted"],
            )
            style.configure(
                "Horizontal.TScrollbar", background=colors["control"],
                troughcolor=colors["panel"], arrowcolor=colors["muted"],
            )
            if hasattr(self, "orders_tree") and self.orders_tree.winfo_exists():
                self.orders_tree.tag_configure("open", foreground=colors["green_text"])
                self.orders_tree.tag_configure("pending", foreground=colors["amber_text"])
                self.orders_tree.tag_configure("waiting", foreground=colors["muted"])
            if hasattr(self, "activity_filter_menu"):
                self.activity_filter_menu.configure(
                    bg=colors["panel"], fg=colors["text"],
                    activebackground=colors["selected"],
                    activeforeground=colors["text"],
                )
            if hasattr(self, "detail"):
                self.detail.tag_configure(
                    "meta", foreground=colors["muted"], font=("Segoe UI", 8),
                )
                self.detail.tag_configure(
                    "section", foreground=colors["green_text"],
                    font=("Segoe UI", 9, "bold"), spacing1=7, spacing3=2,
                )
                self.detail.tag_configure(
                    "accent", foreground=colors["blue_text"],
                    font=("Segoe UI", 9, "bold"),
                )
            if hasattr(self, "log"):
                for tag in ("error", "signal", "message", "configured", "group_rule", "disabled"):
                    self.log.tag_configure(tag, foreground=colors["text"])
            if self.history_tree and self.history_tree.winfo_exists():
                self.history_tree.tag_configure("ignored", foreground=colors["red_text"])
                self.history_tree.tag_configure("executed", foreground=colors["green_text"])
            if hasattr(self, "theme_button"):
                self.theme_button.configure(
                    text="☀ MODO CLARO" if self.theme_mode == "dark" else "☾ MODO OSCURO",
                )

    def _toggle_theme(self) -> None:
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        self._apply_theme_to(self.root, register=True)
        for item_id, msg in self._activity_messages.items():
            icon = self._make_activity_image(msg)
            self.log.item(item_id, image=icon)
            if icon is not None:
                self._activity_images[item_id] = icon
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            UI_PREFERENCES_FILE.write_text(
                json.dumps({
                    "theme": self.theme_mode,
                    "capture_desktop_on_message": bool(self.screen_capture_var.get()),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _theme_mapped_window(self, event) -> None:
        try:
            window = event.widget.winfo_toplevel()
            key = str(window)
            if window is self.root or key in self._themed_windows:
                return
            self._themed_windows.add(key)
            window.after_idle(
                lambda current=window: self._apply_theme_to(current, register=True)
                if current.winfo_exists() else None
            )
        except tk.TclError:
            return

    @staticmethod
    def _field(parent, label, col, width=20, show=None, pad_right=8):
        cell = tk.Frame(parent, bg="#101817")
        cell.grid(row=0, column=col, padx=(0, pad_right), sticky="nsew")
        tk.Label(
            cell, text=label, bg="#101817", fg="#93a89e",
            anchor="w", font=("Segoe UI", 8, "bold"),
        ).pack(anchor="w", pady=(0, 3))
        field = tk.Entry(
            cell, width=width, show=show, bg="#0b1211", fg="#edf4ef",
            insertbackground="#edf4ef", relief="flat", font=("Segoe UI", 9),
            highlightthickness=1, highlightbackground="#243731",
        )
        field.pack(fill="x", ipady=4)
        return field

    def _restore_login_template(self) -> None:
        if load_login_template is None:
            return
        try:
            saved = load_login_template()
            if not saved:
                return
            self.api_id.insert(0, saved["api_id"])
            self.api_hash.insert(0, saved["api_hash"])
            self.phone.insert(0, saved["phone"])
            self.status.configure(text="Plantilla local descifrada para este usuario de Windows", fg="#57d99a")
        except Exception as exc:
            self.status.configure(text=f"No pude abrir la plantilla local: {exc}", fg="#ff7777")

    def save_login_template(self) -> None:
        if save_login_template is None:
            self.status.configure(text="No está disponible el cifrado local de Windows.", fg="#ff7777")
            return
        api_id = self.api_id.get().strip()
        api_hash = self.api_hash.get().strip()
        phone = self.phone.get().strip()
        try:
            int(api_id)
            if not api_hash or not phone:
                raise ValueError
            save_login_template(api_id, api_hash, phone)
            self.status.configure(text="Plantilla guardada cifrada en este usuario de Windows.", fg="#57d99a")
        except ValueError:
            self.status.configure(text="Completa API ID, API HASH y teléfono antes de guardar.", fg="#ff7777")
        except Exception as exc:
            self.status.configure(text=f"No se pudo guardar la plantilla cifrada: {exc}", fg="#ff7777")

    def _restore_control_bot_config(self) -> None:
        if load_control_bot_config is None:
            self.control_status.configure(
                text="El almacenamiento del bot de control no está disponible.",
                fg="#ff7777",
            )
            return
        try:
            self.control_config = load_control_bot_config()
        except Exception as exc:
            self.control_status.configure(text=f"No pude abrir el acceso del control remoto: {exc}", fg="#ff7777")
            return
        if self.control_config:
            self.control_status.configure(text="Bot de control guardado cifrado en este usuario de Windows.")
        else:
            self.control_status.configure(text="Bot de control no vinculado.", fg="#e0a34a")

    def _start_saved_control_bot(self) -> None:
        if not self.control_config:
            return
        token = self.control_config["token"]
        user_id = self.control_config["authorized_user_id"]
        pairing_code = secrets.token_urlsafe(9) if user_id is None else None
        self._start_control_bot_service(token, user_id, pairing_code)

    def toggle_control_bot(self) -> None:
        if self.control_task and not self.control_task.done():
            if not messagebox.askyesno(
                "Desvincular control remoto",
                "Se detendrá el bot de control y se eliminará su token guardado en este PC. ¿Continuar?",
            ):
                return
            if delete_control_bot_config:
                try:
                    delete_control_bot_config()
                except Exception as exc:
                    self.control_status.configure(text=f"No pude borrar el token cifrado: {exc}", fg="#ff7777")
                    return
            self.control_task.cancel()
            self.control_task = None
            self.control_bot = None
            self.control_config = None
            self.control_bot_button.configure(text="VINCULAR BOT")
            self.control_status.configure(text="Control remoto detenido y desvinculado.", fg="#e0a34a")
            return
        if self.control_config and (
            self.control_task is None or self.control_task.done()
        ):
            retry = self.control_task is None or messagebox.askyesno(
                "Control remoto detenido",
                "¿Reintentar el bot? Pulsa No para eliminar el token guardado en este PC.",
            )
            if retry:
                user_id = self.control_config["authorized_user_id"]
                pairing_code = secrets.token_urlsafe(9) if user_id is None else None
                self._start_control_bot_service(
                    self.control_config["token"], user_id, pairing_code,
                )
            else:
                try:
                    if delete_control_bot_config:
                        delete_control_bot_config()
                except Exception as exc:
                    self.control_status.configure(text=f"No pude borrar el token cifrado: {exc}", fg="#ff7777")
                    return
                self.control_config = None
                self.control_task = None
                self.control_bot = None
                self.control_bot_button.configure(text="VINCULAR BOT")
                self.control_status.configure(text="Control remoto desvinculado.", fg="#e0a34a")
            return

        token = self.control_token_entry.get().strip()
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
            messagebox.showwarning("Token inválido", "Pega el token completo generado por @BotFather.")
            return
        if save_control_bot_config is None:
            messagebox.showerror("No disponible", "El token cifrado del control remoto requiere Windows y DPAPI.")
            return
        pairing_code = secrets.token_urlsafe(9)
        try:
            save_control_bot_config(token, None)
            self.control_config = {"token": token, "authorized_user_id": None}
        except Exception as exc:
            self.control_status.configure(text=f"No pude guardar el token cifrado: {exc}", fg="#ff7777")
            return
        self.control_token_entry.delete(0, "end")
        self._start_control_bot_service(token, None, pairing_code)

    def _start_control_bot_service(
        self, token: str, authorized_user_id: int | None, pairing_code: str | None,
    ) -> None:
        if self.loop is None:
            self.control_status.configure(text="El servicio de eventos aún no está listo. Intenta de nuevo.", fg="#ff7777")
            self.root.after(
                200,
                lambda: self._start_control_bot_service(token, authorized_user_id, pairing_code),
            )
            return
        self.control_bot = TelegramControlBot(
            token=token,
            dispatch=self._dispatch_control_request,
            on_status=lambda text: self.events.put(("control_status", text)),
            on_paired=self._save_paired_control_bot,
            authorized_user_id=authorized_user_id,
            pairing_code=pairing_code,
        )
        self.control_health_alert_marker = None
        self.control_task = asyncio.run_coroutine_threadsafe(self.control_bot.run(), self.loop)
        self.control_bot_button.configure(text="DETENER Y DESVINCULAR")
        if pairing_code:
            self.control_status.configure(
                text=f"Abre el chat privado del bot y envía /pair {pairing_code} (válido 10 minutos).",
                fg="#e0a34a",
            )
        else:
            self.control_status.configure(text="Conectando el control remoto…", fg="#e0a34a")

    def _save_paired_control_bot(self, token: str, user_id: int) -> None:
        if save_control_bot_config is None:
            raise RuntimeError("No está disponible el almacenamiento cifrado de Windows.")
        save_control_bot_config(token, user_id)
        self.events.put(("control_paired", user_id))

    def _refresh_control_bot_health(self) -> None:
        control_config = getattr(self, "control_config", None)
        bot = getattr(self, "control_bot", None)
        task = getattr(self, "control_task", None)
        status = getattr(self, "control_status", None)
        if not control_config or bot is None or task is None or status is None:
            return

        if task.done():
            marker = ("stopped", id(bot))
            if self.control_health_alert_marker != marker:
                log_event("telegram_control_task_stopped")
                status.configure(
                    text="El servicio del bot de control se detuvo. Revisa el error o reinténtalo.",
                    fg="#ff7777",
                )
                button = getattr(self, "control_bot_button", None)
                if button is not None:
                    button.configure(text="REINTENTAR CONTROL")
                self.control_health_alert_marker = marker
            return

        now = time.monotonic()
        last_error = getattr(bot, "last_poll_error_at", None)
        if last_error is not None and now - last_error <= CONTROL_POLL_STALE_SECONDS:
            return
        last_poll = (
            getattr(bot, "last_poll_at", None)
            or getattr(bot, "started_at", None)
            or getattr(bot, "created_at", None)
        )
        if last_poll is not None and now - last_poll > CONTROL_POLL_STALE_SECONDS:
            marker = ("stale", last_poll)
            if self.control_health_alert_marker != marker:
                log_event(
                    "telegram_control_poll_stale",
                    stale_seconds=int(now - last_poll),
                )
                status.configure(
                    text=(
                        "El sondeo del bot de control lleva más de "
                        f"{int(CONTROL_POLL_STALE_SECONDS)} s sin responder. "
                        "Puede haberse detenido o estar en conflicto."
                    ),
                    fg="#ff7777",
                )
                self.control_health_alert_marker = marker
        else:
            self.control_health_alert_marker = None

    def _dispatch_control_request(self, action: str, data: dict) -> concurrent.futures.Future:
        future: concurrent.futures.Future = concurrent.futures.Future()
        self.events.put(("control_request", {"action": action, "data": data, "future": future}))
        return future

    def _handle_control_request(self, action: str, data: dict) -> dict:
        if action == "daily_report":
            report_date = str(data.get("date") or "")
            try:
                report = self.trade_history.daily_report_data(report_date)
            except (OSError, ValueError, sqlite3.Error) as exc:
                return {"ok": False, "text": f"No se pudo leer el historial diario: {exc}"}
            return {"ok": True, "report": report}
        if action == "status":
            selected_indices = self.group_listbox.curselection()
            selected_names = [self.dialogs[index].name for index in selected_indices]
            groups = ", ".join(selected_names[:10]) or "ninguno"
            if len(selected_names) > 10:
                groups += f" y {len(selected_names) - 10} más"
            connected = bool(self.client and self.client.is_connected())
            operation = (self.visionarios_manager.active_summary()
                         if self.visionarios_manager else "Gestor Visionarios no disponible")
            return {"text": (
                f"Telegram: {'conectado' if connected else 'desconectado'}\n"
                f"Lectura: {'activa' if self.listener_active else 'detenida'}\n"
                f"Grupos seleccionados: {groups}\n"
                f"Copia DEMO: {'armada' if self.copy_armed else 'pausada'}\n"
                f"Modo Crucero: {'activado' if self.visionarios_manager and self.visionarios_manager.cruise_enabled else 'desactivado'}\n"
                f"Máximo entrada inmediata: {self.visionarios_manager.max_immediate_entry_pips if self.visionarios_manager else 9.0:.1f} pips\n"
                f"Caducidad de pendientes: {self.visionarios_manager.pending_expiration_pips if self.visionarios_manager else 40.0:.1f} pips\n"
                f"Símbolo/lote: {self.trade_symbol_var.get()} / {self.trade_volume_var.get()}\n"
                f"Operación: {operation}"
            )}
        if action == "cruise_mode_state":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            enabled = self.visionarios_manager.cruise_enabled
            return {
                "ok": True, "cruise_enabled": enabled,
                "text": f"Modo Crucero {'activado' if enabled else 'desactivado'}.",
            }
        if action == "set_cruise_mode":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            enabled = data.get("enabled")
            if not isinstance(enabled, bool):
                return {"ok": False, "text": "El estado del modo Crucero no es válido."}
            self.visionarios_manager.set_cruise_enabled(enabled)
            self._set_visionarios_cruise_control(enabled)
            return {
                "ok": True, "cruise_enabled": enabled,
                "text": (
                    f"Modo Crucero {'activado' if enabled else 'desactivado'}. "
                    "La opción se aplicará cuando cada operación alcance +100 pips."
                ),
            }
        if action == "entry_pips_state":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            maximum = self.visionarios_manager.max_immediate_entry_pips
            return {
                "ok": True, "max_immediate_entry_pips": maximum,
                "text": f"Máximo de entrada inmediata: {maximum:.1f} pips.",
            }
        if action == "set_entry_pips":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            try:
                maximum = self.visionarios_manager.set_max_immediate_entry_pips(
                    data.get("value"),
                )
            except ValueError as exc:
                return {
                    "ok": False,
                    "max_immediate_entry_pips": self.visionarios_manager.max_immediate_entry_pips,
                    "text": str(exc),
                }
            self.max_immediate_entry_pips_var.set(f"{maximum:.1f}")
            return {
                "ok": True, "max_immediate_entry_pips": maximum,
                "text": f"Máximo de entrada inmediata actualizado a {maximum:.1f} pips.",
            }
        if action == "pending_expiration_pips_state":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            expiration = self.visionarios_manager.pending_expiration_pips
            return {
                "ok": True, "pending_expiration_pips": expiration,
                "text": f"Vencimiento de entradas pendientes: {expiration:.1f} pips.",
            }
        if action == "set_pending_expiration_pips":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible."}
            try:
                expiration = self.visionarios_manager.set_pending_expiration_pips(
                    data.get("value"),
                )
            except ValueError as exc:
                return {
                    "ok": False,
                    "pending_expiration_pips": self.visionarios_manager.pending_expiration_pips,
                    "text": str(exc),
                }
            self.pending_expiration_pips_var.set(f"{expiration:.1f}")
            return {
                "ok": True, "pending_expiration_pips": expiration,
                "text": f"Vencimiento de entradas pendientes actualizado a {expiration:.1f} pips.",
            }
        if action == "trade_details":
            return {"text": self.visionarios_manager.active_summary()
                    if self.visionarios_manager else "Gestor Visionarios no disponible."}
        if action == "live_trade_status":
            if not self.visionarios_manager:
                return {"ok": False, "text": "Gestor de señales no disponible.", "signals": []}
            return {"ok": True, "signals": self.visionarios_manager.live_status()}
        if action == "scheduled_signals":
            signals = self.visionarios_manager.pending_rows() if self.visionarios_manager else []
            return {"ok": True, "signals": signals, "text": f"Señales programadas: {len(signals)}."}
        if action == "cancel_scheduled_signal":
            session_key = str(data.get("session_key") or "")
            result = self.visionarios_manager.cancel_pending_session(session_key) if self.visionarios_manager else "Gestor Visionarios no disponible."
            return {"ok": "Cancelé" in result, "text": result}
        if action == "cancel_all_scheduled_signals":
            result = self.visionarios_manager.cancel_all_pending() if self.visionarios_manager else "Gestor Visionarios no disponible."
            return {"ok": "Cancelé" in result, "text": result}
        if action == "recent_messages":
            messages = getattr(self, "message_data", [])[-10:]
            if not messages:
                return {"text": "Todavía no hay mensajes recibidos en esta sesión del lector."}
            lines = ["Últimos mensajes recibidos:"]
            for message in messages:
                if message.get("tp_hit"):
                    summary = f"TP{message['tp_hit']} HIT"
                elif message.get("signal"):
                    signal = message["signal"]
                    targets = _format_signal_targets(signal) or str(signal["tp"])
                    stop = signal.get("entry_sl", signal.get("sl", "—"))
                    entry = signal.get("entry", signal.get("entry_low", "—"))
                    summary = f"{signal['direction']} · entrada {entry} · TP {targets} · SL {stop}"
                elif message.get("sticker_action"):
                    summary = f"Sticker {message['sticker_action']}"
                else:
                    summary = (message.get("text") or "[mensaje sin texto]").replace("\n", " ")[:120]
                lines.append(f"{message['date']} [{message['chat_name']}]: {summary}")
            return {"text": "\n".join(lines)[:3800]}
        if action == "trade_history":
            page = max(0, int(data.get("page", 0)))
            page_size = 6
            entries, total = self.trade_history.list_recent(
                limit=page_size, offset=page * page_size,
            )
            return {
                "entries": entries,
                "page": page,
                "page_size": page_size,
                "has_more": (page + 1) * page_size < total,
            }
        if action == "balance":
            return {"summary": self.trade_history.get_balance_summary()}
        if action == "balance_history":
            page = max(0, int(data.get("page", 0)))
            page_size = 7
            entries, total = self.trade_history.list_balance_history(
                limit=page_size, offset=page * page_size,
            )
            return {
                "entries": entries,
                "page": page,
                "page_size": page_size,
                "has_more": (page + 1) * page_size < total,
                "initialized": self.trade_history.get_balance_summary() is not None,
            }
        if action == "reading_state":
            selected_indices = self.group_listbox.curselection()
            return {
                "active": self.listener_active,
                "connected": bool(self.client and self.client.is_connected()),
                "selected": [self.dialogs[index].name for index in selected_indices],
            }
        if action == "groups_state":
            selected = set(self.group_listbox.curselection())
            return {
                "connected": bool(self.client and self.client.is_connected()),
                "active": self.listener_active,
                "groups": [
                    {"name": dialog.name, "selected": index in selected}
                    for index, dialog in enumerate(self.dialogs)
                ],
            }
        if action == "toggle_group":
            if self.listener_active:
                return {"text": "Detén la lectura antes de cambiar los grupos."}
            index = int(data.get("index", -1))
            if index < 0 or index >= len(self.dialogs):
                return {"text": "Ese grupo ya no está disponible. Actualiza la lista desde la ventana."}
            selected = set(self.group_listbox.curselection())
            if index in selected:
                self.group_listbox.selection_clear(index)
                text = f"Grupo quitado: {self.dialogs[index].name}"
            else:
                self.group_listbox.selection_set(index)
                text = f"Grupo seleccionado: {self.dialogs[index].name}"
            self.selected_dialogs = [self.dialogs[i] for i in self.group_listbox.curselection()]
            return {"text": text}
        if action == "toggle_listener":
            if not self.client or not self.client.is_connected():
                return {"text": "Conecta primero la cuenta de Telegram desde OroTelegram."}
            if self.listener_active:
                busy = bool(self.visionarios_manager and self.visionarios_manager.is_busy)
                if busy and not data.get("confirmed"):
                    return {
                        "confirmation": "stop",
                        "text": "Hay una secuencia activa o una entrada pendiente. Dejaré de leer Telegram; el control de TP y Crucero seguirá activo mientras OroTelegramV2 permanezca abierto.",
                    }
                asyncio.run_coroutine_threadsafe(self._stop_listener(), self.loop)
                return {"text": "Deteniendo la lectura. La supervisión de las operaciones actuales continuará mientras OroTelegramV2 esté abierto."}
            indices = self.group_listbox.curselection()
            if not indices:
                return {"text": "Selecciona primero uno o varios grupos desde el módulo Grupos."}
            self.selected_dialogs = [self.dialogs[index] for index in indices]
            asyncio.run_coroutine_threadsafe(self._start_listener(), self.loop)
            return {"text": "Iniciando lectura para los grupos seleccionados."}
        if action == "copy_state":
            sequence = self.visionarios_manager.active_summary() if self.visionarios_manager else "Gestor no disponible"
            return {
                "armed": self.copy_armed,
                "symbol": self.trade_symbol_var.get(),
                "volume": self.trade_volume_var.get(),
                "sequence": sequence,
            }
        if action == "arm_copy":
            if self.copy_armed:
                return {"ok": True, "text": "La copia ya está armada."}
            success, result = self._arm_copy()
            return {"ok": success, "text": result}
        if action == "pause_copy":
            return {"text": self._pause_copy()}
        if action == "set_volume":
            if self.copy_armed:
                return {"text": "Pausa la copia antes de cambiar el lote."}
            try:
                volume = float(str(data.get("value", "")).replace(",", "."))
                if not math.isfinite(volume) or volume <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return {"text": "Lote no válido. Usa un número mayor que 0, por ejemplo /lot 0.01."}
            self.trade_volume_var.set(f"{volume:g}")
            self.active_trade_volume = volume
            return {"text": f"Lote por orden actualizado a {volume:g}. Se validará con MT5 al armar la copia."}
        if action == "set_symbol":
            if self.copy_armed:
                return {"text": "Pausa la copia antes de cambiar el símbolo."}
            symbol = str(data.get("value", "")).strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", symbol):
                return {"text": "Símbolo no válido. Ejemplo: /symbol XAUUSD-VIP."}
            self.trade_symbol_var.set(symbol)
            self.active_trade_symbol = symbol
            return {"text": f"Símbolo actualizado a {symbol}. Se validará con MT5 al armar la copia."}
        return {"text": "Acción no reconocida."}

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.loop = loop
        if self.visionarios_manager and self.visionarios_manager.is_busy:
            self.mt5_monitor_task = loop.create_task(self._poll_market_tp_loop())
        loop.run_forever()

    def connect(self) -> None:
        if TelegramClient is None:
            messagebox.showerror("Falta Telethon", "Ejecuta setup.ps1 para instalar los componentes de Telegram.")
            return
        try:
            api_id = int(self.api_id.get().strip())
            api_hash = self.api_hash.get().strip()
            phone = self.phone.get().strip()
            if not api_hash or not phone:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Datos incompletos", "Escribe el API ID, API HASH y tu teléfono con prefijo internacional.")
            return
        self.auth_button.configure(state="disabled", text="CONECTANDO…")
        if self.loop is None:
            self.auth_button.configure(state="normal", text="CONECTAR TELEGRAM")
            self.status.configure(text="Preparando conexión… intenta de nuevo en un momento", fg="#e0a34a")
            return
        asyncio.run_coroutine_threadsafe(self._connect_async(api_id, api_hash, phone), self.loop)

    def start_qr_login(self) -> None:
        if TelegramClient is None or qrcode is None or ImageTk is None:
            messagebox.showerror("Falta el componente QR", "Cierra OroTelegramV2 y vuelve a ejecutar setup.ps1 para instalar el lector QR.")
            return
        try:
            api_id = int(self.api_id.get().strip())
            api_hash = self.api_hash.get().strip()
            if not api_hash:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Datos incompletos", "Escribe el API ID y API HASH de tu aplicación Telegram.")
            return
        self.qr_button.configure(state="disabled", text="PREPARANDO QR…")
        if self.loop is None:
            self.qr_button.configure(state="normal", text="INICIAR CON QR")
            return
        asyncio.run_coroutine_threadsafe(self._qr_login_async(api_id, api_hash), self.loop)

    async def _qr_login_async(self, api_id: int, api_hash: str) -> None:
        try:
            if self.client is None:
                self.client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
                await self.client.connect()
            if await self.client.is_user_authorized():
                await self._load_dialogs()
                return
            qr_login = await self.client.qr_login()
            self.events.put(("qr", qr_login.url))
            while True:
                try:
                    await qr_login.wait()
                    await self._load_dialogs()
                    return
                except asyncio.TimeoutError:
                    qr_login = await qr_login.recreate()
                    self.events.put(("qr", qr_login.url))
        except SessionPasswordNeededError:
            self.events.put(("prompt", {
                "message": "Confirma el acceso en Telegram y luego ingresa tu contraseña de verificación en dos pasos.",
                "kind": "password",
            }))
        except Exception as exc:
            self.events.put(("error", f"No se pudo iniciar con QR: {exc}"))

    async def _connect_async(self, api_id: int, api_hash: str, phone: str) -> None:
        try:
            self.client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
            await self.client.connect()
            if not await self.client.is_user_authorized():
                sent = await self.client.send_code_request(phone)
                delivery = self._code_delivery(sent)
                self.events.put(("prompt", {
                    "message": f"Telegram solicitó el código por: {delivery}. Revisa esa app o bandeja.",
                    "kind": "code",
                }))
                self.phone_value = phone
                return
            await self._load_dialogs()
        except Exception as exc:
            self.events.put(("error", f"No se pudo conectar: {exc}"))

    def submit_prompt(self) -> None:
        value = self.prompt.get().strip()
        if not value:
            return
        self.prompt.delete(0, "end")
        self.prompt_button.configure(state="disabled", text="VALIDANDO…")
        asyncio.run_coroutine_threadsafe(self._complete_auth(value), self.loop)

    async def _complete_auth(self, value: str) -> None:
        try:
            if self.pending_password:
                await self.client.sign_in(password=value)
                await self._load_dialogs()
            else:
                await self.client.sign_in(phone=self.phone_value, code=value)
                await self._load_dialogs()
        except SessionPasswordNeededError:
            self.events.put(("prompt", {
                "message": "La cuenta tiene verificación en dos pasos; ingresa tu contraseña.",
                "kind": "password",
            }))
        except Exception as exc:
            error_name = exc.__class__.__name__
            if error_name == "PhoneCodeInvalidError":
                self.events.put(("code_invalid", None))
            elif error_name == "PhoneCodeExpiredError":
                self.events.put(("code_expired", None))
            else:
                self.events.put(("auth_error", f"No se completó el acceso: {exc}"))

    @staticmethod
    def _code_delivery(sent) -> str:
        code_type = sent.type.__class__.__name__
        if code_type == "SentCodeTypeApp":
            return "mensaje de servicio dentro de Telegram en otra sesión abierta"
        if code_type == "SentCodeTypeSms":
            return "SMS"
        if code_type == "SentCodeTypeEmailCode":
            return "correo electrónico configurado en Telegram"
        if code_type == "SentCodeTypeCall":
            return "llamada telefónica"
        return "el método indicado por Telegram (revisa Telegram y el teléfono)"

    def resend_code(self) -> None:
        self.resend_button.configure(state="disabled", text="SOLICITANDO…")
        asyncio.run_coroutine_threadsafe(self._resend_code_async(), self.loop)

    async def _resend_code_async(self) -> None:
        try:
            sent = await self.client.send_code_request(self.phone_value)
            delivery = self._code_delivery(sent)
            self.events.put(("prompt", {
                "message": f"Se solicitó un código nuevo por: {delivery}. Usa el más reciente.",
                "kind": "code",
            }))
        except Exception as exc:
            self.events.put(("resend_error", f"Telegram no permitió solicitar otro código: {exc}"))

    def toggle_copy(self) -> None:
        if self.copy_armed:
            self._pause_copy()
            return
        success, result = self._arm_copy()
        if not success:
            self.trade_status.configure(text=result, fg="#ff7777")
            if not self.listener_active or not self.selected_dialogs:
                messagebox.showinfo("Lector detenido", result)
            elif self.trade_executor is None:
                messagebox.showerror("MT5 no disponible", result)

    def _pending_signal_rows(self) -> list[dict]:
        return self.visionarios_manager.pending_rows() if self.visionarios_manager else []

    def show_scheduled_signals(self) -> None:
        if self.visionarios_manager is None:
            return
        self._select_panel_page(self.orders_page)
        self._select_order_filter("Programadas")

    def _refresh_scheduled_signals(self) -> None:
        self._refresh_operations_now()

    def _cancel_selected_scheduled_signal(self) -> None:
        tree = getattr(self, "orders_tree", None)
        if tree is None or not tree.selection():
            messagebox.showinfo(
                "Selecciona una orden",
                "Selecciona una orden programada antes de cancelarla.",
                parent=self.root,
            )
            return
        selected = tree.selection()[0]
        if self._order_state_by_iid.get(selected) != "pending":
            messagebox.showinfo(
                "Orden activa",
                "Solo se pueden cancelar órdenes programadas; las posiciones abiertas no se cierran desde aquí.",
                parent=self.root,
            )
            return
        session_key = self._order_session_by_iid.get(selected)
        if not session_key:
            messagebox.showerror(
                "No se pudo identificar la orden",
                "Actualiza la lista y vuelve a seleccionar la orden pendiente.",
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            "Cancelar orden programada",
            "¿Cancelar las entradas pendientes de esta señal? No se abrirán si el precio vuelve al rango.",
            parent=self.root,
        ):
            return
        result = (self.visionarios_manager.cancel_pending_session(session_key)
                  if self.visionarios_manager else "Gestor Visionarios no disponible.")
        self.scheduled_signals_status.configure(text=result or "La señal ya no estaba pendiente.")
        self.trade_status.configure(text=result or "La señal ya no estaba pendiente.", fg="#e0a34a")
        self._refresh_operations_now()

    def _cancel_all_scheduled_signals(self) -> None:
        rows = self._pending_signal_rows()
        if not rows:
            self._refresh_scheduled_signals()
            return
        if not messagebox.askyesno("Cancelar todas", f"¿Cancelar las {len(rows)} entradas pendientes? No se abrirán aunque el precio vuelva a sus rangos.", parent=self.scheduled_signals_window):
            return
        result = (self.visionarios_manager.cancel_all_pending()
                  if self.visionarios_manager else "Gestor Visionarios no disponible.")
        self.scheduled_signals_status.configure(text=result or "No quedan señales pendientes.")
        self.trade_status.configure(text=result or "No quedan señales pendientes.", fg="#e0a34a")
        self._refresh_scheduled_signals()

    def _pause_copy(self) -> str:
        self.copy_armed = False
        self.trade_button.configure(text="ACTIVAR COPIA DEMO", bg="#197a55")
        self.trade_symbol_entry.configure(state="normal")
        self.trade_volume_entry.configure(state="normal")
        suffix = (" · las posiciones y órdenes MT5 existentes siguen bajo gestión"
                  if self.visionarios_manager and self.visionarios_manager.is_busy else "")
        result = f"COPIA PAUSADA{suffix}"
        self.trade_status.configure(text=result, fg="#e0a34a")
        return result

    def _arm_copy(self) -> tuple[bool, str]:
        if not self.listener_active or not self.selected_dialogs:
            return False, "Conecta Telegram, selecciona uno o varios grupos de prueba e inicia la lectura antes de activar la copia."
        if self.trade_executor is None:
                return False, "Falta el módulo de ejecución. Revisa la instalación de OroTelegramV2."
        try:
            # Preserve the exact symbol name and casing configured by the broker.
            symbol = self.trade_symbol_var.get().strip()
            volume = float(self.trade_volume_var.get().strip().replace(",", "."))
            if not symbol or volume <= 0:
                raise ValueError
            status = self.trade_executor.inspect_demo(symbol, volume)
        except Exception as exc:
            return False, str(exc)
        self.trade_symbol_var.set(symbol)
        self.active_trade_symbol = symbol
        self.active_trade_volume = volume
        self.copy_armed = True
        self.copy_armed_at = datetime.now(timezone.utc)
        self.trade_symbol_entry.configure(state="disabled")
        self.trade_volume_entry.configure(state="disabled")
        self.trade_button.configure(text="PAUSAR COPIA", bg="#8d3540")
        result = f"{status} · COPIA DEMO ARMADA · lote por orden {volume:g}"
        self.trade_status.configure(text=result, fg="#57d99a")
        return True, result

    async def _load_dialogs(self) -> None:
        self.dialogs = []
        async for dialog in self.client.iter_dialogs():
            if dialog.is_group or dialog.is_channel:
                self.dialogs.append(dialog)
        self.events.put(("connected", [(d.name, d.id) for d in self.dialogs]))

    def toggle_listener(self) -> None:
        if self.listener_active:
            has_visionarios = bool(self.visionarios_manager and self.visionarios_manager.is_busy)
            if has_visionarios:
                proceed = messagebox.askyesno(
                    "Secuencia de MT5 en curso",
                    "Si detienes la lectura, dejarán de recibirse mensajes nuevos. La supervisión de las operaciones actuales continuará mientras OroTelegramV2 permanezca abierto. ¿Detener la lectura?",
                )
                if not proceed:
                    return
            asyncio.run_coroutine_threadsafe(self._stop_listener(), self.loop)
        else:
            indices = self.group_listbox.curselection()
            if not indices:
                messagebox.showinfo("Selecciona grupos", "Elige uno o varios grupos o canales que publican las señales.")
                return
            self.selected_dialogs = [self.dialogs[index] for index in indices]
            asyncio.run_coroutine_threadsafe(self._start_listener(), self.loop)

    def _on_visionarios_notification(self, event: dict) -> None:
        self.events.put(("trade_notification", event))
        if event.get("type") != "visionarios_be":
            return
        loop = self.loop
        chat_id = event.get("chat_id")
        message_id = event.get("message_id")
        if loop and loop.is_running() and chat_id is not None and message_id is not None:
            loop.call_soon_threadsafe(
                self._cancel_pending_cancellations_for_protected_signal,
                int(chat_id),
                int(message_id),
            )

    def _cancel_pending_cancel_message(self, chat_id: int, message_id: int) -> bool:
        key = (int(chat_id), int(message_id))
        task = self.pending_cancel_message_tasks.pop(key, None)
        self.pending_cancel_message_deadlines.pop(key, None)
        self.pending_cancel_message_targets.pop(key, None)
        if task and not task.done():
            task.cancel()
            return True
        return False

    def _cancel_pending_cancellations_for_protected_signal(
        self, chat_id: int, signal_message_id: int,
    ) -> int:
        keys = [
            key for key, target in self.pending_cancel_message_targets.items()
            if key[0] == int(chat_id) and target == int(signal_message_id)
        ]
        canceled = sum(
            self._cancel_pending_cancel_message(*key)
            for key in keys
        )
        if canceled:
            self.events.put((
                "trade_status",
                "VISIONARIOS · señal protegida en BE; cancelación del experto anulada.",
            ))
        return canceled

    def _cancel_pending_cancellations_for_dentro(self, chat_id: int) -> int:
        now = asyncio.get_running_loop().time()
        keys = [
            key for key, deadline in self.pending_cancel_message_deadlines.items()
            if key[0] == int(chat_id) and now < deadline
        ]
        return sum(
            self._cancel_pending_cancel_message(*key)
            for key in keys
        )

    def _stage_pending_cancellation(
        self, chat_id: int, chat_name: str, message_id: int,
        text: str, reply_to: int | None,
    ) -> None:
        key = (int(chat_id), int(message_id))
        self._cancel_pending_cancel_message(*key)
        manager = self.visionarios_manager
        target_message_id = (
            manager.cancellation_target_message_id(
                chat_id, chat_name, reply_to=reply_to,
            )
            if manager else None
        )
        if reply_to is not None:
            target_message_id = int(reply_to)
        if manager and target_message_id is not None and manager.signal_is_protected(
            chat_id, target_message_id,
        ):
            self.events.put((
                "trade_status",
                "VISIONARIOS · señal protegida en BE; ignoré la cancelación del experto.",
            ))
            return
        if target_message_id is not None:
            self.pending_cancel_message_targets[key] = int(target_message_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CANCEL_CONFIRMATION_GRACE_SECONDS
        self.pending_cancel_message_deadlines[key] = deadline

        async def confirm_after_grace_period():
            try:
                await asyncio.sleep(CANCEL_CONFIRMATION_GRACE_SECONDS)
                async with self.telegram_update_lock:
                    current = self.pending_cancel_message_tasks.get(key)
                    if current is not asyncio.current_task():
                        return
                    self.pending_cancel_message_tasks.pop(key, None)
                    self.pending_cancel_message_deadlines.pop(key, None)
                    expected_message_id = self.pending_cancel_message_targets.pop(
                        key, None,
                    )
                    result = await asyncio.to_thread(
                        self.visionarios_manager.cancel_text,
                        chat_id, chat_name, text, reply_to=reply_to,
                        expected_message_id=expected_message_id,
                        require_expected_message_id=True,
                    )
                    if result:
                        self.events.put(("trade_status", result))
            except asyncio.CancelledError:
                return

        self.pending_cancel_message_tasks[key] = asyncio.create_task(
            confirm_after_grace_period()
        )

    async def _start_listener(self) -> None:
        if self.listener_active or not self.selected_dialogs:
            return
        self.telegram_update_lock = asyncio.Lock()
        self.last_received_message_ids = {}
        self.listener_health_errors = {}
        baseline_failures = []
        for dialog in self.selected_dialogs:
            target_id = int(dialog.id)
            try:
                latest_messages = await self.client.get_messages(dialog, limit=1)
                latest_message = latest_messages[0] if latest_messages else None
                self.last_received_message_ids[target_id] = (
                    int(latest_message.id) if latest_message else 0
                )
            except Exception as exc:
                self.last_received_message_ids[target_id] = None
                baseline_failures.append((
                    dialog,
                    f"No se pudo establecer el punto de control de Telegram para "
                    f"{dialog.name}: {exc}",
                ))

        def make_message_handler(dialog):
            target_id = int(dialog.id)
            chat_name = dialog.name

            def cancel_staged_message(chat_id, message_id):
                return self._cancel_pending_cancel_message(chat_id, message_id)

            def stage_cancel_message(chat_id, message_id, text, reply_to):
                self._stage_pending_cancellation(
                    chat_id, chat_name, message_id, text, reply_to,
                )

            async def process_message(event, is_edit=False):
                msg = event.message
                text = msg.message or ""
                visionarios_mode = uses_visionarios_strategy(chat_name)
                chat_id = int(event.chat_id or target_id)
                cancellation_key = (chat_id, int(msg.id))
                cancel_rescinded = False
                if (not is_edit and visionarios_mode
                        and _contains_dentro_word(text)):
                    canceled = self._cancel_pending_cancellations_for_dentro(chat_id)
                    if canceled:
                        cancel_rescinded = True
                        self.events.put((
                            "trade_status",
                            "VISIONARIOS · llegó un mensaje con «dentro» durante el minuto de espera; se conserva la señal.",
                        ))
                if is_edit and cancellation_key in self.pending_cancel_message_tasks:
                    if _is_cancel_signal_text(text):
                        stage_cancel_message(
                            chat_id, int(msg.id), text,
                            getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None),
                        )
                        self.events.put(("trade_status", "VISIONARIOS · revisando cancelación del experto durante 60 segundos."))
                        return
                    if cancel_staged_message(*cancellation_key):
                        self.events.put(("trade_status", "VISIONARIOS · el experto editó el aviso de cancelación; no se canceló ninguna señal."))
                self._schedule_screen_capture(
                    int(event.chat_id or target_id), int(msg.id), is_edit,
                )
                document = getattr(msg, "document", None)
                if not text.strip() and _is_tgs_sticker(document):
                    return
                media_path = ""
                media_kind = ""
                is_sticker = False
                document_id = getattr(document, "id", None)
                sticker_action = None
                sticker_error = None

                if msg.media:
                    try:
                        downloaded = await self.client.download_media(msg, file=str(MEDIA_DIR))
                        media_path = str(downloaded) if downloaded else ""
                    except Exception:
                        media_path = "No se pudo guardar el medio"
                    is_sticker = _is_sticker_media(document, media_path)
                    media_kind = "sticker" if is_sticker else ""
                    if is_sticker and media_path and media_path != "No se pudo guardar el medio":
                        try:
                            sticker_action = await asyncio.to_thread(
                                recognize_sticker_action, media_path, document_id,
                            )
                        except (OSError, ValueError) as exc:
                            sticker_error = str(exc)

                tp_hit = extract_text_tp_hit(text)
                if tp_hit is None and sticker_action and sticker_action.startswith("TP"):
                    tp_hit = int(sticker_action[2:])
                vision_signal = parse_visionarios_signal(text) if visionarios_mode else None
                # OroTelegramV2 trades only the two requested sources. Legacy
                # provider parsers remain out of the execution path here.
                signal = None
                alert_direction = None
                text_direction = (signal or {}).get("direction") or alert_direction
                if vision_signal:
                    text_direction = vision_signal.get("direction")
                history_direction = text_direction or (
                    sticker_action if sticker_action in {"BUY", "SELL"} else None
                )
                if visionarios_mode:
                    history_direction = vision_signal.get("direction") if vision_signal else None
                else:
                    history_direction = None
                signal_conflict = False
                if sticker_action in {"BUY", "SELL"}:
                    if text_direction and text_direction != sticker_action:
                        signal_conflict = True
                        signal = None
                        alert_direction = None
                        sticker_error = "La dirección del sticker contradice el texto; no ejecuté la señal."
                    else:
                        alert_direction = sticker_action
                elif tp_hit is not None:
                    signal = None
                    alert_direction = None
                    history_direction = None

                operation_mode = (
                    self._group_operation_mode(chat_id)
                    if visionarios_mode else "read_only"
                )
                profile = self.group_rules.get("groups", {}).get(str(chat_id), {})
                if visionarios_mode:
                    # V2 uses its dedicated signal grammar and price manager;
                    # old per-message rules and sticker actions cannot override it.
                    rule_result = {"status": "unconfigured", "rule": None}
                    custom_profile_active = False
                    routed = {
                        "signal": None, "alert_direction": None, "tp_hit": None,
                        "history_direction": None, "signal_conflict": False,
                        "sticker_error": sticker_error, "action": None,
                        "source": None, "conflict": False,
                    }
                else:
                    rule_result = resolve_rules(
                        profile,
                        text,
                        media_path if is_sticker and media_path != "No se pudo guardar el medio" else None,
                    )
                    custom_profile_active = bool(profile.get("active"))
                    routed = _route_group_rule(
                        custom_profile_active,
                        rule_result,
                        signal,
                        text,
                        alert_direction,
                        tp_hit,
                        history_direction,
                        signal_conflict,
                        sticker_error,
                    )
                signal = vision_signal if visionarios_mode else routed["signal"]
                alert_direction = None if visionarios_mode else routed["alert_direction"]
                provider_orders = _provider_order_count(chat_name)
                if not visionarios_mode and provider_orders == 2 and signal:
                    targets = list(signal.get("tp") or [])
                    has_third_target = len(targets) > 2 and (
                        targets[2] is not None or signal.get("tp3_open")
                    )
                    signal["order_count"] = 3 if has_third_target else 2
                    if not has_third_target and len(targets) >= 2:
                        signal["tp"] = targets[:2]
                tp_hit = routed["tp_hit"]
                history_direction = (
                    (vision_signal or {}).get("direction") if visionarios_mode
                    else routed["history_direction"]
                )
                signal_conflict = False if visionarios_mode else routed["signal_conflict"]
                sticker_error = routed["sticker_error"]
                custom_action = routed["action"]
                custom_source = routed["source"]
                configuration_conflict = routed["conflict"]

                self.events.put(("message", {
                    "date": msg.date.astimezone().strftime("%H:%M:%S") if msg.date else datetime.now().strftime("%H:%M:%S"),
                    "text": text,
                    "media": media_kind,
                    "path": media_path,
                    "is_sticker": is_sticker,
                    "document_id": document_id,
                    "sticker_action": sticker_action,
                    "sticker_error": sticker_error,
                    "tp_hit": tp_hit,
                    "signal": signal,
                    "visionarios_signal": vision_signal,
                    "id": msg.id,
                    "chat_id": chat_id,
                    "chat_name": chat_name,
                    "operation_mode": operation_mode,
                    "configuration_status": rule_result["status"],
                    "configuration_action": custom_action,
                    "configuration_source": custom_source,
                    "configuration_scope": (rule_result.get("rule") or {}).get("scope"),
                    "configuration_active": custom_profile_active,
                    "configuration_conflict": configuration_conflict,
                }))
                if configuration_conflict and not visionarios_mode:
                    self.events.put((
                        "trade_status",
                        f"CONFLICTO DE REGLAS · {chat_name}: no se ejecutó el mensaje.",
                    ))
                reply_object = getattr(msg, "reply_to", None)
                reply_to_message_id = getattr(reply_object, "reply_to_msg_id", None)
                if visionarios_mode and (
                    vision_signal or is_edit or _is_manual_breakeven_text(text)
                    or _is_cancel_signal_text(text) or _is_invalidation_text(text)
                    or parse_target_update(text)
                    or re.search(r"\b(?:XAUUSD|ENTRADA|REENTRADA|STOP\s*LOSS|\bSL\b|\bTP\b|\bBE\b|BREAKEVEN|BREAK)\b", text, re.I)
                ):
                    log_event(
                        "telegram_trade_message", chat_id=chat_id, group=chat_name,
                        message_id=int(msg.id), reply_to=reply_to_message_id,
                        event_type="edited" if is_edit else "new",
                        text=text, parsed_signal=vision_signal,
                        parsed_targets=parse_target_update(text),
                        manual_be=_is_manual_breakeven_text(text),
                        cancellation=_is_cancel_signal_text(text),
                        invalidation=_is_invalidation_text(text),
                        operation_mode=operation_mode,
                    )
                if (visionarios_mode and operation_mode != "read_only"
                        and self.visionarios_manager and _is_invalidation_text(text)):
                    invalidation_result = await asyncio.to_thread(
                        self.visionarios_manager.invalidate_text,
                        chat_id, chat_name, text, reply_to=reply_to_message_id,
                    )
                    if invalidation_result:
                        self.events.put(("trade_status", invalidation_result))
                    return
                if (visionarios_mode and operation_mode != "read_only"
                        and self.visionarios_manager and _is_manual_breakeven_text(text)):
                    be_result = await asyncio.to_thread(
                        self.visionarios_manager.manual_breakeven,
                        chat_id, chat_name, reply_to=reply_to_message_id,
                    )
                    if be_result:
                        self.events.put(("trade_status", be_result))
                    return
                if is_edit and visionarios_mode and not vision_signal and self.visionarios_manager:
                    edited_direction = (
                        "BUY" if re.search(r"\b(?:BUY|COMPRA|COMPRAR)\b", text, re.I)
                        else "SELL" if re.search(r"\b(?:SELL|VENTA|VENDER)\b", text, re.I)
                        else None
                    )
                    edit_result = await asyncio.to_thread(
                        self.visionarios_manager.handle_incomplete_edit,
                        chat_id, chat_name, int(msg.id), edited_direction,
                    )
                    if edit_result:
                        self.events.put(("trade_status", edit_result))
                if visionarios_mode and operation_mode != "read_only" and self.visionarios_manager:
                    if _is_cancel_signal_text(text) and not cancel_rescinded:
                        stage_cancel_message(chat_id, int(msg.id), text, reply_to_message_id)
                        self.events.put(("trade_status", "VISIONARIOS · cancelación del experto en espera de confirmación (60 segundos)."))
                        return
                if not visionarios_mode and tp_hit and operation_mode == "read_only":
                    self.events.put((
                        "trade_status",
                        f"SOLO LECTURA · TP{tp_hit} detectado en {chat_name}; MT5 no se modificó.",
                    ))
                if visionarios_mode and not vision_signal:
                    target_update = parse_target_update(text)
                    levels_only = not re.search(r"\b(?:ENTRADA|ENTRY|REENTRADA|SL|STOP\s*LOSS)\b", text, re.I)
                    update_direction = (
                        "BUY" if re.search(r"\b(?:BUY|COMPRA|COMPRAR)\b", text, re.I)
                        else "SELL" if re.search(r"\b(?:SELL|VENTA|VENDER)\b", text, re.I)
                        else None
                    )
                    if target_update and levels_only and operation_mode != "read_only" and self.visionarios_manager:
                        reply = getattr(msg, "reply_to", None)
                        reply_to = getattr(reply, "reply_to_msg_id", None)
                        result = await asyncio.to_thread(
                            self.visionarios_manager.update_targets,
                            chat_id, chat_name, target_update,
                            reply_to=reply_to, direction=update_direction,
                        )
                        if result:
                            self.events.put(("trade_status", result))
                            log_event(
                                "telegram_target_update_result", chat_id=chat_id,
                                group=chat_name, message_id=int(msg.id),
                                reply_to=reply_to, targets=target_update, result=result,
                            )
                if history_direction:
                    history_signal_id = self._record_signal_history(
                        msg.date, chat_name, history_direction, chat_id, int(msg.id),
                    )
                    result = None
                    if operation_mode == "read_only":
                        result = "SOLO LECTURA · mensaje reconocido; no envié órdenes ni gestioné posiciones."
                    elif (not self.copy_armed and not (
                            visionarios_mode and is_edit and self.visionarios_manager
                            and self.visionarios_manager.has_message(chat_id, int(msg.id)))):
                        result = "Copia DEMO pausada; la señal no se ejecutó."
                    elif not self.trade_executor:
                        result = "MT5 no disponible; la señal no se ejecutó."
                    elif visionarios_mode:
                        if _is_cancel_signal_text(text) and not cancel_rescinded:
                            stage_cancel_message(chat_id, int(msg.id), text, reply_to_message_id)
                            result = "VISIONARIOS · cancelación del experto en espera de confirmación (60 segundos)."
                        elif not vision_signal:
                            result = "VISIONARIOS · mensaje sin señal operativa completa; no abrí órdenes."
                        elif not self.visionarios_manager:
                            result = "Gestor Visionarios no disponible; no se ejecutó la señal."
                        else:
                            try:
                                reply = getattr(msg, "reply_to", None)
                                reply_to = getattr(reply, "reply_to_msg_id", None)
                                if is_edit:
                                    result = await asyncio.to_thread(
                                        self.visionarios_manager.edit_message,
                                        chat_id, chat_name, int(msg.id), vision_signal,
                                        self.active_trade_symbol, self.active_trade_volume,
                                    )
                                else:
                                    result = await asyncio.to_thread(
                                        self.visionarios_manager.submit,
                                        chat_id, chat_name, int(msg.id), vision_signal,
                                        self.active_trade_symbol, self.active_trade_volume,
                                        reply_to=reply_to,
                                    )
                            except Exception as exc:
                                result = f"VISIONARIOS · señal no ejecutada: {exc}"
                    else:
                        result = "SOLO LECTURA · OroTelegramV2 solo opera Visionarios VIP y Prueba Alertas."
                    self._finalize_signal_history(
                        history_signal_id, result, chat_id, int(msg.id),
                    )
                    if visionarios_mode:
                        log_event(
                            "telegram_signal_execution_result", chat_id=chat_id,
                            group=chat_name, message_id=int(msg.id),
                            reply_to=reply_to_message_id,
                            event_type="edited" if is_edit else "new",
                            parsed_signal=vision_signal, result=result,
                        )
                    self.events.put(("trade_status", result))

            async def on_message(event):
                message = event.message
                chat_id = int(event.chat_id or target_id)
                self._record_received_message(chat_id, int(message.id))
                async with self.telegram_update_lock:
                    try:
                        await process_message(event)
                    except Exception as exc:
                        self._report_listener_warning(
                            dialog,
                            f"Telegram entregó un mensaje de {chat_name}, pero no "
                            f"pudo procesarse: {exc}",
                        )

            return on_message, process_message

        for dialog in self.selected_dialogs:
            target_id = int(dialog.id)
            handler, process_dialog_message = make_message_handler(dialog)
            self.message_handlers[target_id] = handler
            self.client.add_event_handler(handler, events.NewMessage(chats=target_id))

            async def on_message_edited(event, expected_chat_id=target_id,
                                        expected_dialog=dialog,
                                        process_message=process_dialog_message):
                async with self.telegram_update_lock:
                    try:
                        edited_chat_id = int(event.chat_id or expected_chat_id)
                    except (TypeError, ValueError):
                        edited_chat_id = expected_chat_id
                    edited_id = int(event.message.id)
                    visionarios_edit = (
                        uses_visionarios_strategy(next((d.name for d in self.selected_dialogs
                                                        if int(d.id) == edited_chat_id), ""))
                        and self.visionarios_manager
                        and (self.visionarios_manager.has_message(edited_chat_id, edited_id)
                             or (edited_chat_id, edited_id) in self.pending_cancel_message_tasks
                             or _is_manual_breakeven_text(event.message.message or "")
                             or _is_cancel_signal_text(event.message.message or "")
                             or _is_invalidation_text(event.message.message or ""))
                    )
                    if visionarios_edit:
                        try:
                            await process_message(event, is_edit=True)
                        except Exception as exc:
                            self._report_listener_warning(
                                expected_dialog,
                                f"No se pudo procesar una edición de "
                                f"{expected_dialog.name}: {exc}",
                            )

            self.edited_handlers[target_id] = on_message_edited
            self.client.add_event_handler(
                on_message_edited, events.MessageEdited(chats=target_id),
            )

        async def on_message_deleted(event):
            if not self.visionarios_manager:
                return
            async with self.telegram_update_lock:
                deleted_ids = getattr(event, "deleted_ids", ()) or ()
                try:
                    deleted_chat_id = event.chat_id
                except Exception:
                    deleted_chat_id = None
                if deleted_chat_id is not None:
                    try:
                        deleted_chat_id = int(deleted_chat_id)
                    except (TypeError, ValueError):
                        deleted_chat_id = None
                for deleted_id in deleted_ids:
                    if deleted_chat_id is not None:
                        key = (deleted_chat_id, int(deleted_id))
                        deadline = self.pending_cancel_message_deadlines.get(key)
                        if (key in self.pending_cancel_message_tasks
                                and deadline is not None
                                and asyncio.get_running_loop().time() < deadline):
                            self._cancel_pending_cancel_message(*key)
                            self.events.put((
                                "trade_status",
                                "VISIONARIOS · el experto eliminó el aviso dentro del minuto de espera; se conserva la señal.",
                            ))
                            continue
                    if deleted_chat_id is not None and self.visionarios_manager:
                        await asyncio.to_thread(
                            self.visionarios_manager.delete_message,
                            deleted_chat_id, int(deleted_id),
                        )

        self.deletion_handler = on_message_deleted
        self.client.add_event_handler(on_message_deleted, events.MessageDeleted)
        try:
            await self.client.set_receive_updates(True)
        except Exception as exc:
            for task in self.pending_cancel_message_tasks.values():
                if not task.done():
                    task.cancel()
            self.pending_cancel_message_tasks.clear()
            self.pending_cancel_message_deadlines.clear()
            self.pending_cancel_message_targets.clear()
            for handler in self.message_handlers.values():
                self.client.remove_event_handler(handler)
            self.message_handlers.clear()
            for handler in self.edited_handlers.values():
                self.client.remove_event_handler(handler)
            self.edited_handlers.clear()
            if self.deletion_handler:
                self.client.remove_event_handler(self.deletion_handler)
                self.deletion_handler = None
            self.events.put(("error", f"No se pudieron activar las actualizaciones de Telegram: {exc}"))
            return
        self.listener_active = True
        self.listener_health_task = asyncio.create_task(
            self._monitor_listener_health()
        )
        if not self.mt5_monitor_task or self.mt5_monitor_task.done():
            self.mt5_monitor_task = asyncio.create_task(self._poll_market_tp_loop())
        self.events.put(("listening", [dialog.name for dialog in self.selected_dialogs]))
        for dialog, message in baseline_failures:
            self._report_listener_warning(dialog, message)

    def _record_received_message(self, chat_id: int, message_id: int) -> None:
        previous = self.last_received_message_ids.get(chat_id)
        if previous is None or message_id > previous:
            self.last_received_message_ids[chat_id] = message_id

    def _report_listener_warning(self, dialog, message: str) -> None:
        chat_id = int(dialog.id)
        if self.listener_health_errors.get(chat_id) == message:
            return
        self.listener_health_errors[chat_id] = message
        log_event(
            "telegram_listener_health_warning",
            chat_id=chat_id,
            group=dialog.name,
            error=message,
        )
        self.events.put(("listener_warning", message))

    async def _check_listener_health(self) -> None:
        for dialog in self.selected_dialogs:
            chat_id = int(dialog.id)
            try:
                if not self.client.is_connected():
                    raise ConnectionError("el cliente de Telegram está desconectado")
                latest_messages = await self.client.get_messages(dialog, limit=1)
                latest_message = latest_messages[0] if latest_messages else None
                latest_id = int(latest_message.id) if latest_message else 0
            except Exception as exc:
                self._report_listener_warning(
                    dialog,
                    f"No se puede verificar la lectura de Telegram en "
                    f"{dialog.name}: {exc}",
                )
                continue

            if chat_id in self.listener_health_errors:
                self.listener_health_errors.pop(chat_id, None)
                self.events.put((
                    "listener_recovered",
                    f"Telegram vuelve a responder en {dialog.name}.",
                ))

            last_received_id = self.last_received_message_ids.get(chat_id)
            if last_received_id is None:
                self.last_received_message_ids[chat_id] = latest_id
                self.events.put((
                    "listener_warning",
                    f"Telegram responde en {dialog.name}, pero no se pudo confirmar "
                    "si hubo mensajes perdidos antes de recuperar la verificación.",
                ))
                continue
            if latest_id <= last_received_id:
                continue

            await asyncio.sleep(3)
            if self.last_received_message_ids.get(chat_id, 0) >= latest_id:
                continue

            warning = (
                f"Telegram publicó un mensaje nuevo en {dialog.name}, pero OroTelegramV2 "
                "no lo recibió. No se procesó automáticamente; revisa la lectura."
            )
            self.last_received_message_ids[chat_id] = latest_id
            log_event(
                "telegram_listener_missed_update",
                chat_id=chat_id,
                group=dialog.name,
                latest_message_id=latest_id,
                last_received_message_id=last_received_id,
            )
            self.events.put(("listener_warning", warning))

    async def _monitor_listener_health(self) -> None:
        try:
            while self.listener_active:
                await asyncio.sleep(LISTENER_HEALTH_INTERVAL_SECONDS)
                if self.listener_active:
                    await self._check_listener_health()
        except asyncio.CancelledError:
            raise

    async def _poll_market_tp_loop(self) -> None:
        while (self.listener_active
               or (self.visionarios_manager and self.visionarios_manager.is_busy)):
            if self.visionarios_manager:
                result = await asyncio.to_thread(self.visionarios_manager.poll)
                if result and result != self.last_market_poll_message:
                    self.events.put(("trade_status", result))
                    self.last_market_poll_message = result
                elif not result:
                    self.last_market_poll_message = None
                elif result:
                    await asyncio.sleep(2.0)
            await asyncio.sleep(0.6)
        self.mt5_monitor_task = None

    async def _stop_listener(self) -> None:
        health_task = getattr(self, "listener_health_task", None)
        if health_task and not health_task.done():
            health_task.cancel()
        self.listener_health_task = None
        for task in self.pending_cancel_message_tasks.values():
            if not task.done():
                task.cancel()
        self.pending_cancel_message_tasks.clear()
        self.pending_cancel_message_deadlines.clear()
        self.pending_cancel_message_targets.clear()
        if self.client:
            for handler in self.message_handlers.values():
                self.client.remove_event_handler(handler)
            for handler in self.edited_handlers.values():
                self.client.remove_event_handler(handler)
            if self.deletion_handler:
                self.client.remove_event_handler(self.deletion_handler)
        self.message_handlers.clear()
        self.edited_handlers.clear()
        self.deletion_handler = None
        self.telegram_update_lock = None
        self.listener_active = False
        # Existing Visionarios positions and MT5 pending orders remain supervised
        # after Telegram reading stops; the monitor exits when their sessions end.
        self.events.put(("stopped", None))

    def _drain_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "prompt":
                    self.pending_password = payload["kind"] == "password"
                    self.prompt.configure(show="•" if self.pending_password else "")
                    self.prompt.grid()
                    self.prompt_button.grid()
                    self.prompt_button.configure(text="VALIDAR CONTRASEÑA" if self.pending_password else "VALIDAR CÓDIGO")
                    if self.pending_password:
                        self.resend_button.grid_remove()
                    else:
                        self.resend_button.configure(state="normal", text="SOLICITAR OTRO CÓDIGO")
                        self.resend_button.grid()
                    self.status.configure(text=payload["message"], fg="#e0a34a")
                elif kind == "qr":
                    qr_image = qrcode.make(payload).convert("RGB")
                    qr_image.thumbnail((190, 190))
                    self.qr_image_ref = ImageTk.PhotoImage(qr_image)
                    self.qr_view.configure(image=self.qr_image_ref)
                    self._select_panel_page(self.settings_page)
                    self.qr_view.pack(before=self.settings_top_row, pady=(0, 10))
                    self.qr_button.configure(state="disabled", text="ESCANEA EL QR")
                    self.status.configure(text="En Telegram: Ajustes > Dispositivos > Vincular dispositivo; escanea y confirma.", fg="#e0a34a")
                elif kind == "connected":
                    names = [name for name, _ in payload]
                    self.group_listbox.configure(state="normal")
                    self.group_listbox.delete(0, "end")
                    for name in names:
                        self.group_listbox.insert("end", name)
                    self.listen_button.configure(state="normal")
                    self.group_modes_button.configure(state="normal")
                    self.auth_button.configure(state="normal", text="CONECTADO")
                    self.status.configure(text=f"Cuenta conectada · {len(names)} grupos/canales disponibles", fg="#57d99a")
                    self.prompt.grid_remove()
                    self.prompt_button.grid_remove()
                    self.resend_button.grid_remove()
                    self.qr_view.pack_forget()
                    self.qr_button.configure(state="normal", text="INICIAR CON QR")
                elif kind == "code_invalid":
                    self.status.configure(text="Telegram rechazó el código. Verifica que uses el más reciente y vuelve a ingresarlo.", fg="#ff7777")
                    self.auth_button.configure(state="disabled", text="ESPERANDO CÓDIGO")
                    self.prompt_button.configure(state="normal", text="VALIDAR CÓDIGO")
                    self.resend_button.configure(state="normal", text="SOLICITAR OTRO CÓDIGO")
                    self.resend_button.grid()
                    self.prompt.delete(0, "end")
                    self.prompt.focus_set()
                elif kind == "code_expired":
                    self.status.configure(text="El código venció. Solicita uno nuevo y usa solo el último que llegue.", fg="#ff7777")
                    self.auth_button.configure(state="disabled", text="ESPERANDO CÓDIGO")
                    self.prompt_button.configure(state="normal", text="VALIDAR CÓDIGO")
                    self.resend_button.configure(state="normal", text="SOLICITAR CÓDIGO NUEVO")
                    self.resend_button.grid()
                elif kind == "auth_error":
                    self.status.configure(text=payload, fg="#ff7777")
                    self.prompt_button.configure(state="normal", text="VALIDAR CONTRASEÑA" if self.pending_password else "VALIDAR CÓDIGO")
                    self.prompt.focus_set()
                elif kind == "resend_error":
                    self.status.configure(text=payload, fg="#ff7777")
                    self.resend_button.configure(state="normal", text="SOLICITAR OTRO CÓDIGO")
                elif kind == "listening":
                    self.listener_active = True
                    self.group_listbox.configure(state="disabled")
                    self.listen_button.configure(text="DETENER LECTURA", bg="#8d3540")
                    self.status.configure(text=f"Leyendo: {', '.join(payload)}", fg="#57d99a")
                elif kind == "listener_warning":
                    self.status.configure(text=str(payload), fg="#ff7777")
                elif kind == "listener_recovered":
                    self.status.configure(text=str(payload), fg="#57d99a")
                elif kind == "stopped":
                    self.listener_active = False
                    self.copy_armed = False
                    self.trade_button.configure(text="ACTIVAR COPIA DEMO", bg="#197a55")
                    self.trade_symbol_entry.configure(state="normal")
                    self.trade_volume_entry.configure(state="normal")
                    self.group_listbox.configure(state="normal")
                    self.listen_button.configure(text="INICIAR LECTURA", bg="#197a55")
                    self.status.configure(text="Lectura detenida; sesión Telegram conectada", fg="#e0a34a")
                elif kind == "message":
                    msg = payload
                    if not _should_show_in_activity(msg):
                        continue
                    signal = msg["signal"]
                    if signal:
                        direction = signal["direction"]
                        targets = _format_signal_targets(signal) or str(signal["tp"])
                        signal_entry = signal.get("entry", signal.get("entry_low", "—"))
                        signal_sl = signal.get("entry_sl", signal.get("sl", "—"))
                        entry = (f"{msg['date']}  [{msg['chat_name']}]  SEÑAL {direction}  "
                                 f"ENTRADA {signal_entry}  TP {targets}  SL {signal_sl}")
                    elif msg["tp_hit"] and not msg["media"]:
                        entry = f"{msg['date']}  [{msg['chat_name']}]  TP{msg['tp_hit']} HIT"
                    elif msg["media"]:
                        suffix = f"  TP{msg['tp_hit']} ALCANZADO" if msg["tp_hit"] else " recibido"
                        action = f" · {msg['sticker_action']}" if msg["sticker_action"] else ""
                        entry = f"{msg['date']}  [{msg['chat_name']}]  {msg['media'].upper()}{suffix}{action}"
                    else:
                        short = msg["text"].replace("\n", " ")[:95]
                        entry = f"{msg['date']}  [{msg['chat_name']}]  {short or '[mensaje vacío]'}"
                    if msg["sticker_error"]:
                        entry += " · " + msg["sticker_error"]
                    _status_label, status_tag = CONFIGURATION_STATUS.get(
                        msg.get("configuration_status", "unconfigured"),
                        CONFIGURATION_STATUS["unconfigured"],
                    )
                    msg["activity_base_entry"] = entry
                    msg["activity_entry"] = entry
                    self.message_data = getattr(self, "message_data", [])
                    self.message_data.append(msg)
                    self._activity_counter = getattr(self, "_activity_counter", 0) + 1
                    item_id = f"activity-{self._activity_counter}"
                    thumbnail = self._make_activity_image(msg)
                    tags = (status_tag,)
                    if msg["sticker_error"] or msg.get("configuration_conflict"):
                        tags = ("error",)
                    item_options = {
                        "text": msg["activity_entry"],
                        "tags": tags,
                    }
                    if thumbnail is not None:
                        item_options["image"] = thumbnail
                    self.log.insert("", "end", iid=item_id, **item_options)
                    self._activity_messages[item_id] = msg
                    if thumbnail is not None:
                        self._activity_images[item_id] = thumbnail
                    self._refresh_activity_filter()
                    self.log.see(item_id)
                    if len(self.message_data) > 100:
                        oldest = next(iter(self._activity_messages), None)
                        if oldest:
                            self.log.delete(oldest)
                            self._activity_filtered_out.discard(oldest)
                            self._activity_messages.pop(oldest, None)
                            self._activity_images.pop(oldest, None)
                        self.message_data.pop(0)
                elif kind == "trade_status":
                    result_text = str(payload)
                    result_parts = [
                        part.split(": ", 1)[1] if part.startswith("Grupo ") and ": " in part else part
                        for part in result_text.split(" | ")
                    ]
                    success = (bool(result_parts) and all(part.startswith((
                        "DEMO ·", "TP", "NIVELES CONFIGURADOS", "NIVELES APLICADOS",
                        "ENTRADA PROGRAMADA", "SL ejecutado", "MT5 ejecutó un SL",
                        "SEÑAL ELIMINADA · órdenes pendientes canceladas y posiciones cerradas",
                    )) for part in result_parts)
                               and not any(word in result_text for word in ("ERROR", "REVISA", "IGNORADO", "FUERA DE ORDEN")))
                    color = (
                        "#e0a34a" if result_text.startswith("SOLO LECTURA")
                        else "#57d99a" if success else "#ff7777"
                    )
                    self.trade_status.configure(text=str(payload), fg=color)
                elif kind == "trade_notification":
                    event = dict(payload)
                    if event.get("type") == "entry_cancelled":
                        reason = str(event.get("reason") or "Entrada programada cancelada.")
                        self.trade_status.configure(text=reason, fg="#e0a34a")
                        if getattr(self, "scheduled_signals_window", None) is not None:
                            self._refresh_scheduled_signals()
                    try:
                        self.trade_history.apply_trade_event(event)
                    except (OSError, sqlite3.Error) as exc:
                        self.status.configure(
                            text=f"No pude actualizar el historial de trading: {exc}",
                            fg="#ff7777",
                        )
                    chat_id = event.get("chat_id")
                    dialog = next(
                        (item for item in self.dialogs
                         if chat_id is not None and int(getattr(item, "id", 0)) == int(chat_id)),
                        None,
                    )
                    if dialog is not None:
                        event["group_name"] = dialog.name
                    if (event.get("notify_user", True)
                            and self.control_bot and self.control_task
                            and not self.control_task.done()
                            and self.loop and self.loop.is_running()):
                        asyncio.run_coroutine_threadsafe(
                            self.control_bot.notify_trade_event(event), self.loop
                        )
                elif kind == "history_error":
                    self.status.configure(text=str(payload), fg="#ff7777")
                elif kind == "control_status":
                    status_text = str(payload)
                    status_lower = status_text.lower()
                    if "conectado" in status_lower or "vinculado" in status_lower:
                        color = "#57d99a"
                        self.control_health_alert_marker = None
                    elif any(token in status_lower for token in (
                        "error", "no se pudo", "rechazó", "detenido",
                        "conflict", "sin respuesta", "no responde",
                    )):
                        color = "#ff7777"
                    else:
                        color = "#e0a34a"
                    self.control_status.configure(text=status_text, fg=color)
                    if "detenido:" in status_lower:
                        self.control_bot_button.configure(text="REINTENTAR CONTROL")
                elif kind == "control_paired":
                    if self.control_config:
                        self.control_config["authorized_user_id"] = int(payload)
                    self.control_status.configure(text="Control remoto vinculado y token cifrado en este PC.", fg="#57d99a")
                elif kind == "control_request":
                    future = payload["future"]
                    if not future.done():
                        try:
                            result = self._handle_control_request(payload["action"], payload["data"])
                        except Exception as exc:
                            if not future.done():
                                future.set_exception(exc)
                        else:
                            if not future.done():
                                future.set_result(result)
                elif kind == "error":
                    self.auth_button.configure(state="normal", text="CONECTAR / REINTENTAR")
                    self.qr_button.configure(state="normal", text="INICIAR CON QR")
                    self.status.configure(text=payload, fg="#ff7777")
                    self._set_detail(payload)
        except queue.Empty:
            pass
        finally:
            self._refresh_control_bot_health()
            self.root.after(150, self._drain_events)

    def _record_signal_history(
        self, signal_at: datetime | None, group_name: str, side: str,
        chat_id: int, message_id: int,
    ) -> int | None:
        timestamp = signal_at or datetime.now(timezone.utc)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        try:
            return self.trade_history.record_signal(
                timestamp.astimezone(timezone.utc).isoformat(),
                group_name, side, chat_id, message_id,
            )
        except (OSError, sqlite3.Error) as exc:
            self.events.put(("history_error", f"No pude guardar la señal en el historial: {exc}"))
            return None

    def _finalize_signal_history(
        self, signal_id: int | None, result: str, chat_id: int, message_id: int,
    ) -> None:
        if signal_id is None:
            return
        text = str(result).strip()
        lowered = text.casefold()
        execution_status = "ignored"
        trade_status = "not_applicable"
        trade_id = None

        v2_state = (
            self.visionarios_manager.history_state_for_message(chat_id, message_id)
            if self.visionarios_manager else None
        )
        if v2_state is not None:
            if v2_state == "pending":
                execution_status, trade_status = "pending", "pending"
                trade_id = TradeHistory.trade_id(chat_id, message_id)
            elif v2_state == "in_progress":
                execution_status, trade_status = "executed", "in_progress"
                trade_id = TradeHistory.trade_id(chat_id, message_id)
            elif v2_state == "closed":
                execution_status, trade_status = "executed", "closed"
                trade_id = TradeHistory.trade_id(chat_id, message_id)
            text = "Estrategia Visionarios V2 · " + (text or v2_state)
            try:
                self.trade_history.update_signal(
                    signal_id,
                    execution_status=execution_status,
                    execution_reason=text[:500],
                    trade_id=trade_id,
                    trade_status=trade_status,
                )
            except (OSError, sqlite3.Error) as exc:
                self.events.put(("history_error", f"No pude actualizar el historial de señales: {exc}"))
            return

        pending_entry = (
            text.startswith("ENTRADA PROGRAMADA ·")
            and "ya hay una entrada" not in lowered
        )
        executed = text.startswith(("DEMO ·", "NIVELES CONFIGURADOS"))
        applied_levels = re.match(r"NIVELES APLICADOS (\d+)/(\d+)", text)
        if applied_levels:
            executed = int(applied_levels.group(1)) > 0
        if text.startswith("APERTURA INCOMPLETA") and self.trade_executor:
            with self.trade_executor.lock:
                state = self.trade_executor.state_for_group(chat_id)
                state_chat_id = state.get("chat_id")
                state_message_id = state.get("message_id")
                executed = (
                    bool(state.get("active") and state.get("tickets"))
                    and state_chat_id is not None
                    and state_message_id is not None
                    and int(state_chat_id) == int(chat_id)
                    and int(state_message_id) == int(message_id)
                )

        if pending_entry or executed:
            execution_status = "pending" if pending_entry else "executed"
            trade_status = "pending" if pending_entry else "in_progress"
            executor = self.trade_executor
            if executor:
                with executor.lock:
                    state = executor.state_for_group(chat_id)
                    if state.get("active") or state.get("pending"):
                        root_chat_id = state.get("chat_id")
                        root_message_id = state.get("message_id")
                        if root_chat_id is not None and root_message_id is not None:
                            trade_id = TradeHistory.trade_id(root_chat_id, root_message_id)

        reason = text[:500] if execution_status != "ignored" else (text or "Señal ignorada.")
        try:
            self.trade_history.update_signal(
                signal_id,
                execution_status=execution_status,
                execution_reason=reason,
                trade_id=trade_id,
                trade_status=trade_status,
            )
        except (OSError, sqlite3.Error) as exc:
            self.events.put(("history_error", f"No pude actualizar el historial de señales: {exc}"))

    def show_history(self) -> None:
        if self.history_window and self.history_window.winfo_exists():
            self.history_window.lift()
            self._refresh_history_window()
            return

        window = tk.Toplevel(self.root)
        window.title("Historial de señales")
        window.geometry("1060x440")
        window.minsize(800, 320)
        self.history_window = window

        columns = ("timestamp", "group", "side", "decision", "reason", "trade", "outcome")
        tree = ttk.Treeview(window, columns=columns, show="headings", height=14)
        self.history_tree = tree
        headings = {
            "timestamp": ("Fecha y hora", 155),
            "group": ("Grupo", 155),
            "side": ("Señal", 70),
            "decision": ("Ejecución", 95),
            "reason": ("Motivo", 280),
            "trade": ("Estado", 135),
            "outcome": ("Resultado", 145),
        }
        for column, (title, width) in headings.items():
            tree.heading(column, text=title)
            tree.column(column, width=width, minwidth=70, anchor="w")
        tree.tag_configure("ignored", foreground="#b4232f")
        tree.tag_configure("executed", foreground="#16784d")
        vertical = ttk.Scrollbar(window, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(window, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.pack(fill="both", expand=True, padx=10, pady=(10, 0), side="top")
        vertical.pack(side="right", fill="y")
        horizontal.pack(fill="x", padx=10)

        actions = tk.Frame(window)
        actions.pack(fill="x", padx=10, pady=10)
        self.history_previous_button = ttk.Button(
            actions, text="Más recientes", command=self._history_previous,
        )
        self.history_previous_button.pack(side="left")
        self.history_next_button = ttk.Button(
            actions, text="Más antiguos", command=self._history_next,
        )
        self.history_next_button.pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="Actualizar", command=self._refresh_history_window).pack(side="left")
        ttk.Button(actions, text="Cerrar", command=self._close_history_window).pack(side="right")
        window.protocol("WM_DELETE_WINDOW", self._close_history_window)
        self.history_page = 0
        self._refresh_history_window()

    def _refresh_history_window(self) -> None:
        if not self.history_tree or not self.history_tree.winfo_exists():
            return
        try:
            page_size = 100
            entries, total = self.trade_history.list_recent(
                limit=page_size, offset=self.history_page * page_size,
            )
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror("Historial no disponible", f"No pude leer el historial: {exc}")
            return
        if self.history_page > 0 and not entries:
            self.history_page -= 1
            self._refresh_history_window()
            return
        self.history_previous_button.configure(
            state="normal" if self.history_page > 0 else "disabled",
        )
        self.history_next_button.configure(
            state="normal" if (self.history_page + 1) * page_size < total else "disabled",
        )
        for item in self.history_tree.get_children():
            self.history_tree.delete(item)

        execution_labels = {
            "pending": "Pendiente",
            "executed": "Ejecutada",
            "ignored": "Ignorada",
        }
        for entry in entries:
            trade_status = entry["trade_status"]
            if trade_status == "in_progress":
                status = "En proceso"
                if entry["progress"]:
                    status += f" · {entry['progress']}"
            elif trade_status == "closed":
                status = "Cerrada"
            elif trade_status == "pending":
                status = "Entrada pendiente"
            else:
                status = "—"
            outcome = entry["close_reason"] or (
                entry["progress"] if trade_status == "in_progress" else ""
            )
            reason = entry["execution_reason"] if entry["execution_status"] != "executed" else ""
            self.history_tree.insert(
                "",
                "end",
                values=(
                    format_history_timestamp(entry["signal_at"]),
                    entry["group_name"],
                    entry["side"],
                    execution_labels[entry["execution_status"]],
                    reason or "",
                    status,
                    outcome or "",
                ),
                tags=(entry["execution_status"],),
            )

    def _history_previous(self) -> None:
        self.history_page = max(0, self.history_page - 1)
        self._refresh_history_window()

    def _history_next(self) -> None:
        self.history_page += 1
        self._refresh_history_window()

    def _close_history_window(self) -> None:
        if self.history_window and self.history_window.winfo_exists():
            self.history_window.destroy()
        self.history_window = None
        self.history_tree = None
        self.history_previous_button = None
        self.history_next_button = None

    def show_selected(self, _event=None) -> None:
        selection = self.log.selection()
        if not selection:
            return
        msg = self._activity_messages.get(selection[0])
        if msg is None:
            return
        signal = msg["signal"]
        status_label, _tag = CONFIGURATION_STATUS.get(
            msg.get("configuration_status", "unconfigured"),
            CONFIGURATION_STATUS["unconfigured"],
        )
        lines = [
            f"Grupo: {msg['chat_name']}",
            f"Modo: {'Solo lectura' if msg.get('operation_mode') == 'read_only' else 'Operable'}",
            f"Mensaje Telegram #{msg['id']}",
            f"Configuración: {status_label}",
            msg["text"] or "(sin texto)",
        ]
        if msg.get("configuration_status") == "profile_disabled":
            lines.append("El lector actual sigue activo para este grupo.")
        elif (msg.get("configuration_active")
              and msg.get("configuration_status") == "unconfigured"):
            lines.append("Perfil personalizado activo: este mensaje no tiene regla y no se operará.")
        if signal:
            targets = _format_signal_targets(signal) or str(signal["tp"])
            if msg.get("visionarios_signal"):
                lines += [
                    "", "SEÑAL V2 DETECTADA:",
                    f"Dirección: {signal['direction']}",
                    f"Entrada: {signal.get('entry', '—')}",
                    f"Stop Loss: {signal.get('entry_sl', '—')}",
                    f"Reentrada: {signal.get('reentry', '—')} · SL: {signal.get('reentry_sl', '—')}",
                    f"TP: {targets or 'Pendiente'}",
                ]
            else:
                lines += ["", "SEÑAL DETECTADA (solo vista previa):", f"Dirección: {signal['direction']}", f"Entrada: {signal['entry_low']} – {signal['entry_high']}", f"Stop Loss: {signal['sl']}", f"TP1 / TP2 / TP3: {targets}"]
        if msg.get("configuration_action"):
            lines += [
                "",
                f"Acción configurada: {RULE_ACTION_LABELS.get(msg['configuration_action'], msg['configuration_action'])}",
            ]
            if msg.get("configuration_source"):
                source_name = "texto" if msg["configuration_source"] == "text" else "sticker"
                lines.append(f"Fuente de la regla: {source_name}")
            if msg["configuration_action"].endswith("_PROGRAMMED"):
                missing = _missing_programmed_fields(signal)
                if missing:
                    lines.append("Vista previa: faltan " + ", ".join(missing) + "; no se operará.")
        if msg.get("configuration_conflict"):
            lines += ["", "Hay reglas coincidentes con acciones distintas; este mensaje no se ejecutó."]
        if msg["media"]:
            lines += ["", f"Medio: {msg['media']}", f"Acción del sticker: {msg['sticker_action'] or 'no identificada'}", f"TP reconocido: {msg['tp_hit'] or 'no identificado'}", f"Guardado en: {msg['path']}"]
        elif msg["tp_hit"]:
            lines += ["", f"Aviso TP reconocido: TP{msg['tp_hit']} HIT"]
        self._set_detail("\n".join(lines))
        v2_group = uses_visionarios_strategy(msg.get("chat_name"))
        can_classify = bool(
            not v2_group and msg["is_sticker"] and msg["path"]
            and Path(msg["path"]).is_file()
        )
        self.classify_selected_sticker_button.configure(state="normal" if can_classify else "disabled")
        can_configure = bool(
            not v2_group and ((msg.get("text") or "").strip() or can_classify)
        )
        self.configure_message_button.configure(
            state="normal" if can_configure else "disabled",
        )
        self.group_rules_button.configure(state="disabled" if v2_group else "normal")

    def _selected_activity_message(self):
        selection = self.log.selection()
        return self._activity_messages.get(selection[0]) if selection else None

    def _group_operation_mode(self, chat_id: int) -> str:
        dialog = next((item for item in self.dialogs if int(item.id) == int(chat_id)), None)
        if dialog is None or not uses_visionarios_strategy(dialog.name):
            return "read_only"
        profile = self.group_rules.get("groups", {}).get(str(int(chat_id)), {})
        return "read_only" if profile.get("operation_mode") == "read_only" else "operable"

    def configure_group_modes(self) -> None:
        if not self.dialogs:
            messagebox.showinfo(
                "Grupos no disponibles", "Conecta Telegram para cargar y configurar tus grupos.",
                parent=self.root,
            )
            return
        selected_indices = self.group_listbox.curselection()
        if not selected_indices:
            messagebox.showinfo(
                "Selecciona los grupos",
                "Selecciona primero uno o varios grupos en la lista principal; aquí solo aparecerán esos grupos.",
                parent=self.root,
            )
            return
        selected_dialogs = [
            self.dialogs[index] for index in selected_indices
            if uses_visionarios_strategy(self.dialogs[index].name)
        ]
        if not selected_dialogs:
            messagebox.showinfo(
                "Sin grupos operables",
                "OroTelegramV2 solo permite configurar Visionarios VIP y Prueba Alertas. Los demás grupos siempre quedan en solo lectura.",
                parent=self.root,
            )
            return
        if self.group_rules_error:
            messagebox.showerror(
                "No se puede guardar la configuración",
                "Corrige primero el archivo de reglas por grupo:\n" + self.group_rules_error,
                parent=self.root,
            )
            return

        window = tk.Toplevel(self.root)
        window.title("Modo de grupos · OroTelegram")
        window.configure(bg="#10151b")
        window.transient(self.root)
        window.geometry("620x500")
        window.minsize(520, 380)
        window.grid_columnconfigure(0, weight=1)
        window.grid_rowconfigure(2, weight=1)
        tk.Label(
            window, text="MODO DE CADA GRUPO",
            bg="#10151b", fg="#e8edf2", font=("Segoe UI", 11, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 3))
        tk.Label(
            window,
            text="Operable: puede abrir y gestionar operaciones. Solo lectura: registra mensajes y stickers sin enviar órdenes ni cerrar posiciones.",
            bg="#10151b", fg="#9aa6b2", wraplength=575, justify="left",
            font=("Segoe UI", 8),
        ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))

        table_frame = tk.Frame(window, bg="#10151b")
        table_frame.grid(row=2, column=0, sticky="nsew", padx=14, pady=(0, 8))
        table_frame.grid_columnconfigure(0, weight=1)
        table_frame.grid_rowconfigure(0, weight=1)
        table = ttk.Treeview(
            table_frame, columns=("mode",), show="tree headings", selectmode="browse",
        )
        table.heading("#0", text="Grupo / canal")
        table.heading("mode", text="Modo")
        table.column("#0", width=390, stretch=True)
        table.column("mode", width=130, stretch=False, anchor="center")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        table.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        mode_labels = {"operable": "Operable", "read_only": "Solo lectura"}
        pending_modes = {}
        dialog_by_id = {str(int(dialog.id)): dialog for dialog in selected_dialogs}
        for dialog in selected_dialogs:
            chat_id = str(int(dialog.id))
            mode = self._group_operation_mode(int(chat_id))
            pending_modes[chat_id] = mode
            table.insert("", "end", iid=chat_id, text=dialog.name,
                         values=(mode_labels[mode],))

        editor = tk.Frame(window, bg="#18212a", padx=10, pady=8)
        editor.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
        editor.grid_columnconfigure(0, weight=1)
        selected_group = tk.StringVar(value="Selecciona un grupo de la lista")
        tk.Label(
            editor, textvariable=selected_group, bg="#18212a", fg="#d1dbe5",
            font=("Segoe UI", 8, "bold"), anchor="w",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 6))
        mode_var = tk.StringVar(value="Operable")
        mode_picker = ttk.Combobox(
            editor, textvariable=mode_var, values=("Operable", "Solo lectura"),
            state="readonly", width=18,
        )
        mode_picker.grid(row=1, column=0, sticky="w")
        current_id = {"value": None}

        def commit_picker(_event=None):
            chat_id = current_id["value"]
            if chat_id is None:
                return
            mode = "read_only" if mode_var.get() == "Solo lectura" else "operable"
            pending_modes[chat_id] = mode
            table.set(chat_id, "mode", mode_labels[mode])

        def select_group(_event=None):
            selected = table.selection()
            if not selected:
                current_id["value"] = None
                selected_group.set("Selecciona un grupo de la lista")
                return
            chat_id = selected[0]
            current_id["value"] = chat_id
            selected_group.set(dialog_by_id[chat_id].name)
            mode_var.set(mode_labels[pending_modes[chat_id]])

        mode_picker.bind("<<ComboboxSelected>>", commit_picker)
        table.bind("<<TreeviewSelect>>", select_group)
        button_row = tk.Frame(window, bg="#10151b")
        button_row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 12))
        tk.Button(
            button_row, text="GUARDAR MODOS",
            command=lambda: save_modes(), bg="#197a55", activebackground="#238f65",
            fg="white", activeforeground="white", relief="flat",
            padx=12, pady=6, font=("Segoe UI", 8, "bold"), cursor="hand2",
        ).pack(side="right")
        tk.Button(
            button_row, text="CERRAR", command=window.destroy,
            bg="#344454", activebackground="#405363", fg="white",
            activeforeground="white", relief="flat", padx=12, pady=6,
            font=("Segoe UI", 8, "bold"), cursor="hand2",
        ).pack(side="right", padx=(0, 8))

        def save_modes():
            commit_picker()
            busy_chat_ids = (
                self.visionarios_manager.active_chat_ids()
                if self.visionarios_manager else set()
            )
            blocked = [
                dialog_by_id[chat_id].name for chat_id, mode in pending_modes.items()
                if mode == "read_only" and int(chat_id) in busy_chat_ids
            ]
            if blocked:
                messagebox.showwarning(
                    "Hay operaciones activas",
                    "Termina las operaciones y pendientes de estos grupos antes de ponerlos en solo lectura:\n\n"
                    + "\n".join(blocked),
                    parent=window,
                )
                return
            updated = copy.deepcopy(self.group_rules)
            groups = updated.setdefault("groups", {})
            try:
                for chat_id, mode in pending_modes.items():
                    profile = copy.deepcopy(groups.get(chat_id, {}))
                    profile.setdefault("name", dialog_by_id[chat_id].name)
                    profile.setdefault("active", False)
                    profile.setdefault("rules", [])
                    profile["operation_mode"] = mode
                    groups[chat_id] = profile
                save_group_rules(updated, GROUP_RULES_FILE)
            except (OSError, ValueError) as exc:
                messagebox.showerror("No se guardaron los modos", str(exc), parent=window)
                return
            self.group_rules = updated
            self._refresh_activity_configuration_status()
            operable = sum(mode == "operable" for mode in pending_modes.values())
            read_only = len(pending_modes) - operable
            self.status.configure(
                text=f"Modos guardados · {operable} operables · {read_only} solo lectura",
                fg="#57d99a",
            )
            window.destroy()

        self._apply_theme_to(window, register=True)
        first_id = str(int(selected_dialogs[0].id))
        table.selection_set(first_id)
        table.focus(first_id)
        select_group()

    def _profile_for_group(self, chat_id: int) -> dict:
        return self.group_rules.get("groups", {}).get(str(int(chat_id)), {})

    def _persist_group_profile(self, chat_id: int, profile: dict) -> None:
        if self.group_rules_error:
            raise RuntimeError(
                "Corrige el archivo de reglas por grupo antes de guardar cambios: "
                + self.group_rules_error
            )
        updated = copy.deepcopy(self.group_rules)
        updated.setdefault("groups", {})[str(int(chat_id))] = profile
        save_group_rules(updated, GROUP_RULES_FILE)
        self.group_rules = updated
        self._refresh_activity_configuration_status()

    def _refresh_activity_configuration_status(self) -> None:
        for item_id, msg in self._activity_messages.items():
            profile = self._profile_for_group(msg["chat_id"])
            result = resolve_rules(
                profile,
                msg.get("text", ""),
                msg.get("path") if msg.get("is_sticker") else None,
            )
            msg["configuration_status"] = result["status"]
            msg["configuration_action"] = result["action"]
            msg["configuration_source"] = (result.get("rule") or {}).get("source")
            msg["configuration_scope"] = (result.get("rule") or {}).get("scope")
            msg["configuration_active"] = bool(profile.get("active"))
            msg["configuration_conflict"] = result["status"] == "conflict"
            _label, tag = CONFIGURATION_STATUS.get(
                result["status"], CONFIGURATION_STATUS["unconfigured"],
            )
            msg["activity_entry"] = msg.get("activity_base_entry", "")
            self.log.item(
                item_id,
                text=msg["activity_entry"],
                tags=("error",) if msg.get("sticker_error") else (tag,),
            )
            icon = self._make_activity_image(msg)
            self.log.item(item_id, image=icon)
            if icon is not None:
                self._activity_images[item_id] = icon
        self._refresh_activity_filter()

    def configure_selected_message(self, _event=None):
        msg = self._selected_activity_message()
        if msg is None:
            return "break"
        has_text = bool((msg.get("text") or "").strip())
        has_sticker = bool(
            msg.get("is_sticker") and msg.get("path")
            and Path(msg["path"]).is_file()
        )
        if not has_text and not has_sticker:
            messagebox.showinfo(
                "Mensaje no configurable",
                "Este mensaje no contiene texto ni un sticker guardado.",
                parent=self.root,
            )
            return "break"

        window = tk.Toplevel(self.root)
        window.title("Configurar mensaje del grupo")
        window.configure(bg="#10151b")
        window.transient(self.root)
        window.geometry("700x720")
        window.minsize(600, 620)
        profile = self._profile_for_group(msg["chat_id"])

        tk.Label(
            window,
            text=f"Configurar mensaje de {msg['chat_name']}",
            bg="#10151b", fg="#e8edf2", font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w", padx=16, pady=(14, 4))
        tk.Label(
            window,
            text="El mensaje histórico solo se analiza; guardar la regla no ejecuta operaciones.",
            bg="#10151b", fg="#e0a34a", wraplength=600, justify="left",
        ).pack(anchor="w", padx=16, pady=(0, 9))

        message_frame = tk.Frame(window, bg="#111820")
        message_frame.pack(fill="x", padx=16, pady=(0, 10))
        message_box = tk.Text(
            message_frame, height=4, bg="#111820", fg="#d1dbe5",
            font=("Segoe UI", 9), relief="flat", wrap="word",
        )
        message_scroll = ttk.Scrollbar(
            message_frame, orient="vertical", command=message_box.yview,
        )
        message_box.configure(yscrollcommand=message_scroll.set)
        message_box.pack(side="left", fill="x", expand=True)
        message_scroll.pack(side="right", fill="y")
        message_box.insert("1.0", msg.get("text") or "(sin texto)")
        message_box.configure(state="disabled")
        if has_sticker:
            if Image is None or ImageTk is None:
                tk.Label(
                    window, text="Vista del sticker no disponible (falta Pillow).",
                    bg="#10151b", fg="#e0a34a",
                ).pack(anchor="w", padx=16, pady=(0, 8))
            else:
                try:
                    with Image.open(msg["path"]) as source_image:
                        sticker_preview = source_image.copy()
                    sticker_preview.thumbnail((120, 120))
                    window.sticker_image_ref = ImageTk.PhotoImage(sticker_preview)
                    tk.Label(
                        window, image=window.sticker_image_ref, bg="#10151b",
                    ).pack(anchor="w", padx=16, pady=(0, 8))
                except (OSError, ValueError) as exc:
                    tk.Label(
                        window, text=f"No se pudo mostrar el sticker: {exc}",
                        bg="#10151b", fg="#ff7777", wraplength=600,
                    ).pack(anchor="w", padx=16, pady=(0, 8))

        form = tk.Frame(window, bg="#10151b")
        form.pack(fill="x", padx=16)
        tk.Label(
            form, text="Fuente de la regla", bg="#10151b", fg="#9aa6b2",
        ).grid(row=0, column=0, sticky="w", pady=4)
        source_values = []
        if has_text:
            source_values.append("Texto")
        if has_sticker:
            source_values.append("Sticker")
        source_var = tk.StringVar(
            value=(
                "Sticker"
                if msg.get("configuration_source") == "sticker" and has_sticker
                else "Texto" if has_text else "Sticker"
            ),
        )
        source_picker = ttk.Combobox(
            form, textvariable=source_var, values=source_values,
            state="readonly", width=25,
        )
        source_picker.grid(row=0, column=1, sticky="w", padx=8, pady=4)

        tk.Label(
            form, text="Interpretación", bg="#10151b", fg="#9aa6b2",
        ).grid(row=1, column=0, sticky="w", pady=4)
        parsed_signal = extract_signal(msg.get("text", ""))
        parsed_direction = (
            (parsed_signal or {}).get("direction")
            or extract_alert_direction(msg.get("text", ""))
        )
        if parsed_signal and not _missing_programmed_fields(parsed_signal):
            default_action = f"{parsed_direction}_PROGRAMMED"
        elif parsed_direction:
            default_action = f"{parsed_direction}_IMMEDIATE"
        elif msg.get("tp_hit") in {1, 2, 3}:
            default_action = f"TP{msg['tp_hit']}"
        elif msg.get("sticker_action") in {"BUY", "SELL"}:
            default_action = f"{msg['sticker_action']}_IMMEDIATE"
        elif msg.get("sticker_action") in {"TP1", "TP2", "TP3"}:
            default_action = msg["sticker_action"]
        else:
            default_action = "BUY_IMMEDIATE"
        if msg.get("configuration_action") in RULE_ACTIONS_BY_LABEL.values():
            default_action = msg["configuration_action"]
        action_var = tk.StringVar(value=RULE_ACTION_LABELS[default_action])
        action_picker = ttk.Combobox(
            form, textvariable=action_var,
            values=list(RULE_ACTIONS_BY_LABEL), state="readonly", width=25,
        )
        action_picker.grid(row=1, column=1, sticky="w", padx=8, pady=4)

        scope_var = tk.StringVar(value="message")
        tk.Label(
            form, text="Aplicar a", bg="#10151b", fg="#9aa6b2",
        ).grid(row=2, column=0, sticky="w", pady=4)
        scope_controls = tk.Frame(form, bg="#10151b")
        scope_controls.grid(row=2, column=1, sticky="w", padx=8, pady=4)
        tk.Radiobutton(
            scope_controls, text="Solo este mensaje",
            variable=scope_var, value="message",
            bg="#10151b", fg="#e8edf2", selectcolor="#202a34",
            activebackground="#10151b", activeforeground="#e8edf2",
        ).pack(anchor="w")
        tk.Radiobutton(
            scope_controls, text="Mensajes similares de este grupo",
            variable=scope_var, value="group",
            bg="#10151b", fg="#e8edf2", selectcolor="#202a34",
            activebackground="#10151b", activeforeground="#e8edf2",
        ).pack(anchor="w")
        if not has_text:
            scope_var.set("group")
            for child in scope_controls.winfo_children():
                child.configure(state="disabled")

        def display_value(value):
            return "" if value is None else str(value)

        parsed_targets = (parsed_signal or {}).get("tp") or []
        initial_fields = {
            "entry_low": display_value((parsed_signal or {}).get("entry_low")),
            "entry_high": display_value((parsed_signal or {}).get("entry_high")),
            "sl": display_value((parsed_signal or {}).get("sl")),
            "tp1": display_value(parsed_targets[0] if parsed_targets else None),
            "tp2": display_value(parsed_targets[1] if len(parsed_targets) > 1 else None),
            "tp3": (
                "Open" if (parsed_signal or {}).get("tp3_open")
                else display_value(parsed_targets[2] if len(parsed_targets) > 2 else None)
            ),
        }
        field_vars = {
            field: tk.StringVar(value=value)
            for field, value in initial_fields.items()
        }
        levels = tk.LabelFrame(
            window, text="Niveles detectados / corregibles (solo texto)",
            bg="#10151b", fg="#9aa6b2", labelanchor="nw",
        )
        levels.pack(fill="x", padx=16, pady=(8, 2))
        field_entries = {}
        level_labels = (
            ("entry_low", "Entrada desde"),
            ("entry_high", "Entrada hasta"),
            ("sl", "SL"),
            ("tp1", "TP1"),
            ("tp2", "TP2"),
            ("tp3", "TP3 (número u Open)"),
        )
        for index, (field, label) in enumerate(level_labels):
            row, column = divmod(index, 3)
            cell = tk.Frame(levels, bg="#10151b")
            cell.grid(row=row, column=column, sticky="ew", padx=6, pady=4)
            tk.Label(
                cell, text=label, bg="#10151b", fg="#9aa6b2",
                font=("Segoe UI", 8),
            ).pack(anchor="w")
            entry = tk.Entry(
                cell, textvariable=field_vars[field], width=17,
                bg="#111820", fg="#e8edf2", insertbackground="white",
                relief="flat", font=("Segoe UI", 9),
            )
            entry.pack(fill="x", ipady=3)
            field_entries[field] = entry
            levels.grid_columnconfigure(column, weight=1)

        active_var = tk.BooleanVar(value=bool(profile.get("active")))
        tk.Checkbutton(
            window, text="Activar el perfil personalizado de este grupo",
            variable=active_var, bg="#10151b", fg="#e8edf2",
            selectcolor="#202a34", activebackground="#10151b",
            activeforeground="#e8edf2",
        ).pack(anchor="w", padx=16, pady=(8, 4))
        preview = tk.Text(
            window, height=6, bg="#111820", fg="#d1dbe5",
            font=("Segoe UI", 9), relief="flat", wrap="word",
        )
        preview.pack(fill="both", expand=True, padx=16, pady=(5, 10))

        def update_preview(*_args):
            source = "text" if source_var.get() == "Texto" else "sticker"
            action = RULE_ACTIONS_BY_LABEL.get(action_var.get(), default_action)
            can_edit_fields = source == "text" and action.endswith("_PROGRAMMED")
            for entry in field_entries.values():
                entry.configure(state="normal" if can_edit_fields else "disabled")
            preview_signal = None
            field_error = None
            if source == "text":
                if can_edit_fields:
                    try:
                        preview_signal = _signal_values_from_fields(
                            {field: var.get() for field, var in field_vars.items()},
                            action.split("_", 1)[0],
                        )
                    except ValueError as exc:
                        field_error = str(exc)
                else:
                    preview_signal = parsed_signal
            lines = [
                "VISTA PREVIA · no ejecuta operaciones",
                f"Fuente seleccionada: {'texto' if source == 'text' else 'sticker asignado manualmente'}",
                f"Acción: {RULE_ACTION_LABELS[action]}",
            ]
            if source == "text":
                if preview_signal and any(
                    value is not None
                    for value in (
                        preview_signal["entry_low"], preview_signal["sl"],
                        *preview_signal["tp"],
                    )
                ):
                    targets = " / ".join(
                        "Open" if value is None and preview_signal["tp3_open"]
                        else str(value)
                        for value in preview_signal["tp"]
                    )
                    lines += [
                        f"Dirección detectada: {parsed_direction or 'no identificada'}",
                        f"Entrada: {preview_signal['entry_low']} – {preview_signal['entry_high']}",
                        f"SL: {preview_signal['sl']}",
                        f"TP1 / TP2 / TP3: {targets}",
                    ]
                elif action.endswith("_PROGRAMMED") and not field_error:
                    lines.append("No se detectó una señal completa con el lector actual.")
                else:
                    detected_direction = extract_alert_direction(msg.get("text", ""))
                    if detected_direction:
                        lines.append(f"Dirección detectada: {detected_direction}")
                    if (action.endswith("_IMMEDIATE") and detected_direction
                            and detected_direction != action.split("_", 1)[0]):
                        lines.append(
                            f"La dirección elegida corregirá la detectada "
                            f"({detected_direction} → {action.split('_', 1)[0]})."
                        )
                if field_error:
                    lines.append("Error en los niveles: " + field_error)
                if (action.endswith("_PROGRAMMED") and parsed_direction
                        and parsed_direction != action.split("_", 1)[0]):
                    lines.append(
                        f"La dirección elegida corregirá la detectada "
                        f"({parsed_direction} → {action.split('_', 1)[0]})."
                    )
            if action.endswith("_IMMEDIATE"):
                lines.append(
                    "Cuando llegue un mensaje coincidente y la copia DEMO esté armada, "
                    "abrirá la entrada inmediata e ignorará sus niveles en esta entrada. "
                    "Una señal completa posterior necesitará "
                    "su propia regla para configurar niveles."
                )
            elif action.endswith("_PROGRAMMED"):
                missing = (
                    _missing_programmed_fields(preview_signal)
                    if not field_error else ["valores numéricos válidos"]
                )
                if field_error:
                    lines.append("Corrige los campos antes de guardar: " + field_error)
                else:
                    lines.append(
                        "La señal programada no operará mientras falten: "
                        + (", ".join(missing) if missing else "ningún campo requerido")
                        + "."
                    )
                if not field_error and not missing:
                    lines.append(
                        "Cuando llegue un mensaje coincidente y la copia DEMO esté armada, "
                        "usará la lógica actual de entrada programada."
                    )
            else:
                lines.append(
                    f"Aplicará TP{action[-1]} solo a la secuencia activa de este grupo; "
                    "no abrirá una operación."
                )
            if source == "sticker":
                lines.append("El sticker no se interpreta automáticamente; se asociará a la acción elegida.")
            if scope_var.get() == "group" and source == "text":
                lines.append("La regla similar conservará la estructura y permitirá variar precios de 3–5 dígitos.")
                if action.endswith("_PROGRAMMED") and preview_signal and not field_error:
                    try:
                        _derive_signal_capture_indices(
                            msg.get("text", ""), parsed_signal, preview_signal,
                        )
                    except ValueError as exc:
                        lines.append("No se puede generalizar esta corrección: " + str(exc))
            if active_var.get():
                try:
                    candidate = create_rule(
                        source,
                        scope_var.get(),
                        action,
                        text=msg.get("text", ""),
                        sticker_path=msg.get("path") if source == "sticker" else None,
                    )
                    preview_profile = copy.deepcopy(profile)
                    preview_profile["active"] = True
                    preview_profile.setdefault("rules", []).append(candidate)
                    if resolve_rules(
                        preview_profile,
                        msg.get("text", ""),
                        msg.get("path") if msg.get("is_sticker") else None,
                    )["status"] == "conflict":
                        lines.append(
                            "ADVERTENCIA: otra regla coincide con una acción distinta; "
                            "este mensaje quedaría sin ejecutar hasta resolver el conflicto."
                        )
                except (OSError, ValueError) as exc:
                    lines.append(f"No se puede guardar todavía: {exc}")
            else:
                lines.append(
                    "El perfil quedará desactivado; seguirá funcionando el lector actual."
                )
            preview.configure(state="normal")
            preview.delete("1.0", "end")
            preview.insert("end", "\n".join(lines))
            preview.configure(state="disabled")

        source_var.trace_add("write", update_preview)
        action_var.trace_add("write", update_preview)
        scope_var.trace_add("write", update_preview)
        active_var.trace_add("write", update_preview)
        for variable in field_vars.values():
            variable.trace_add("write", update_preview)
        update_preview()

        buttons = tk.Frame(window, bg="#10151b")
        buttons.pack(fill="x", padx=16, pady=(0, 14))

        def save_rule():
            source = "text" if source_var.get() == "Texto" else "sticker"
            action = RULE_ACTIONS_BY_LABEL.get(action_var.get())
            try:
                rule = create_rule(
                    source,
                    scope_var.get(),
                    action,
                    text=msg.get("text", ""),
                    sticker_path=msg.get("path") if source == "sticker" else None,
                )
                if source == "text" and action.endswith("_PROGRAMMED"):
                    configured_signal = _signal_values_from_fields(
                        {field: var.get() for field, var in field_vars.items()},
                        action.split("_", 1)[0],
                    )
                    if scope_var.get() == "message":
                        rule["signal_override"] = configured_signal
                    else:
                        rule["signal_field_captures"] = _derive_signal_capture_indices(
                            msg.get("text", ""),
                            parsed_signal,
                            configured_signal,
                        )
                updated_profile = copy.deepcopy(
                    self._profile_for_group(msg["chat_id"])
                )
                updated_profile.setdefault("name", msg["chat_name"])
                updated_profile.setdefault("active", False)
                existing_profile = copy.deepcopy(
                    self._profile_for_group(msg["chat_id"])
                )
                matching_indices = [
                    index for index, existing in enumerate(existing_profile.get("rules", []))
                    if existing.get("source") == source
                    and rule_matches(
                        existing,
                        msg.get("text", ""),
                        msg.get("path") if source == "sticker" else None,
                    )
                ]
                if len(matching_indices) == 1:
                    old_index = matching_indices[0]
                    rule["id"] = existing_profile["rules"][old_index].get(
                        "id", rule["id"],
                    )
                    updated_profile["rules"] = list(
                        existing_profile.get("rules", [])
                    )
                    updated_profile["rules"][old_index] = rule
                else:
                    updated_profile.setdefault("rules", []).append(rule)
                updated_profile["active"] = bool(active_var.get())
                self._persist_group_profile(msg["chat_id"], updated_profile)
            except (OSError, RuntimeError, ValueError) as exc:
                messagebox.showerror(
                    "No se pudo guardar la regla", str(exc), parent=window,
                )
                return
            self._set_detail(
                f"Regla guardada para {msg['chat_name']}.\n"
                "El mensaje histórico no se ejecutó."
            )
            window.destroy()

        tk.Button(
            buttons, text="GUARDAR REGLA", command=save_rule,
            bg="#197a55", activebackground="#238f65", fg="white",
            relief="flat", padx=12, pady=6,
        ).pack(side="right")
        tk.Button(
            buttons, text="CANCELAR", command=window.destroy,
            bg="#344454", activebackground="#405363", fg="white",
            relief="flat", padx=12, pady=6,
        ).pack(side="right", padx=(0, 8))
        return "break"

    def manage_selected_group_rules(self):
        msg = self._selected_activity_message()
        if msg is None:
            return
        chat_id = int(msg["chat_id"])
        profile = copy.deepcopy(self._profile_for_group(chat_id))
        profile.setdefault("name", msg["chat_name"])
        profile.setdefault("active", False)
        profile.setdefault("rules", [])
        window = tk.Toplevel(self.root)
        window.title(f"Reglas · {msg['chat_name']}")
        window.configure(bg="#10151b")
        window.transient(self.root)
        window.resizable(False, False)
        tk.Label(
            window, text=f"Perfil del grupo: {msg['chat_name']}",
            bg="#10151b", fg="#e8edf2", font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", padx=14, pady=(12, 4))
        tk.Label(
            window,
            text="Desactivado: se conserva el lector actual. Activado: solo actúan las reglas de este grupo.",
            bg="#10151b", fg="#9aa6b2", wraplength=510, justify="left",
        ).pack(anchor="w", padx=14, pady=(0, 8))
        rules_list = tk.Listbox(
            window, width=72, height=12, bg="#111820", fg="#e8edf2",
            selectbackground="#197a55", relief="flat",
        )
        rules_list.pack(fill="both", expand=True, padx=14, pady=4)

        def refresh_rules():
            rules_list.delete(0, "end")
            for rule in profile["rules"]:
                source = "texto" if rule["source"] == "text" else "sticker"
                scope = (
                    "solo mensaje" if rule["scope"] == "message"
                    else "reutilizable"
                )
                sample = (
                    " ".join(rule.get("sample_text", "").split())[:42]
                    if rule["source"] == "text"
                    else rule.get("sticker_sha256", "")[:12]
                )
                rules_list.insert(
                    "end",
                    f"{source} · {scope} · "
                    f"{RULE_ACTION_LABELS.get(rule['action'], rule['action'])} · {sample}",
                )
            active_button.configure(
                text=("DESACTIVAR PERFIL" if profile["active"] else "ACTIVAR PERFIL"),
                state="normal" if profile["rules"] else "disabled",
            )

        def toggle_profile():
            profile["active"] = not profile["active"]
            try:
                self._persist_group_profile(chat_id, profile)
            except (OSError, RuntimeError, ValueError) as exc:
                profile["active"] = not profile["active"]
                messagebox.showerror(
                    "No se pudo actualizar el perfil", str(exc), parent=window,
                )
                return
            refresh_rules()

        def remove_rule():
            selection = rules_list.curselection()
            if not selection:
                return
            was_active = profile["active"]
            removed = profile["rules"].pop(selection[0])
            if not profile["rules"]:
                profile["active"] = False
            try:
                self._persist_group_profile(chat_id, profile)
            except (OSError, RuntimeError, ValueError) as exc:
                profile["rules"].insert(selection[0], removed)
                profile["active"] = was_active
                messagebox.showerror(
                    "No se pudo eliminar la regla", str(exc), parent=window,
                )
                return
            refresh_rules()

        actions = tk.Frame(window, bg="#10151b")
        actions.pack(fill="x", padx=14, pady=(6, 12))
        active_button = tk.Button(
            actions, command=toggle_profile,
            bg="#197a55", activebackground="#238f65", fg="white",
            relief="flat", padx=9, pady=5,
        )
        active_button.pack(side="left")
        tk.Button(
            actions, text="ELIMINAR REGLA", command=remove_rule,
            bg="#8d3540", activebackground="#a3424e", fg="white",
            relief="flat", padx=9, pady=5,
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            actions, text="CERRAR", command=window.destroy,
            bg="#344454", activebackground="#405363", fg="white",
            relief="flat", padx=9, pady=5,
        ).pack(side="right")
        refresh_rules()

    def _show_activity_context_menu(self, event):
        item_id = self.log.identify_row(event.y)
        if not item_id:
            return
        self.log.selection_set(item_id)
        self.log.focus(item_id)
        self.show_selected()
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(
            label="Configurar este mensaje",
            command=self.configure_selected_message,
        )
        menu.add_command(
            label="Reglas y perfil del grupo",
            command=self.manage_selected_group_rules,
        )
        if self.classify_selected_sticker_button["state"] == "normal":
            menu.add_command(
                label="Clasificar sticker (lector actual)",
                command=self.classify_selected_sticker,
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def classify_selected_sticker(self) -> None:
        selected_items = self.log.selection()
        if not selected_items:
            messagebox.showinfo("Selecciona un sticker", "Selecciona primero un sticker recibido en el registro.")
            return
        message = self._activity_messages.get(selected_items[0])
        if message is None:
            messagebox.showinfo("Selecciona un sticker", "Selecciona primero un sticker recibido en el registro.")
            return
        if not message["is_sticker"] or not message["path"] or not Path(message["path"]).is_file():
            messagebox.showinfo("Sticker no disponible", "El mensaje seleccionado no contiene un sticker guardado.")
            return
        self._open_sticker_classifier(message["path"], message.get("document_id"), message.get("chat_name", ""))

    def choose_saved_sticker(self) -> None:
        path = filedialog.askopenfilename(
            title="Seleccionar sticker guardado",
            initialdir=str(MEDIA_DIR),
            filetypes=(("Imágenes", "*.webp *.png *.jpg *.jpeg *.gif"), ("Todos los archivos", "*.*")),
        )
        if path:
            self._open_sticker_classifier(path, None, "archivo local")

    def _open_sticker_classifier(self, path: str, document_id=None, source: str = "") -> None:
        window = tk.Toplevel(self.root)
        window.title("Clasificar sticker")
        window.configure(bg="#10151b")
        window.transient(self.root)
        window.resizable(False, False)
        if Image is None or ImageTk is None:
            window.destroy()
            messagebox.showerror(
                "Vista previa no disponible",
                "Falta Pillow. Ejecuta setup.ps1 para instalar los requisitos.",
            )
            return
        tk.Label(
            window, text=f"Sticker de {source}" if source else "Sticker",
            bg="#10151b", fg="#e8edf2", font=("Segoe UI", 11, "bold"),
        ).pack(padx=16, pady=(14, 8))
        try:
            with Image.open(path) as source_image:
                preview = source_image.copy()
            preview.thumbnail((320, 320))
            image_ref = ImageTk.PhotoImage(preview)
            image_label = tk.Label(window, image=image_ref, bg="#10151b")
            image_label.image = image_ref
            image_label.pack(padx=16, pady=(0, 10))
        except (OSError, ValueError) as exc:
            window.destroy()
            messagebox.showerror("No se pudo mostrar el sticker", str(exc))
            return

        tk.Label(
            window, text="¿Qué significa este sticker?",
            bg="#10151b", fg="#9aa6b2",
        ).pack(padx=12, pady=(0, 8))
        actions = tk.Frame(window, bg="#10151b")
        actions.pack(padx=12, pady=(0, 14))
        for action in ("BUY", "SELL", "TP1", "TP2", "TP3"):
            tk.Button(
                actions, text=action,
                command=lambda selected=action: self._save_sticker_classification(
                    window, path, document_id, selected,
                ),
                bg="#197a55" if action in {"BUY", "SELL"} else "#344454",
                fg="white", relief="flat", padx=10, pady=6,
            ).pack(side="left", padx=3)

    def _save_sticker_classification(self, window, path: str, document_id, action: str) -> None:
        try:
            persist_sticker_action(path, document_id, action, STICKER_ACTIONS_FILE)
        except (OSError, ValueError) as exc:
            messagebox.showerror("No se pudo guardar la clasificación", str(exc), parent=window)
            return
        self._set_detail(f"Sticker clasificado como {action}.\nSe reconocerá en los próximos mensajes de Telegram.")
        window.destroy()

    def _set_detail(self, text: str) -> None:
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("Grupo:", "Mensaje Telegram #", "Configuración:")):
                tag = "meta"
            elif stripped.startswith(("SEÑAL DETECTADA", "Acción configurada:", "Medio:")):
                tag = "section"
            elif stripped.startswith(("Dirección:", "Entrada:", "Stop Loss:", "TP1 / TP2 / TP3:")):
                tag = "accent"
            else:
                tag = None
            self.detail.insert("end", line + "\n", tag or ())
        self.detail.configure(state="disabled")

    def close(self) -> None:
        if self.visionarios_manager and self.visionarios_manager.is_busy:
            if not messagebox.askyesno(
                "Secuencia de MT5 abierta",
                "Hay operaciones u órdenes pendientes de Visionarios. MT5 conservará los SL/TP actuales, pero al cerrar OroTelegramV2 dejará de vigilar pendientes, activar BE a precio de entrada y gestionar el Crucero. ¿Cerrar de todas formas?",
            ):
                return
        if self.client and self.loop:
            if self.listener_active:
                asyncio.run_coroutine_threadsafe(self._stop_listener(), self.loop)
            asyncio.run_coroutine_threadsafe(self.client.disconnect(), self.loop)
        if self.control_task and not self.control_task.done():
            self.control_task.cancel()
        if self.mobile_httpd:
            try:
                self.mobile_stream_stop.set()
                self.mobile_httpd.shutdown()
                self.mobile_httpd.server_close()
            except OSError:
                pass
        if self.mobile_tunnel and self.mobile_tunnel.poll() is None:
            try:
                self.mobile_tunnel.terminate()
                self.mobile_tunnel.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.mobile_tunnel.kill()
                except OSError:
                    pass
        self.root.destroy()


if __name__ == "__main__":
    TelegramMonitor().root.mainloop()
