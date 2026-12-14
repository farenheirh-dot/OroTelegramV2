"""Protect small local secrets with Windows DPAPI for the current user."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import platform
from ctypes import wintypes


APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
LOGIN_TEMPLATE = APP_DIR / "telegram_login.dpapi"
CONTROL_BOT_CONFIG = APP_DIR / "telegram_control.dpapi"
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data: bytes, protect: bool) -> bytes:
    if platform.system() != "Windows":
        raise RuntimeError("La plantilla cifrada requiere Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p

    source_buffer = ctypes.create_string_buffer(data)
    source = DATA_BLOB(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DATA_BLOB()
    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = (ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.c_void_p,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(DATA_BLOB))
        function.restype = wintypes.BOOL
        ok = function(ctypes.byref(source), "OroTelegram local secret", None, None,
                      None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
    else:
        function = crypt32.CryptUnprotectData
        description = ctypes.c_void_p()
        function.argtypes = (ctypes.POINTER(DATA_BLOB), ctypes.POINTER(ctypes.c_void_p),
                             ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                             wintypes.DWORD, ctypes.POINTER(DATA_BLOB))
        function.restype = wintypes.BOOL
        ok = function(ctypes.byref(source), ctypes.byref(description), None, None,
                      None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(output))
        if description:
            kernel32.LocalFree(description)
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def save_login_template(api_id: str, api_hash: str, phone: str) -> None:
    value = json.dumps({"api_id": api_id, "api_hash": api_hash, "phone": phone},
                       ensure_ascii=False).encode("utf-8")
    encrypted = _crypt(value, protect=True)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    temporary = LOGIN_TEMPLATE.with_suffix(".tmp")
    temporary.write_bytes(encrypted)
    temporary.replace(LOGIN_TEMPLATE)


def save_control_bot_config(token: str, authorized_user_id: int | None) -> None:
    if not token.strip():
        raise ValueError("El token del bot de Telegram está vacío.")
    if authorized_user_id is not None and int(authorized_user_id) <= 0:
        raise ValueError("El identificador autorizado de Telegram no es válido.")
    value = json.dumps({
        "token": token.strip(),
        "authorized_user_id": int(authorized_user_id) if authorized_user_id is not None else None,
    }).encode("utf-8")
    encrypted = _crypt(value, protect=True)
    APP_DIR.mkdir(parents=True, exist_ok=True)
    temporary = CONTROL_BOT_CONFIG.with_suffix(".tmp")
    temporary.write_bytes(encrypted)
    temporary.replace(CONTROL_BOT_CONFIG)


def load_control_bot_config() -> dict | None:
    try:
        clear = _crypt(CONTROL_BOT_CONFIG.read_bytes(), protect=False)
    except FileNotFoundError:
        return None
    value = json.loads(clear.decode("utf-8"))
    if not isinstance(value, dict) or not str(value.get("token", "")).strip():
        raise ValueError("La configuración cifrada del bot de Telegram no es válida.")
    authorized_user_id = value.get("authorized_user_id")
    if authorized_user_id is not None:
        authorized_user_id = int(authorized_user_id)
        if authorized_user_id <= 0:
            raise ValueError("El usuario autorizado del bot de Telegram no es válido.")
    return {
        "token": str(value["token"]).strip(),
        "authorized_user_id": authorized_user_id,
    }


def delete_control_bot_config() -> None:
    try:
        CONTROL_BOT_CONFIG.unlink()
    except FileNotFoundError:
        pass


def load_login_template() -> dict | None:
    try:
        clear = _crypt(LOGIN_TEMPLATE.read_bytes(), protect=False)
        value = json.loads(clear.decode("utf-8"))
        if not isinstance(value, dict):
            return None
        return {key: str(value.get(key, "")) for key in ("api_id", "api_hash", "phone")}
    except FileNotFoundError:
        return None


def delete_login_template() -> None:
    try:
        LOGIN_TEMPLATE.unlink()
    except FileNotFoundError:
        pass

