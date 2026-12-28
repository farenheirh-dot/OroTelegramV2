"""Read-only local bridge between the desktop MetaTrader 5 terminal and Android."""
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import MetaTrader5 as mt5
except ImportError as exc:
    raise SystemExit("Falta MetaTrader5. Instala bridge/requirements.txt en Python 64-bit.") from exc

HOST = "127.0.0.1"
PORT = 8765
TOKEN_FILE = Path(__file__).with_name("access.token")
MT5_LOCK = threading.Lock()


def get_token() -> str:
    if TOKEN_FILE.exists():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(36)
    TOKEN_FILE.write_text(token, encoding="utf-8")
    return token


def side_name(kind: int, pending: bool = False) -> str:
    if not pending:
        return "BUY" if kind == mt5.POSITION_TYPE_BUY else "SELL"
    return {
        mt5.ORDER_TYPE_BUY_LIMIT: "BUY LIMIT",
        mt5.ORDER_TYPE_SELL_LIMIT: "SELL LIMIT",
        mt5.ORDER_TYPE_BUY_STOP: "BUY STOP",
        mt5.ORDER_TYPE_SELL_STOP: "SELL STOP",
        mt5.ORDER_TYPE_BUY_STOP_LIMIT: "BUY STOP LIMIT",
        mt5.ORDER_TYPE_SELL_STOP_LIMIT: "SELL STOP LIMIT",
    }.get(kind, "PENDING")


def progress_for(side: str, market: float, sl: float, tp: float) -> int:
    # Map risk-to-target to left-to-right. For both directions, favorable movement advances right.
    if sl <= 0 or tp <= 0 or sl == tp:
        return 50
    if side.startswith("BUY"):
        value = (market - sl) / (tp - sl)
    else:
        value = (sl - market) / (sl - tp)
    return max(0, min(100, round(value * 100)))


def snapshot() -> dict:
    with MT5_LOCK:
        return _snapshot_locked()


def _snapshot_locked() -> dict:
    if not mt5.initialize():
        return {"ok": False, "error": f"No se pudo leer MT5: {mt5.last_error()}", "trades": [], "updated": utc_now()}
    account = mt5.account_info()
    if account is None:
        return {"ok": False, "error": f"MT5 no tiene una cuenta conectada: {mt5.last_error()}", "trades": [], "updated": utc_now()}
    trades: list[dict] = []
    positions = mt5.positions_get() or ()
    for p in positions:
        tick = mt5.symbol_info_tick(p.symbol)
        if tick is None:
            continue
        symbol_info = mt5.symbol_info(p.symbol)
        side = side_name(p.type)
        market = float(tick.bid if side == "BUY" else tick.ask)
        trades.append({
            "ticket": str(p.ticket), "symbol": p.symbol, "side": side, "status": "OPEN",
            "volume": float(p.volume), "entry": float(p.price_open), "sl": float(p.sl),
            "tp": float(p.tp), "market": market, "profit": float(p.profit),
            "progress": progress_for(side, market, float(p.sl), float(p.tp)), "digits": int(symbol_info.digits if symbol_info else 2),
        })
    pending = mt5.orders_get() or ()
    for o in pending:
        tick = mt5.symbol_info_tick(o.symbol)
        if tick is None:
            continue
        symbol_info = mt5.symbol_info(o.symbol)
        side = side_name(o.type, True)
        # For a pending order, price_open is the pending entry. Bid/Ask is the close-side quote.
        market = float(tick.bid if side.startswith("BUY") else tick.ask)
        trades.append({
            "ticket": str(o.ticket), "symbol": o.symbol, "side": side, "status": "PENDING",
            "volume": float(o.volume_current), "entry": float(o.price_open), "sl": float(o.sl),
            "tp": float(o.tp), "market": market, "profit": 0.0,
            "progress": progress_for(side, market, float(o.sl), float(o.tp)), "digits": int(symbol_info.digits if symbol_info else 2),
        })
    return {
        "ok": True,
        "account": str(account.login) if account else "",
        "server": str(account.server) if account else "",
        "currency": str(account.currency) if account else "USD",
        "trades": trades,
        "updated": utc_now(),
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


TOKEN = get_token()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/api/status":
            self.send_error(404)
            return
        if not secrets.compare_digest(
            self.headers.get("Authorization", ""), f"Bearer {TOKEN}"
        ):
            self.send_error(401, "Unauthorized")
            return
        payload = snapshot()
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {fmt % args}")


if __name__ == "__main__":
    if not mt5.initialize():
        raise SystemExit(f"MT5 no está disponible: {mt5.last_error()}. Abre el terminal y conecta la cuenta.")
    account = mt5.account_info()
    print("OroTradeWidget Bridge · SOLO LECTURA")
    print(f"MT5: cuenta {account.login if account else 'desconocida'} · {account.server if account else ''}")
    print(f"Origen local: http://{HOST}:{PORT}")
    print(f"Token de acceso: {TOKEN}")
    print("La API solo escucha en este PC y exige el token. El túnel remoto debe apuntar a este origen.")
    try:
        ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\nBridge detenido.")
    finally:
        mt5.shutdown()
