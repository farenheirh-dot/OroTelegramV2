"""Persistent history of recognized signal and trade lifecycle events."""

from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import threading


APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
HISTORY_FILE = APP_DIR / "trade_history.sqlite3"
BOGOTA_TZ = timezone(timedelta(hours=-5))


def format_history_timestamp(value: str) -> str:
    try:
        timestamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return str(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")


class TradeHistory:
    EXECUTION_STATUSES = {"pending", "executed", "ignored"}
    TRADE_STATUSES = {"pending", "in_progress", "closed", "not_applicable"}
    TIMELINE_EVENT_TYPES = {
        "opened", "visionarios_opened", "visionarios_pending_filled",
        "visionarios_reentry_pending", "visionarios_reentry_opened",
        "visionarios_be", "visionarios_cruise", "visionarios_leg_closed",
        "visionarios_closed", "visionarios_expert_cancelled",
        "visionarios_reentry_cancelled", "tp_hit", "sl_hit",
        "trade_closed_unknown",
    }

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else HISTORY_FILE
        self._lock = threading.RLock()
        self._initialize()

    @staticmethod
    def trade_id(chat_id: int, message_id: int) -> str:
        return f"{int(chat_id)}:{int(message_id)}"

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS signal_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        signal_at TEXT NOT NULL,
                        group_name TEXT NOT NULL,
                        side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
                        chat_id INTEGER NOT NULL,
                        message_id INTEGER NOT NULL,
                        execution_status TEXT NOT NULL
                            CHECK (execution_status IN ('pending', 'executed', 'ignored')),
                        execution_reason TEXT,
                        trade_id TEXT,
                        trade_status TEXT NOT NULL
                            CHECK (trade_status IN ('pending', 'in_progress', 'closed', 'not_applicable')),
                        progress TEXT,
                        close_reason TEXT,
                        closed_at TEXT,
                        symbol TEXT,
                        lot_size REAL,
                        realized_profit REAL,
                        realized_pips REAL,
                        currency TEXT,
                        close_type TEXT,
                        UNIQUE (chat_id, message_id)
                    )
                    """
                )
                columns = {
                    str(row["name"])
                    for row in connection.execute("PRAGMA table_info(signal_history)")
                }
                for name, declaration in (
                    ("closed_at", "TEXT"),
                    ("symbol", "TEXT"),
                    ("lot_size", "REAL"),
                    ("realized_profit", "REAL"),
                    ("realized_pips", "REAL"),
                    ("currency", "TEXT"),
                    ("close_type", "TEXT"),
                ):
                    if name not in columns:
                        connection.execute(
                            f"ALTER TABLE signal_history ADD COLUMN {name} {declaration}"
                        )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS signal_history_order "
                    "ON signal_history(signal_at DESC, id DESC)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS signal_history_trade "
                    "ON signal_history(trade_id)"
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS balance_state (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        initial_balance REAL NOT NULL,
                        currency TEXT NOT NULL,
                        initialized_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS balance_operations (
                        trade_id TEXT PRIMARY KEY,
                        closed_at TEXT NOT NULL,
                        local_date TEXT NOT NULL,
                        outcome TEXT NOT NULL,
                        gross_profit REAL NOT NULL,
                        balance_after REAL NOT NULL,
                        currency TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS balance_operations_date "
                    "ON balance_operations(local_date, closed_at)"
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS visionarios_stage_results (
                        trade_id TEXT NOT NULL,
                        stage TEXT NOT NULL CHECK (stage IN ('initial', 'reentry')),
                        pips REAL NOT NULL,
                        gross_profit REAL NOT NULL,
                        outcome TEXT NOT NULL,
                        PRIMARY KEY (trade_id, stage)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trade_order_counts (
                        trade_id TEXT PRIMARY KEY,
                        order_count INTEGER NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trade_history_details (
                        trade_id TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trade_history_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        trade_id TEXT NOT NULL,
                        event_key TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        occurred_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        UNIQUE (trade_id, event_key)
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS trade_history_events_order "
                    "ON trade_history_events(trade_id, id)"
                )

    def record_order_count(self, trade_id: str, order_count: int) -> None:
        count = max(0, int(order_count))
        if not trade_id or count == 0:
            return
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO trade_order_counts (trade_id, order_count)
                    VALUES (?, ?)
                    ON CONFLICT(trade_id) DO UPDATE SET order_count = MAX(order_count, excluded.order_count)
                    """,
                    (str(trade_id), count),
                )

    def daily_report_data(self, report_date: str) -> dict:
        """Return a closed-sequence summary for the signal date in Bogota time."""
        target_date = date.fromisoformat(str(report_date))
        with self._lock, closing(self._connect()) as connection:
            rows = [dict(row) for row in connection.execute(
                """
                SELECT signal_at, group_name, side, chat_id, message_id,
                       execution_status, trade_id, trade_status, close_reason
                FROM signal_history
                WHERE trade_id IS NOT NULL
                ORDER BY signal_at ASC, id ASC
                """
            )]
            results = {
                str(row["trade_id"]): dict(row)
                for row in connection.execute(
                    "SELECT trade_id, gross_profit, currency FROM balance_operations"
                )
            }
            order_counts = {
                str(row["trade_id"]): int(row["order_count"])
                for row in connection.execute(
                    "SELECT trade_id, order_count FROM trade_order_counts"
                )
            }
            stage_rows = [dict(row) for row in connection.execute(
                "SELECT trade_id, stage, pips, gross_profit, outcome "
                "FROM visionarios_stage_results"
            )]

        roots: dict[str, dict] = {}
        for row in rows:
            trade_id = str(row["trade_id"])
            if trade_id not in roots:
                roots[trade_id] = row
            try:
                chat_part, message_part = trade_id.rsplit(":", 1)
                is_root = (
                    int(row["chat_id"]) == int(chat_part)
                    and int(row["message_id"]) == int(message_part)
                )
            except (TypeError, ValueError):
                is_root = False
            if is_root:
                roots[trade_id] = row

        stage_results: dict[str, list[dict]] = {}
        for stage_row in stage_rows:
            stage_results.setdefault(str(stage_row["trade_id"]), []).append(stage_row)

        operations = []
        stage_operations = []
        waiting = 0
        for trade_id, row in roots.items():
            timestamp = datetime.fromisoformat(str(row["signal_at"]))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            signal_date = timestamp.astimezone(BOGOTA_TZ).date()
            if signal_date != target_date:
                continue
            for stage_row in stage_results.get(trade_id, []):
                stage_operations.append({
                    **stage_row,
                    "signal_at": str(row["signal_at"]),
                    "signal_date": signal_date.isoformat(),
                    "group_name": str(row["group_name"]),
                    "side": str(row["side"]).upper(),
                })
            execution_status = str(row["execution_status"])
            trade_status = str(row["trade_status"])
            if execution_status not in {"executed", "pending"}:
                continue
            if trade_status in {"pending", "in_progress"}:
                waiting += 1
                continue
            if trade_status != "closed":
                continue
            result = results.get(trade_id)
            operations.append({
                "trade_id": trade_id,
                "group_name": str(row["group_name"]),
                "side": str(row["side"]).upper(),
                "close_reason": str(row.get("close_reason") or ""),
                "result": float(result["gross_profit"]) if result is not None else None,
                "currency": str(result["currency"]) if result is not None else "USD",
                # OroTelegram normally opens three separate tickets per signal.
                "order_count": order_counts.get(trade_id, 3),
            })

        known = [item for item in operations if item["result"] is not None]
        stage_operations.sort(key=lambda item: (
            item["signal_at"], 0 if item["stage"] == "initial" else 1,
        ))
        stage_pips_total = round(sum(float(item["pips"]) for item in stage_operations), 2)
        week_start = target_date - timedelta(days=target_date.weekday())
        weekly_pips = 0.0
        for trade_id, row in roots.items():
            timestamp = datetime.fromisoformat(str(row["signal_at"]))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            signal_date = timestamp.astimezone(BOGOTA_TZ).date()
            if week_start <= signal_date <= target_date:
                weekly_pips += sum(float(item["pips"]) for item in stage_results.get(trade_id, []))
        outcomes = [str(item["close_reason"]).casefold() for item in operations]
        counts = {
            "buys": sum(1 for item in operations if item["side"] == "BUY"),
            "sells": sum(1 for item in operations if item["side"] == "SELL"),
            "tp1": sum(1 for value in outcomes if "tp1 alcanzado" in value or value.strip() == "tp1"),
            "tp2": sum(1 for value in outcomes if "tp2 alcanzado" in value or value.strip() == "tp2"),
            "tp3": sum(1 for value in outcomes if "tp3 alcanzado" in value or value.strip() == "tp3"),
            "breakeven": sum(1 for value in outcomes if "breakeven" in value or value == "be"),
            "sl": sum(1 for value in outcomes if value == "sl" or "stop loss" in value or "por sl inicial" in value),
        }
        return {
            "date": target_date.isoformat(),
            "ready": waiting == 0,
            "waiting": waiting,
            "operations": operations,
            "stage_operations": stage_operations,
            "pips_total": stage_pips_total,
            "weekly_pips": round(weekly_pips, 2),
            "stage_reporting": True,
            "signals": len(operations),
            "orders": sum(item["order_count"] for item in operations),
            "wins": sum(1 for item in known if item["result"] > 0),
            "losses": sum(1 for item in known if item["result"] < 0),
            "breakeven": sum(1 for item in known if item["result"] == 0),
            **counts,
            "gains": round(sum(item["result"] for item in known if item["result"] > 0), 2),
            "losses_amount": round(sum(item["result"] for item in known if item["result"] < 0), 2),
            "total": round(sum(item["result"] for item in known), 2),
            "missing_results": len(operations) - len(known),
            "currency": next((item["currency"] for item in known), "USD"),
        }

    def initialize_balance(self, initial_balance: float, currency: str) -> dict:
        initial_balance = float(initial_balance)
        currency = str(currency).strip().upper()
        if not math.isfinite(initial_balance) or initial_balance < 0 or not currency:
            raise ValueError("saldo inicial y moneda deben ser válidos")
        initialized_at = datetime.now(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO balance_state
                    (id, initial_balance, currency, initialized_at)
                    VALUES (1, ?, ?, ?)
                    """,
                    (initial_balance, currency, initialized_at),
                )
                row = connection.execute(
                    "SELECT initial_balance, currency, initialized_at "
                    "FROM balance_state WHERE id = 1"
                ).fetchone()
                if str(row["currency"]) != currency:
                    raise RuntimeError(
                        f"El historial de saldo usa {row['currency']}; no se puede mezclar con {currency}."
                    )
        return dict(row)

    def get_balance_summary(self) -> dict | None:
        with self._lock, closing(self._connect()) as connection:
            state = connection.execute(
                "SELECT initial_balance, currency, initialized_at "
                "FROM balance_state WHERE id = 1"
            ).fetchone()
            if state is None:
                return None
            profit = float(connection.execute(
                "SELECT COALESCE(SUM(gross_profit), 0) FROM balance_operations"
            ).fetchone()[0])
        initial = float(state["initial_balance"])
        return {
            "initial_balance": initial,
            "currency": str(state["currency"]),
            "initialized_at": str(state["initialized_at"]),
            "cumulative_profit": round(profit, 2),
            "balance": round(initial + profit, 2),
        }

    def record_balance_result(
        self, trade_id: str, outcome: str, gross_profit: float,
        closed_at: str | None = None,
    ) -> dict | None:
        gross_profit = round(float(gross_profit), 2)
        if not math.isfinite(gross_profit):
            raise ValueError("el resultado bruto debe ser finito")
        if closed_at is None:
            closed_timestamp = datetime.now(timezone.utc)
        else:
            try:
                closed_timestamp = datetime.fromisoformat(str(closed_at))
            except ValueError as exc:
                raise ValueError("fecha de cierre inválida") from exc
            if closed_timestamp.tzinfo is None:
                closed_timestamp = closed_timestamp.replace(tzinfo=timezone.utc)
            closed_timestamp = closed_timestamp.astimezone(timezone.utc)
        local_date = closed_timestamp.astimezone().date().isoformat()
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                state = connection.execute(
                    "SELECT initial_balance, currency FROM balance_state WHERE id = 1"
                ).fetchone()
                if state is None:
                    return None
                existing = connection.execute(
                    "SELECT trade_id, closed_at, local_date, outcome, gross_profit, "
                    "balance_after, currency FROM balance_operations WHERE trade_id = ?",
                    (str(trade_id),),
                ).fetchone()
                if existing is not None:
                    return dict(existing)
                previous_profit = float(connection.execute(
                    "SELECT COALESCE(SUM(gross_profit), 0) FROM balance_operations"
                ).fetchone()[0])
                balance_after = round(
                    float(state["initial_balance"]) + previous_profit + gross_profit, 2,
                )
                result = {
                    "trade_id": str(trade_id),
                    "closed_at": closed_timestamp.isoformat(),
                    "local_date": local_date,
                    "outcome": str(outcome),
                    "gross_profit": gross_profit,
                    "balance_after": balance_after,
                    "currency": str(state["currency"]),
                }
                connection.execute(
                    """
                    INSERT INTO balance_operations
                    (trade_id, closed_at, local_date, outcome, gross_profit,
                     balance_after, currency)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result["trade_id"], result["closed_at"], result["local_date"],
                        result["outcome"], result["gross_profit"],
                        result["balance_after"], result["currency"],
                    ),
                )
        return result

    def list_balance_history(
        self, limit: int = 7, offset: int = 0,
    ) -> tuple[list[dict], int]:
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        with self._lock, closing(self._connect()) as connection:
            state = connection.execute(
                "SELECT initial_balance, currency, initialized_at "
                "FROM balance_state WHERE id = 1"
            ).fetchone()
            if state is None:
                return [], 0
            daily = {
                str(row["local_date"]): round(float(row["profit"]), 2)
                for row in connection.execute(
                    """
                    SELECT local_date, SUM(gross_profit) AS profit
                    FROM balance_operations
                    GROUP BY local_date
                    """
                )
            }

        start = datetime.fromisoformat(str(state["initialized_at"])).astimezone().date()
        today = datetime.now().astimezone().date()
        days = max(1, (today - start).days + 1)
        balance = float(state["initial_balance"])
        rows = []
        current = start
        while current <= today:
            daily_profit = daily.get(current.isoformat(), 0.0)
            balance = round(balance + daily_profit, 2)
            rows.append({
                "date": current.isoformat(),
                "daily_profit": daily_profit,
                "closing_balance": balance,
                "currency": str(state["currency"]),
            })
            current += timedelta(days=1)
        rows.reverse()
        return rows[offset:offset + limit], days

    def record_signal(
        self,
        signal_at: str,
        group_name: str,
        side: str,
        chat_id: int,
        message_id: int,
    ) -> int:
        side = str(side).upper()
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO signal_history
                    (signal_at, group_name, side, chat_id, message_id,
                     execution_status, trade_status)
                    VALUES (?, ?, ?, ?, ?, 'pending', 'pending')
                    """,
                    (signal_at, str(group_name), side, int(chat_id), int(message_id)),
                )
                row = connection.execute(
                    "SELECT id FROM signal_history WHERE chat_id = ? AND message_id = ?",
                    (int(chat_id), int(message_id)),
                ).fetchone()
                return int(row["id"])

    def update_signal(
        self,
        signal_id: int,
        *,
        execution_status: str,
        execution_reason: str | None,
        trade_id: str | None = None,
        trade_status: str = "not_applicable",
    ) -> None:
        if execution_status not in self.EXECUTION_STATUSES:
            raise ValueError("invalid execution status")
        if trade_status not in self.TRADE_STATUSES:
            raise ValueError("invalid trade status")
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE signal_history
                    SET execution_status = ?, execution_reason = ?,
                        trade_id = COALESCE(?, trade_id),
                        trade_status = CASE
                            WHEN trade_status = 'closed' AND ? != 'closed' THEN 'closed'
                            ELSE ?
                        END,
                        progress = CASE
                            WHEN trade_status = 'closed' AND ? != 'closed' THEN progress
                            ELSE NULL
                        END,
                        close_reason = CASE
                            WHEN trade_status = 'closed' AND ? != 'closed' THEN close_reason
                            ELSE NULL
                        END
                    WHERE id = ?
                    """,
                    (
                        execution_status,
                        execution_reason,
                        trade_id,
                        trade_status,
                        trade_status,
                        trade_status,
                        trade_status,
                        int(signal_id),
                    ),
                )

    def _update_trade(
        self,
        trade_id: str | None,
        *,
        execution_status: str | None = None,
        execution_reason: str | None = None,
        trade_status: str,
        progress: str | None = None,
        close_reason: str | None = None,
    ) -> None:
        if not trade_id or trade_status not in self.TRADE_STATUSES:
            return
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE signal_history
                    SET execution_status = COALESCE(?, execution_status),
                        execution_reason = COALESCE(?, execution_reason),
                        trade_status = ?, progress = ?, close_reason = ?
                    WHERE trade_id = ?
                    """,
                    (
                        execution_status,
                        execution_reason,
                        trade_status,
                        progress,
                        close_reason,
                        trade_id,
                    ),
                )

    def _record_closed_balance(
        self, event: dict, trade_id: str | None, outcome: str,
    ) -> None:
        event["sequence_closed"] = True
        if event.get("gross_profit") is None:
            event["balance_error"] = event.get("pnl_error") or (
                "MT5 no proporcionó el resultado bruto de la secuencia."
            )
            return
        if not trade_id:
            event["balance_error"] = "La señal no tiene un identificador de operación."
            return
        balance_update = self.record_balance_result(
            trade_id, outcome, float(event["gross_profit"]),
            closed_at=event.get("closed_at"),
        )
        if balance_update is None:
            event["balance_error"] = "El saldo inicial todavía no está configurado."
        else:
            event["balance_update"] = balance_update

    @staticmethod
    def _finite_number(value) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _close_type(event_type: str, event: dict, outcome: str) -> str:
        if event_type == "tp_hit":
            return "TP"
        if event_type == "sl_hit":
            stop_kinds = [str(kind).upper() for kind in event.get("stop_kinds", [])]
            return "BE" if stop_kinds and all(kind == "BE" for kind in stop_kinds) else "SL"
        if event_type == "trade_closed_unknown" and event.get("breakeven_final"):
            return "BE"

        reason = str(outcome or "").strip().casefold()
        if "breakeven" in reason or "break even" in reason or reason == "be":
            return "BE"
        if reason.startswith("sl") or "stop loss" in reason or "por sl" in reason:
            return "SL"
        if reason.startswith("tp") or "take profit" in reason:
            return "TP"
        return "Cierre"

    def _record_open_trade_details(self, event: dict, trade_id: str) -> None:
        legs = event.get("legs") or []
        volume = None
        if legs:
            executed_legs = [leg for leg in legs if not leg.get("pending")]
            volumes = [
                self._finite_number(leg.get("volume"))
                for leg in executed_legs
            ]
            valid_volumes = [value for value in volumes if value is not None and value > 0]
            if valid_volumes and len(valid_volumes) == len(executed_legs):
                volume = math.fsum(valid_volumes)
            elif executed_legs:
                per_order = self._finite_number(event.get("volume"))
                if per_order is not None and per_order > 0:
                    volume = per_order * len(executed_legs)
                elif valid_volumes:
                    volume = math.fsum(valid_volumes)
        else:
            per_order = self._finite_number(event.get("volume"))
            tickets = event.get("tickets") or []
            order_count = len(tickets) or int(event.get("total_orders") or 0)
            if per_order is not None and per_order > 0 and order_count > 0:
                volume = per_order * order_count
        currency = str(event.get("currency") or "").strip().upper() or None
        symbol = str(event.get("symbol") or "").strip() or None
        if volume is None and currency is None and symbol is None:
            return
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE signal_history
                    SET symbol = COALESCE(?, symbol),
                        lot_size = COALESCE(?, lot_size),
                        currency = COALESCE(?, currency)
                    WHERE trade_id = ?
                    """,
                    (symbol, volume, currency, trade_id),
                )

    def _record_closed_trade_details(
        self, event: dict, trade_id: str, event_type: str, outcome: str,
    ) -> None:
        legs = event.get("legs") or []
        result_legs = [
            leg for leg in legs
            if leg.get("realized_profit") is not None
            or leg.get("realized_pips") is not None
        ]
        profit = self._finite_number(event.get("gross_profit"))
        if profit is None:
            profit = self._finite_number(event.get("profit"))
        if profit is None and result_legs and all(
            leg.get("realized_profit") is not None for leg in result_legs
        ):
            profit = math.fsum(
                float(leg["realized_profit"]) for leg in result_legs
            )

        pips = self._finite_number(event.get("realized_pips"))
        if pips is None:
            pips = self._finite_number(event.get("total_pips"))
        if pips is None and result_legs and all(
            leg.get("realized_pips") is not None for leg in result_legs
        ):
            pips = math.fsum(float(leg["realized_pips"]) for leg in result_legs)

        executed_legs = [
            leg for leg in legs
            if any(
                leg.get(key) is not None
                for key in (
                    "position_id", "entry_price", "realized_profit", "realized_pips",
                )
            )
        ]
        volumes = [self._finite_number(leg.get("volume")) for leg in executed_legs]
        valid_volumes = [value for value in volumes if value is not None and value > 0]
        lot_size = None
        if valid_volumes and len(valid_volumes) == len(executed_legs):
            lot_size = math.fsum(valid_volumes)
        else:
            per_order = self._finite_number(event.get("volume"))
            tickets = event.get("tickets") or []
            order_count = (
                len(executed_legs)
                or len(tickets)
                or int(event.get("total_orders") or 0)
            )
            if per_order is not None and per_order > 0 and order_count > 0:
                lot_size = per_order * order_count
            elif valid_volumes:
                lot_size = math.fsum(valid_volumes)

        try:
            closed_timestamp = datetime.fromisoformat(str(event.get("closed_at") or ""))
            if closed_timestamp.tzinfo is None:
                closed_timestamp = closed_timestamp.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            closed_timestamp = datetime.now().astimezone()
        currency = str(event.get("currency") or "").strip().upper() or None
        symbol = str(event.get("symbol") or "").strip() or None
        close_type = self._close_type(event.get("type", event_type), event, outcome)
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE signal_history
                    SET closed_at = ?,
                        symbol = COALESCE(?, symbol),
                        lot_size = COALESCE(?, lot_size),
                        realized_profit = COALESCE(?, realized_profit),
                        realized_pips = COALESCE(?, realized_pips),
                        currency = COALESCE(?, currency),
                        close_type = ?
                    WHERE trade_id = ?
                    """,
                    (
                        closed_timestamp.isoformat(),
                        symbol,
                        lot_size,
                        profit,
                        pips,
                        currency,
                        close_type,
                        trade_id,
                    ),
                )

    @staticmethod
    def _detail_leg_key(leg: dict, index: int) -> str:
        stage = str(leg.get("stage") or "initial").casefold()
        tp_index = leg.get("tp_index")
        if tp_index is not None:
            return f"{stage}:{tp_index}"
        identity = leg.get("position_id") or leg.get("ticket") or index
        return f"{stage}:{identity}"

    def _clean_detail_leg(self, leg: dict) -> dict:
        result = {}
        for key in (
            "stage", "exit_reason", "pending", "be_done", "cruise",
        ):
            if leg.get(key) is not None:
                result[key] = leg[key]
        for key in (
            "tp_index", "volume", "entry_price", "exit_price", "pending_price",
            "sl", "tp", "signal_tp", "reentry_tp", "realized_profit",
            "realized_pips",
        ):
            value = self._finite_number(leg.get(key))
            if value is not None:
                result[key] = value
        closed_at = leg.get("closed_at")
        if isinstance(closed_at, (int, float)) and math.isfinite(float(closed_at)):
            result["closed_at"] = datetime.fromtimestamp(
                float(closed_at),
            ).astimezone().isoformat()
        elif isinstance(closed_at, str) and closed_at:
            result["closed_at"] = closed_at
        return result

    def _record_trade_detail_snapshot(self, event: dict, trade_id: str) -> None:
        payload = {}
        for key in ("symbol", "side", "currency"):
            value = str(event.get(key) or "").strip()
            if value:
                payload[key] = value
        for key, sources in (
            ("entry", ("entry", "signal_entry")),
            ("entry_sl", ("entry_sl", "stop")),
            ("reentry", ("reentry",)),
            ("reentry_sl", ("reentry_sl",)),
            ("volume_per_order", ("volume",)),
        ):
            value = next(
                (self._finite_number(event.get(source)) for source in sources
                 if self._finite_number(event.get(source)) is not None),
                None,
            )
            if value is not None:
                payload[key] = value
        for key in ("targets", "reentry_targets"):
            raw_values = event.get(key)
            if isinstance(raw_values, (list, tuple)):
                values = [
                    self._finite_number(value) for value in raw_values
                ]
                payload[key] = [value for value in values if value is not None]
            elif (value := self._finite_number(raw_values)) is not None:
                payload[key] = [value]

        incoming_legs = []
        for leg in event.get("legs") or []:
            if isinstance(leg, dict):
                incoming_legs.append(self._clean_detail_leg(leg))
        event_leg = event.get("leg")
        if isinstance(event_leg, dict) and event_leg:
            specific_leg = self._clean_detail_leg(event_leg)
            for key, event_key in (
                ("entry_price", "entry_price"),
                ("exit_price", "exit_price"),
                ("realized_profit", "profit"),
                ("realized_pips", "pips"),
            ):
                value = self._finite_number(event.get(event_key))
                if value is not None:
                    specific_leg[key] = value
            incoming_legs.append(specific_leg)
        if not payload and not incoming_legs:
            return

        with self._lock, closing(self._connect()) as connection:
            with connection:
                existing_row = connection.execute(
                    "SELECT payload_json FROM trade_history_details WHERE trade_id = ?",
                    (trade_id,),
                ).fetchone()
                details = json.loads(existing_row["payload_json"]) if existing_row else {}
                details.update(payload)
                existing_legs = details.get("legs") or []
                merged_legs = {
                    self._detail_leg_key(leg, index): dict(leg)
                    for index, leg in enumerate(existing_legs)
                }
                for index, leg in enumerate(incoming_legs):
                    key = self._detail_leg_key(leg, index)
                    merged_legs[key] = {**merged_legs.get(key, {}), **leg}
                if merged_legs:
                    details["legs"] = list(merged_legs.values())
                    if "reentry_targets" not in payload:
                        reentry_targets = []
                        for leg in details["legs"]:
                            if str(leg.get("stage") or "").casefold() != "reentry":
                                continue
                            target = next(
                                (self._finite_number(leg.get(key)) for key in (
                                    "reentry_tp", "signal_tp", "tp",
                                ) if self._finite_number(leg.get(key)) is not None),
                                None,
                            )
                            if target is not None and target not in reentry_targets:
                                reentry_targets.append(target)
                        if reentry_targets:
                            details["reentry_targets"] = reentry_targets
                connection.execute(
                    """
                    INSERT INTO trade_history_details (trade_id, payload_json)
                    VALUES (?, ?)
                    ON CONFLICT(trade_id) DO UPDATE SET
                        payload_json = excluded.payload_json
                    """,
                    (
                        trade_id,
                        json.dumps(details, ensure_ascii=False, separators=(",", ":")),
                    ),
                )

    def _timeline_event_key(self, event: dict, event_type: str) -> str:
        leg = event.get("leg") if isinstance(event.get("leg"), dict) else {}
        if event_type in {
            "visionarios_pending_filled", "visionarios_be", "visionarios_cruise",
            "visionarios_leg_closed",
        }:
            identity = (
                leg.get("position_id") or leg.get("ticket")
                or f"{leg.get('stage', '')}:{leg.get('tp_index', '')}"
            )
            return f"{event_type}:{identity}"
        if event_type == "tp_hit":
            return f"{event_type}:{event.get('level', '')}"
        if event_type == "sl_hit":
            tickets = sorted(str(ticket) for ticket in (event.get("tickets") or []))
            return f"{event_type}:{event.get('stage', '')}:{','.join(tickets)}"
        return event_type

    def _record_trade_timeline_event(
        self, event: dict, trade_id: str, close_outcome: str | None,
    ) -> None:
        event_type = str(event.get("type") or "")
        if event_type not in self.TIMELINE_EVENT_TYPES:
            return
        leg = event.get("leg") if isinstance(event.get("leg"), dict) else {}
        timestamp = event.get("occurred_at") or event.get("closed_at") or leg.get("closed_at")
        if isinstance(timestamp, (int, float)):
            occurred_at = datetime.fromtimestamp(float(timestamp)).astimezone().isoformat()
        else:
            try:
                parsed = datetime.fromisoformat(str(timestamp or ""))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                occurred_at = parsed.astimezone().isoformat()
            except (TypeError, ValueError):
                occurred_at = datetime.now().astimezone().isoformat()

        payload = {}
        for key in ("side", "symbol"):
            value = str(event.get(key) or "").strip()
            if value:
                payload[key] = value
        payload["type"] = event_type
        for key, sources in (
            ("stage", ("stage",)),
            ("tp_index", ("tp_index",)),
            ("level", ("level",)),
        ):
            value = next(
                (event.get(source) if event.get(source) is not None
                 else leg.get(source) for source in sources
                 if event.get(source) is not None or leg.get(source) is not None),
                None,
            )
            if value is not None:
                payload[key] = value
        event_legs = [
            item for item in event.get("legs") or [] if isinstance(item, dict)
        ]
        if event_type == "visionarios_reentry_opened":
            event_legs = [
                item for item in event_legs
                if str(item.get("stage") or "").casefold() == "reentry"
            ]
        if event_type in {"opened", "visionarios_opened"} and event_legs:
            executed_legs = [item for item in event_legs if not item.get("pending")]
            volume_legs = executed_legs or []
            if event_type == "visionarios_opened" and not executed_legs:
                payload["pending"] = bool(event_legs)
                payload.pop("volume", None)
        elif event_legs:
            volume_legs = [item for item in event_legs if not item.get("pending")]
        elif leg:
            volume_legs = [leg]
        else:
            volume_legs = []
        volumes = [self._finite_number(item.get("volume")) for item in volume_legs]
        if volumes and all(value is not None and value > 0 for value in volumes):
            payload["volume"] = math.fsum(volumes)
        elif event_type == "opened":
            per_order = self._finite_number(event.get("volume"))
            order_count = len(event.get("tickets") or [])
            if per_order is not None and per_order > 0 and order_count > 0:
                payload["volume"] = per_order * order_count
        for key, sources in (
            ("volume", ("volume",)),
            ("entry_price", ("entry_price",)),
            ("exit_price", ("exit_price",)),
            ("profit", ("profit", "gross_profit", "realized_profit")),
            ("pips", ("pips", "total_pips", "realized_pips")),
        ):
            value = next(
                (self._finite_number(event.get(source)) for source in sources
                 if self._finite_number(event.get(source)) is not None),
                None,
            )
            if value is None:
                value = next(
                    (self._finite_number(leg.get(source)) for source in sources
                     if self._finite_number(leg.get(source)) is not None),
                    None,
                )
            if value is not None:
                payload[key] = value
        outcome = (
            event.get("outcome") or event.get("close_summary")
            or event.get("exit_reason") or leg.get("exit_reason")
            or close_outcome
        )
        if outcome:
            payload["outcome"] = str(outcome)
        if leg.get("pending") is not None:
            payload["pending"] = bool(leg["pending"])
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO trade_history_events
                        (trade_id, event_key, event_type, occurred_at, payload_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        trade_id,
                        self._timeline_event_key(event, event_type),
                        event_type,
                        occurred_at,
                        payload_json,
                    ),
                )

    def apply_trade_event(self, event: dict) -> None:
        event_type = event.get("type")
        close_outcome = None
        trade_id = self.trade_id(event["chat_id"], event["message_id"]) \
            if event.get("chat_id") is not None and event.get("message_id") is not None else None
        if event_type == "opened" and trade_id:
            self.record_order_count(trade_id, len(event.get("tickets") or []))
        elif event_type == "visionarios_opened" and trade_id:
            self.record_order_count(trade_id, len(event.get("legs") or []))
        if event_type in {"visionarios_closed", "visionarios_expert_cancelled"} and trade_id:
            self._record_visionarios_stage_results(trade_id, event)
        if trade_id:
            with self._lock, closing(self._connect()) as connection:
                with connection:
                    connection.execute(
                        """
                        UPDATE signal_history SET trade_id = ?
                        WHERE chat_id = ? AND message_id = ? AND trade_id IS NULL
                        """,
                        (trade_id, int(event["chat_id"]), int(event["message_id"])),
                    )

        if trade_id and event_type in {
            "opened", "visionarios_opened", "visionarios_pending_filled",
            "visionarios_reentry_opened",
        }:
            self._record_open_trade_details(event, trade_id)

        if event_type == "opened":
            reason = "Apertura parcial; revisar MT5." if event.get("partial") else "Operación abierta."
            self._update_trade(
                trade_id,
                execution_status="executed",
                execution_reason=reason,
                trade_status="in_progress",
                progress=None,
                close_reason=None,
            )
        elif event_type == "visionarios_opened":
            pending = any(leg.get("pending") for leg in event.get("legs") or [])
            self._update_trade(
                trade_id,
                execution_status="pending" if pending else "executed",
                execution_reason="Operación Visionarios V2 abierta.",
                trade_status="pending" if pending else "in_progress",
                progress=None,
                close_reason=None,
            )
        elif event_type == "visionarios_pending_filled":
            self._update_trade(
                trade_id,
                execution_status="executed",
                execution_reason="Entrada pendiente activada en MT5.",
                trade_status="in_progress",
                progress=None,
                close_reason=None,
            )
        elif event_type == "visionarios_closed":
            outcome = str(event.get("outcome") or "Cierre")
            self._update_trade(
                trade_id,
                execution_status="executed",
                trade_status="closed",
                progress=None,
                close_reason=outcome,
            )
            event["gross_profit"] = float(event.get("profit") or 0)
            close_outcome = outcome
        elif event_type == "visionarios_expert_cancelled":
            executed_legs = [
                leg for leg in event.get("legs") or []
                if (leg.get("position_id") or leg.get("entry_price")
                    or leg.get("realized_profit") is not None)
            ]
            outcome = "Cancelación del experto"
            self._update_trade(
                trade_id,
                execution_status="executed" if executed_legs else "ignored",
                execution_reason=(
                    "Posición cerrada por cancelación del experto."
                    if executed_legs
                    else "La entrada pendiente se canceló antes de activarse."
                ),
                trade_status="closed" if executed_legs else "not_applicable",
                progress=None,
                close_reason=outcome if executed_legs else None,
            )
            profits = [leg.get("realized_profit") for leg in executed_legs]
            if executed_legs and all(value is not None for value in profits):
                event["gross_profit"] = sum(float(value) for value in profits)
                close_outcome = outcome
        elif event_type == "visionarios_cancelled":
            self._update_trade(
                trade_id,
                execution_status="ignored",
                execution_reason="La entrada pendiente se canceló antes de activarse.",
                trade_status="not_applicable",
            )
        elif event_type == "tp_hit":
            level = int(event.get("level", 0))
            if level not in (1, 2, 3):
                return
            is_final = level == 3
            self._update_trade(
                trade_id,
                execution_status="executed",
                trade_status="closed" if is_final else "in_progress",
                progress=None if is_final else f"TP{level}",
                close_reason=f"TP{level}" if is_final else None,
            )
            if is_final:
                close_outcome = f"TP{level}"
        elif event_type == "sl_hit":
            is_final = not event.get("remaining")
            stage = int(event.get("stage", 0))
            stop_kinds = [str(kind).upper() for kind in event.get("stop_kinds", [])]
            closed_at_breakeven = (
                is_final and stage > 0 and stop_kinds
                and all(kind == "BE" for kind in stop_kinds)
            )
            self._update_trade(
                trade_id,
                execution_status="executed",
                trade_status="closed" if is_final else "in_progress",
                progress=None if is_final else "SL parcial",
                close_reason=(
                    str(event.get("close_summary"))
                    if is_final and event.get("close_summary")
                    else f"TP{stage}" if closed_at_breakeven
                    else "SL" if is_final else None
                ),
            )
            if is_final:
                close_outcome = (
                    str(event.get("close_summary")) if event.get("close_summary")
                    else f"TP{stage}" if closed_at_breakeven else "SL"
                )
        elif event_type == "entry_cancelled":
            self._update_trade(
                trade_id,
                execution_status="ignored",
                execution_reason=str(event.get("reason") or "Entrada pendiente cancelada."),
                trade_status="not_applicable",
            )
        elif event_type == "signal_deleted":
            self._update_trade(
                trade_id,
                execution_status="ignored",
                execution_reason="Señal Eliminada",
                trade_status="not_applicable",
            )
        elif event_type == "trade_closed_unknown":
            stage = int(event.get("stage", 0))
            if event.get("reason"):
                reason = str(event["reason"])
            elif event.get("close_summary"):
                reason = str(event["close_summary"])
            elif event.get("breakeven_final") and stage in (1, 2):
                reason = f"TP{stage}"
            elif event.get("after_sl"):
                reason = "Cerrada tras SL parcial; causa final no confirmada"
            elif stage in (1, 2):
                reason = f"Cierre no confirmado; último TP alcanzado: TP{stage}"
            else:
                reason = "Cierre sin causa TP/SL confirmada"
            self._update_trade(
                trade_id,
                execution_status="executed",
                trade_status="closed",
                progress=None,
                close_reason=reason,
            )
            close_outcome = reason
        if trade_id:
            self._record_trade_detail_snapshot(event, trade_id)
            self._record_trade_timeline_event(event, trade_id, close_outcome)
        if close_outcome is not None:
            if trade_id:
                self._record_closed_trade_details(
                    event, trade_id, str(event_type or ""), close_outcome,
                )
            self._record_closed_balance(event, trade_id, close_outcome)


    def _record_visionarios_stage_results(self, trade_id: str, event: dict) -> None:
        """Persist one aggregate result for the initial and reentry stages."""
        grouped: dict[str, list[dict]] = {"initial": [], "reentry": []}
        for leg in event.get("legs") or []:
            stage = str(leg.get("stage") or "").casefold()
            if stage not in grouped or leg.get("realized_pips") is None:
                continue
            grouped[stage].append(leg)
        rows = []
        for stage, legs in grouped.items():
            if not legs:
                continue
            pips = sum(float(leg.get("realized_pips") or 0) for leg in legs)
            profit = sum(float(leg.get("realized_profit") or 0) for leg in legs)
            exits = [(str(leg.get("exit_reason") or "").casefold(),
                      float(leg.get("realized_pips") or 0)) for leg in legs]
            stop_results = [result for reason, result in exits if reason == "sl"]
            if stop_results and all(result >= 0 for result in stop_results):
                outcome = "breakeven"
            elif stop_results:
                outcome = "sl"
            elif exits and all(reason == "tp" for reason, _ in exits):
                outcome = "tp"
            else:
                outcome = str(event.get("outcome") or "closed").casefold()
            rows.append((str(trade_id), stage, round(pips, 4), round(profit, 2), outcome))
        if not rows:
            return
        with self._lock, closing(self._connect()) as connection:
            with connection:
                connection.executemany(
                    """
                    INSERT INTO visionarios_stage_results
                    (trade_id, stage, pips, gross_profit, outcome)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(trade_id, stage) DO UPDATE SET
                        pips = excluded.pips,
                        gross_profit = excluded.gross_profit,
                        outcome = excluded.outcome
                    """,
                    rows,
                )

    def list_recent(
        self, limit: int = 100, offset: int = 0, *, closed_only: bool = False,
    ) -> tuple[list[dict], int]:
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        count_filter = (
            "WHERE execution_status = 'executed' AND trade_status = 'closed'"
            if closed_only else ""
        )
        row_filter = (
            "WHERE history.execution_status = 'executed' "
            "AND history.trade_status = 'closed'"
            if closed_only else ""
        )
        with self._lock, closing(self._connect()) as connection:
            total = int(connection.execute(
                f"SELECT COUNT(*) FROM signal_history {count_filter}"
            ).fetchone()[0])
            rows = connection.execute(
                f"""
                SELECT history.id, history.signal_at, history.group_name, history.side,
                       history.symbol,
                       history.chat_id, history.message_id, history.execution_status,
                       history.execution_reason, history.trade_id, history.trade_status,
                       history.progress, history.close_reason, history.closed_at,
                       history.lot_size,
                       COALESCE(history.realized_profit, balance.gross_profit,
                                stages.gross_profit) AS realized_profit,
                       COALESCE(history.realized_pips, stages.pips) AS realized_pips,
                       COALESCE(history.currency, balance.currency, '') AS currency,
                       history.close_type
                FROM signal_history AS history
                LEFT JOIN balance_operations AS balance
                    ON balance.trade_id = history.trade_id
                LEFT JOIN (
                    SELECT trade_id, SUM(pips) AS pips, SUM(gross_profit) AS gross_profit
                    FROM visionarios_stage_results
                    GROUP BY trade_id
                ) AS stages ON stages.trade_id = history.trade_id
                {row_filter}
                ORDER BY history.signal_at DESC, history.id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
            entries = [dict(row) for row in rows]
            trade_ids = sorted({
                str(entry["trade_id"])
                for entry in entries if entry.get("trade_id")
            })
            detail_map = {}
            event_map = {}
            if trade_ids:
                placeholders = ",".join("?" for _ in trade_ids)
                detail_rows = connection.execute(
                    "SELECT trade_id, payload_json FROM trade_history_details "
                    f"WHERE trade_id IN ({placeholders})",
                    trade_ids,
                ).fetchall()
                detail_map = {
                    str(row["trade_id"]): json.loads(row["payload_json"])
                    for row in detail_rows
                }
                event_rows = connection.execute(
                    "SELECT trade_id, event_type, occurred_at, payload_json "
                    "FROM trade_history_events "
                    f"WHERE trade_id IN ({placeholders}) ORDER BY id",
                    trade_ids,
                ).fetchall()
                for row in event_rows:
                    payload = json.loads(row["payload_json"])
                    payload["type"] = str(row["event_type"])
                    payload["occurred_at"] = str(row["occurred_at"])
                    event_map.setdefault(str(row["trade_id"]), []).append(payload)
        for entry in entries:
            trade_id = str(entry.get("trade_id") or "")
            entry["details"] = detail_map.get(trade_id)
            entry["events"] = event_map.get(trade_id, [])
        return entries, total

    def mobile_history_summary(self, now: datetime | None = None) -> dict:
        current = now or datetime.now().astimezone()
        if current.tzinfo is None:
            current = current.astimezone()
        today = current.date()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        totals = {
            "day": {
                "profit": 0.0, "pips": 0.0, "currency": "", "records": 0,
                "missing": 0, "record_ids": [],
            },
            "week": {
                "profit": 0.0, "pips": 0.0, "currency": "", "records": 0,
                "missing": 0, "record_ids": [],
            },
            "month": {
                "profit": 0.0, "pips": 0.0, "currency": "", "records": 0,
                "missing": 0, "record_ids": [],
            },
        }
        with self._lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT history.id,
                       COALESCE(history.closed_at, balance.closed_at) AS closed_at,
                       COALESCE(history.realized_profit, balance.gross_profit,
                                stages.gross_profit) AS realized_profit,
                       COALESCE(history.realized_pips, stages.pips) AS realized_pips,
                       COALESCE(history.currency, balance.currency, '') AS currency
                FROM signal_history AS history
                LEFT JOIN balance_operations AS balance
                    ON balance.trade_id = history.trade_id
                LEFT JOIN (
                    SELECT trade_id, SUM(pips) AS pips, SUM(gross_profit) AS gross_profit
                    FROM visionarios_stage_results
                    GROUP BY trade_id
                ) AS stages ON stages.trade_id = history.trade_id
                WHERE history.execution_status = 'executed'
                  AND history.trade_status = 'closed'
                """
            ).fetchall()
        unattributed = 0
        for row in rows:
            if not row["closed_at"]:
                unattributed += 1
                continue
            try:
                closed_at = datetime.fromisoformat(str(row["closed_at"]))
                if closed_at.tzinfo is None:
                    closed_at = closed_at.replace(tzinfo=timezone.utc)
                close_date = closed_at.astimezone(
                    current.tzinfo if now is not None else None
                ).date()
            except (TypeError, ValueError):
                unattributed += 1
                continue
            if close_date > today:
                continue
            selected = []
            if close_date == today:
                selected.append("day")
            if week_start <= close_date <= today:
                selected.append("week")
            if month_start <= close_date <= today:
                selected.append("month")
            for period in selected:
                total = totals[period]
                total["records"] += 1
                total["record_ids"].append(int(row["id"]))
                profit = self._finite_number(row["realized_profit"])
                pips = self._finite_number(row["realized_pips"])
                if profit is not None:
                    total["profit"] += profit
                if pips is not None:
                    total["pips"] += pips
                if profit is None or pips is None:
                    total["missing"] += 1
                currency = str(row["currency"] or "")
                if currency:
                    total["currency"] = currency
        summary = {
            period: {
                **values,
                "profit": round(values["profit"], 2),
                "pips": round(values["pips"], 2),
            }
            for period, values in totals.items()
        }
        summary["unattributed"] = unattributed
        return summary
