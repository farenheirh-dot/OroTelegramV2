"""Persist user-defined actions for Telegram stickers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


STICKER_ACTIONS = frozenset({"BUY", "SELL", "TP1", "TP2", "TP3"})


def _keys_for_sticker(path: str, document_id: int | str | None) -> list[str]:
    keys = []
    if document_id is not None:
        keys.append(f"document:{document_id}")
    sticker_path = Path(path) if path else None
    if sticker_path is not None and sticker_path.is_file():
        digest = hashlib.sha256(sticker_path.read_bytes()).hexdigest()
        keys.append(f"sha256:{digest}")
    return keys


def _load_actions(store_path: Path) -> dict[str, str]:
    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("El archivo de acciones de stickers debe contener un objeto JSON.")
    if any(not isinstance(key, str) or not isinstance(action, str)
           or action not in STICKER_ACTIONS
           for key, action in data.items()):
        raise ValueError("El archivo de acciones de stickers contiene una acción no válida.")
    return data


def find_sticker_action(path: str, document_id: int | str | None,
                        store_path: Path) -> str | None:
    keys = _keys_for_sticker(path, document_id)
    if not keys:
        return None
    actions = _load_actions(store_path)
    return next((actions[key] for key in keys if key in actions), None)


def save_sticker_action(path: str, document_id: int | str | None, action: str,
                        store_path: Path) -> None:
    if action not in STICKER_ACTIONS:
        raise ValueError(f"Acción de sticker no válida: {action}")
    keys = _keys_for_sticker(path, document_id)
    if not keys:
        raise ValueError("El sticker no tiene archivo ni identificador disponible.")

    actions = _load_actions(store_path)
    for key in keys:
        actions[key] = action
    store_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = store_path.with_suffix(".tmp")
    temporary_path.write_text(
        json.dumps(actions, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(store_path)

