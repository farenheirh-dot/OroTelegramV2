"""Small rotating, local-only audit log for Telegram-to-MT5 decisions."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading


_APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OroTelegramV2"
_AUDIT_FILE = _APP_DIR / "diagnostics.jsonl"
_LOCK = threading.Lock()
_MAX_BYTES = 5 * 1024 * 1024
_BACKUPS = 3


def log_event(event: str, **details) -> None:
    """Append one structured event; diagnostic failures never interrupt trading."""
    try:
        record = {
            "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
            "event": str(event),
            **details,
        }
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        encoded = line.encode("utf-8")
        with _LOCK:
            _APP_DIR.mkdir(parents=True, exist_ok=True)
            try:
                current_size = _AUDIT_FILE.stat().st_size
            except OSError:
                current_size = 0
            if current_size + len(encoded) > _MAX_BYTES:
                oldest = _AUDIT_FILE.with_suffix(f".jsonl.{_BACKUPS}")
                oldest.unlink(missing_ok=True)
                for index in range(_BACKUPS - 1, 0, -1):
                    source = _AUDIT_FILE.with_suffix(f".jsonl.{index}")
                    if source.exists():
                        source.replace(_AUDIT_FILE.with_suffix(f".jsonl.{index + 1}"))
                if _AUDIT_FILE.exists():
                    _AUDIT_FILE.replace(_AUDIT_FILE.with_suffix(".jsonl.1"))
            with _AUDIT_FILE.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line)
    except Exception:
        # Never let an audit-file problem interfere with signal processing.
        return
