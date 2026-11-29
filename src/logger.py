"""Crypto Opportunity Alert - Structured logging with latency tracking."""

import logging
import sys
import time
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from logging.handlers import RotatingFileHandler
from typing import Any


class _LatencyTracker:
    """Tracks timing for pipeline stages."""

    def __init__(self, msg_id: int, source: str):
        self.msg_id = msg_id
        self.source = source
        self._marks: dict[str, float] = {}
        self._start = time.monotonic()
        self._telegram_received = None

    def mark(self, name: str) -> float:
        elapsed_ms = (time.monotonic() - self._start) * 1000
        self._marks[name] = elapsed_ms
        return elapsed_ms

    def to_dict(self) -> dict[str, Any]:
        return {
            "msg_id": self.msg_id,
            "source": self.source,
            "telegram_received": self._telegram_received,
            "marks": self._marks,
        }


class _PipelineLogger:
    """Logger with per-message latency tracking."""

    def __init__(self, name: str):
        self._logger = logging.getLogger(name)

    def _log(self, level: int, msg: str, extra: dict | None = None, **kwargs):
        data = {
            "ts": datetime.now(timezone.utc).isoformat(),
            **(extra or {}),
            **kwargs,
        }
        self._logger.log(level, "%s | %s", msg, json.dumps(data, ensure_ascii=False))

    def info(self, msg: str, **kwargs):
        self._log(logging.INFO, msg, **kwargs)

    def warning(self, msg: str, **kwargs):
        self._log(logging.WARNING, msg, **kwargs)

    def error(self, msg: str, **kwargs):
        self._log(logging.ERROR, msg, **kwargs)

    def debug(self, msg: str, **kwargs):
        self._log(logging.DEBUG, msg, **kwargs)


def setup_logging(log_dir: str = "logs", level: str = "INFO") -> _PipelineLogger:
    """Configure logging with rotating file + console handlers."""
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers.clear()

    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    # File handler — 10MB, 5 backups
    file_handler = RotatingFileHandler(
        log_path / "bot.log",
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    # Console handler
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    console.setLevel(logging.INFO)
    root.addHandler(console)

    # Suppress noisy libraries
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    return _PipelineLogger("crypto_alert")
