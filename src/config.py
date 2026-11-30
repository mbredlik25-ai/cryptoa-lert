"""Crypto Opportunity Alert - Configuration loader."""

import json
import os
import yaml
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any


def _get_env(key: str, default: str | None = None) -> str | None:
    """Load value from env var: CONFIG_{upper_key} or direct env var."""
    env_key = f"CONFIG_{key.upper()}"
    return os.environ.get(env_key) or os.environ.get(key.upper(), default)


@dataclass
class TelegramConfig:
    api_id: str = ""
    api_hash: str = ""
    session_name: str = "crypto_alert"
    channels: list[str] = field(default_factory=list)
    catch_up_on_start: bool = True
    catch_up_limit: int = 50


@dataclass
class AIConfig:
    provider: str = "google"
    api_key: str = ""
    model: str = "gemini-3.8-flash"
    base_url: str = ""  # For OpenAI-compatible APIs
    max_concurrent_requests: int = 10
    request_timeout: float = 15.0
    retry_max_attempts: int = 3
    retry_initial_delay: float = 1.0
    retry_backoff_multiplier: float = 2.0
    retry_max_delay: float = 30.0
    rpm_limit: int = 15


@dataclass
class PushoverConfig:
    user_key: str = ""
    api_token: str = ""
    device: str = ""
    sound: str = "siren"
    priority: int = 2
    retry: int = 60
    expire: int = 600
    enabled: bool = False


@dataclass
class DedupConfig:
    enabled: bool = True
    max_tracked_alerts: int = 20
    history_window_minutes: int = 60
    significance_threshold: float = 0.6


@dataclass
class Config:
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    pushover: PushoverConfig = field(default_factory=PushoverConfig)
    dedup: DedupConfig = field(default_factory=DedupConfig)
    analysis: dict[str, Any] = field(default_factory=dict)
    database: dict[str, Any] = field(default_factory=dict)


def load_config(path: str | Path = "config.yaml") -> Config:
    """Load configuration from YAML file with env var overrides."""
    cfg_path = Path(path)
    if not cfg_path.is_absolute():
        # Look relative to the project root (parent of src/)
        project_root = Path(__file__).resolve().parent.parent
        cfg_path = project_root / path
        if not cfg_path.exists():
            # Fallback: try current working directory (Railway /app)
            cfg_path = Path.cwd() / path

    if not cfg_path.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")

    with open(cfg_path, "r", encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}

    def _deep_merge(base: dict, override: dict) -> dict:
        result = dict(base)
        for k, v in override.items():
            if isinstance(v, dict) and k in result and isinstance(result[k], dict):
                result[k] = _deep_merge(result[k], v)
            else:
                result[k] = v
        return result

    # Env var overrides
    env_overrides: dict[str, Any] = {}
    prefix = "CRYPTOALERT_"
    for env_key, env_val in os.environ.items():
        if env_key.startswith(prefix):
            sub_key = env_key[len(prefix):].lower()
            parts = sub_key.split("_", 1)
            if len(parts) == 2:
                section, key = parts
                if section not in env_overrides:
                    env_overrides[section] = {}
                env_overrides[section][key] = env_val

    if env_overrides:
        raw = _deep_merge(raw, env_overrides)

    cfg = Config()

    # Helper: parse env value — JSON if possible, else string
    def _parse_env_value(key: str, val: str) -> Any:
        if not isinstance(val, str):
            return val
        val_stripped = val.strip()
        if val_stripped.startswith("[") or val_stripped.startswith("{"):
            try:
                return json.loads(val_stripped)
            except json.JSONDecodeError:
                pass
        # bool
        if val_stripped.lower() in ("true", "false"):
            return val_stripped.lower() == "true"
        # int/float
        try:
            return int(val_stripped)
        except ValueError:
            pass
        try:
            return float(val_stripped)
        except ValueError:
            return val

    # Telegram
    t = raw.get("telegram", {})
    cfg.telegram = TelegramConfig(
        api_id=str(t.get("api_id", _get_env("TELEGRAM_API_ID", ""))),
        api_hash=str(t.get("api_hash", _get_env("TELEGRAM_API_HASH", ""))),
        session_name=str(t.get("session_name", "crypto_alert")),
        channels=list(t.get("channels", [])),
        catch_up_on_start=bool(t.get("catch_up_on_start", True)),
        catch_up_limit=int(t.get("catch_up_limit", 50)),
    )
    # Override telegram channels from env if present
    env_channels_raw = os.environ.get("CRYPTOALERT_TELEGRAM_CHANNELS")
    if env_channels_raw:
        parsed = _parse_env_value("channels", env_channels_raw)
        if isinstance(parsed, list):
            cfg.telegram.channels = [str(c) for c in parsed]

    # AI
    a = raw.get("ai", {})
    cfg.ai = AIConfig(
        provider=str(a.get("provider", "google")),
        api_key=str(a.get("api_key", _get_env("AI_API_KEY", ""))),
        model=str(a.get("model", "gemini-3.8-flash")),
        base_url=str(a.get("base_url", "")),
        max_concurrent_requests=int(a.get("max_concurrent_requests", 10)),
        request_timeout=float(a.get("request_timeout", 15.0)),
        retry_max_attempts=int(a.get("retry_max_attempts", 3)),
        retry_initial_delay=float(a.get("retry_initial_delay", 1.0)),
        retry_backoff_multiplier=float(a.get("retry_backoff_multiplier", 2.0)),
        retry_max_delay=float(a.get("retry_max_delay", 30.0)),
        rpm_limit=int(a.get("rpm_limit", 15)),
    )

    # Pushover
    p = raw.get("pushover", {})
    cfg.pushover = PushoverConfig(
        user_key=str(p.get("user_key", _get_env("PUSHOVER_USER_KEY", ""))),
        api_token=str(p.get("api_token", _get_env("PUSHOVER_API_TOKEN", ""))),
        device=str(p.get("device", "")),
        sound=str(p.get("sound", "siren")),
        priority=int(p.get("priority", 2)),
        retry=int(p.get("retry", 60)),
        expire=int(p.get("expire", 600)),
        enabled=bool(p.get("enabled", False)),
    )

    # Dedup
    d = raw.get("dedup", {})
    cfg.dedup = DedupConfig(
        enabled=bool(d.get("enabled", True)),
        max_tracked_alerts=int(d.get("max_tracked_alerts", 20)),
        history_window_minutes=int(d.get("history_window_minutes", 60)),
        significance_threshold=float(d.get("significance_threshold", 0.6)),
    )

    cfg.analysis = raw.get("analysis", {})
    cfg.database = raw.get("database", {})

    return cfg
