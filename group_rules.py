"""Persist and resolve user-defined message rules for individual Telegram groups."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from pathlib import Path


RULE_ACTIONS = frozenset({
    "BUY_IMMEDIATE", "SELL_IMMEDIATE", "BUY_PROGRAMMED", "SELL_PROGRAMMED",
    "TP1", "TP2", "TP3",
})
RULE_SOURCES = frozenset({"text", "sticker"})
RULE_SCOPES = frozenset({"message", "group"})
GROUP_OPERATION_MODES = frozenset({"operable", "read_only"})
RULE_STORE_VERSION = 1


def empty_store() -> dict:
    return {"version": RULE_STORE_VERSION, "groups": {}}


def normalize_rule_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").upper()
    normalized = "".join(
        " " if unicodedata.category(char) in {"So", "Sk", "Cf"}
        or char in {"\ufe0e", "\ufe0f", "\u20e3"} else char
        for char in normalized
    )
    return " ".join(normalized.split())


def _price_pattern(text: str) -> str:
    normalized = normalize_rule_text(text)
    labels = re.compile(
        r"(?<![A-Z0-9])(?:ENTRY(?:\s+PRICE)?|ENTRADA|STOP\s+LOSS|SL|"
        r"TP\s*[123]|[123](?:ST|ND|RD|TH)?\s*TP)(?![A-Z0-9])"
        r"\s*[:=\-]?\s*(\d{3,5}(?:[.,]\d+)?)"
        r"(?:\s*[-–]\s*(\d{3,5}(?:[.,]\d+)?))?"
    )
    spans = []
    for match in labels.finditer(normalized):
        spans.append(match.span(1))
        if match.group(2):
            spans.append(match.span(2))
    parts = []
    start = 0
    for span_start, span_end in spans:
        parts.append(re.escape(normalized[start:span_start]))
        parts.append(r"\d{3,5}(?:[.,]\d+)?")
        start = span_end
    parts.append(re.escape(normalized[start:]))
    expression = "".join(parts)
    return re.sub(r"(?:\\ )+", r"\\s+", expression)


def sticker_fingerprint(path: str | Path | None) -> str | None:
    if not path:
        return None
    sticker_path = Path(path)
    if not sticker_path.is_file():
        return None
    return hashlib.sha256(sticker_path.read_bytes()).hexdigest()


def create_rule(
    source: str,
    scope: str,
    action: str,
    text: str = "",
    sticker_path: str | Path | None = None,
) -> dict:
    if source not in RULE_SOURCES:
        raise ValueError(f"Fuente de regla no válida: {source}")
    if scope not in RULE_SCOPES:
        raise ValueError(f"Alcance de regla no válido: {scope}")
    if action not in RULE_ACTIONS:
        raise ValueError(f"Acción de regla no válida: {action}")

    rule = {
        "id": uuid.uuid4().hex,
        "source": source,
        "scope": scope,
        "action": action,
    }
    if source == "text":
        normalized = normalize_rule_text(text)
        if not normalized:
            raise ValueError("La regla de texto necesita un mensaje de ejemplo.")
        rule["sample_text"] = text
        if scope == "message":
            rule["text_key"] = normalized
        else:
            rule["text_pattern"] = _price_pattern(text)
    else:
        fingerprint = sticker_fingerprint(sticker_path)
        if fingerprint is None:
            raise ValueError("No se pudo leer el sticker para crear la regla.")
        rule["sticker_sha256"] = fingerprint
    return rule


def rule_matches(
    rule: dict,
    text: str = "",
    sticker_path: str | Path | None = None,
) -> bool:
    source = rule.get("source")
    if source == "text":
        if rule.get("scope") == "message":
            return normalize_rule_text(text) == rule.get("text_key")
        pattern = rule.get("text_pattern")
        return bool(pattern and re.fullmatch(pattern, normalize_rule_text(text)))
    if source == "sticker":
        fingerprint = sticker_fingerprint(sticker_path)
        return bool(fingerprint and fingerprint == rule.get("sticker_sha256"))
    return False


def resolve_rules(
    profile: dict | None,
    text: str = "",
    sticker_path: str | Path | None = None,
) -> dict:
    profile = profile or {}
    matches = [
        rule for rule in profile.get("rules", [])
        if rule_matches(rule, text, sticker_path)
    ]
    actions = {rule.get("action") for rule in matches}
    active = bool(profile.get("active"))

    if not matches:
        return {
            "status": "unconfigured",
            "active": active,
            "rule": None,
            "action": None,
        }
    if not active:
        selected = matches[0] if len(actions) == 1 else None
        return {
            "status": "profile_disabled",
            "active": False,
            "rule": selected,
            "action": selected.get("action") if selected else None,
        }
    if len(actions) > 1:
        return {
            "status": "conflict",
            "active": True,
            "rule": None,
            "action": None,
        }

    selected = next(
        (rule for rule in matches if rule.get("scope") == "message"),
        matches[0],
    )
    return {
        "status": "one_off" if selected.get("scope") == "message" else "group_rule",
        "active": True,
        "rule": selected,
        "action": selected.get("action"),
    }


def load_group_rules(path: str | Path) -> dict:
    store_path = Path(path)
    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty_store()
    _validate_store(data)
    return data


def save_group_rules(data: dict, path: str | Path) -> None:
    _validate_store(data)
    store_path = Path(path)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = store_path.with_suffix(store_path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(store_path)


def _validate_store(data: dict) -> None:
    if (not isinstance(data, dict)
            or data.get("version") != RULE_STORE_VERSION
            or not isinstance(data.get("groups"), dict)):
        raise ValueError("El archivo de reglas por grupo tiene un formato no válido.")
    for group_id, profile in data["groups"].items():
        if (not isinstance(group_id, str) or not isinstance(profile, dict)
                or not isinstance(profile.get("name", ""), str)
                or not isinstance(profile.get("active", False), bool)
                or not isinstance(profile.get("rules", []), list)
                or profile.get("operation_mode", "operable") not in GROUP_OPERATION_MODES):
            raise ValueError("El archivo de reglas por grupo contiene un perfil no válido.")
        for rule in profile.get("rules", []):
            if (not isinstance(rule, dict)
                    or rule.get("source") not in RULE_SOURCES
                    or rule.get("scope") not in RULE_SCOPES
                    or rule.get("action") not in RULE_ACTIONS):
                raise ValueError("El archivo de reglas por grupo contiene una regla no válida.")
            if rule["source"] == "text":
                key = "text_key" if rule["scope"] == "message" else "text_pattern"
                if not isinstance(rule.get(key), str) or not rule.get(key):
                    raise ValueError("Una regla de texto no contiene su criterio de coincidencia.")
                if not isinstance(rule.get("sample_text"), str):
                    raise ValueError("Una regla de texto no conserva su mensaje de ejemplo.")
                if rule["scope"] == "group":
                    try:
                        re.compile(rule[key])
                    except re.error as exc:
                        raise ValueError("Una regla reutilizable contiene un patrón no válido.") from exc
                override = rule.get("signal_override")
                if override is not None and (
                    not isinstance(override, dict)
                    or not isinstance(override.get("tp"), list)
                    or len(override["tp"]) != 3
                    or not isinstance(override.get("tp3_open", False), bool)
                    or any(
                        value is not None and (
                            isinstance(value, bool) or not isinstance(value, (int, float))
                        )
                        for value in [
                            override.get("entry_low"),
                            override.get("entry_high"),
                            override.get("sl"),
                            *override.get("tp", []),
                        ]
                    )
                ):
                    raise ValueError("Una regla de texto contiene niveles corregidos no válidos.")
                captures = rule.get("signal_field_captures")
                if captures is not None:
                    indices = captures.get("indices") if isinstance(captures, dict) else None
                    sample_prices = re.findall(
                        r"(?<![A-Z0-9])\d{3,5}(?:[.,]\d+)?(?![A-Z0-9])",
                        normalize_rule_text(rule["sample_text"]),
                    )
                    if (not isinstance(indices, dict)
                            or any(field not in {
                                "entry_low", "entry_high", "sl", "tp1", "tp2", "tp3",
                            } or type(index) is not int or index < 0
                                   or index >= len(sample_prices)
                                   for field, index in indices.items())
                            or not isinstance(captures.get("tp3_open", False), bool)):
                        raise ValueError("Una regla reutilizable contiene capturas no válidas.")
            elif (not isinstance(rule.get("sticker_sha256"), str)
                  or not re.fullmatch(r"[a-f0-9]{64}", rule["sticker_sha256"])):
                raise ValueError("Una regla de sticker contiene una huella no válida.")

