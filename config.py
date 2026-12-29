"""Configuration loader for the public Holly Discord bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional fallback when python-dotenv is absent
    load_dotenv = None

DEFAULT_API_BASE_URL: str = "https://ddtools.com.br"
DEFAULT_PUBLIC_NATION_ID: int = 731783
DEFAULT_API_TIMEOUT: float = 15.0
DEFAULT_EASTER_EGG_CHANCE: float = 0.06
DEFAULT_EASTER_EGG_COOLDOWN: float = 120.0

PROJECT_ROOT: Path = Path(__file__).resolve().parent


def _load_env_file(env_path: Path) -> None:
    """Load key-value pairs from `.env` without overriding existing environment vars."""
    if not env_path.is_file():
        return
    if load_dotenv is not None:
        load_dotenv(dotenv_path=env_path, override=False)
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        clean_key = key.strip()
        clean_val = value.strip().strip("\"'")
        if clean_key and clean_key not in os.environ:
            os.environ[clean_key] = clean_val


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    """Parse a bounded integer environment variable with safe fallback."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _parse_float_env(
    name: str,
    default: float,
    *,
    minimum: float = 0.0,
    maximum: float = 3600.0,
) -> float:
    """Parse a bounded float environment variable with safe fallback."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _parse_optional_int_env(name: str, *, minimum: int = 1) -> Optional[int]:
    """Parse an optional bounded integer environment variable."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= minimum else None


def _parse_bool_env(name: str, default: bool = False) -> bool:
    """Parse a boolean environment variable with safe fallback."""
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class HollyConfig:
    """Runtime settings for the public Holly Discord bot."""

    discord_token: str = field(repr=False)
    api_base_url: str = DEFAULT_API_BASE_URL
    api_key: str = field(default="", repr=False)
    public_nation_id: int = DEFAULT_PUBLIC_NATION_ID
    api_timeout_seconds: float = DEFAULT_API_TIMEOUT
    easter_egg_chance: float = DEFAULT_EASTER_EGG_CHANCE
    easter_egg_cooldown_seconds: float = DEFAULT_EASTER_EGG_COOLDOWN
    enable_message_content: bool = False
    sync_guild_id: Optional[int] = None


def load_config(*, require_secrets: bool = True) -> HollyConfig:
    """Load and validate Holly configuration from `.env` and process environment."""
    _load_env_file(PROJECT_ROOT / ".env")

    token = os.environ.get("HOLLY_DISCORD_TOKEN", "").strip()
    base_url = (
        os.environ.get("DDTOOLS_API_BASE_URL", DEFAULT_API_BASE_URL).strip()
        or DEFAULT_API_BASE_URL
    ).rstrip("/")
    api_key = os.environ.get("DDTOOLS_API_KEY", "").strip()
    nation_id = _parse_int_env("HOLLY_PUBLIC_NATION_ID", DEFAULT_PUBLIC_NATION_ID, minimum=1)
    timeout_s = _parse_float_env(
        "HOLLY_API_TIMEOUT",
        DEFAULT_API_TIMEOUT,
        minimum=3.0,
        maximum=60.0,
    )
    egg_chance = _parse_float_env(
        "HOLLY_EASTER_EGG_CHANCE",
        DEFAULT_EASTER_EGG_CHANCE,
        minimum=0.0,
        maximum=1.0,
    )
    egg_cooldown = _parse_float_env(
        "HOLLY_EASTER_EGG_COOLDOWN",
        DEFAULT_EASTER_EGG_COOLDOWN,
        minimum=0.0,
        maximum=3600.0,
    )
    enable_msg_content = _parse_bool_env("HOLLY_MESSAGE_CONTENT_INTENT", default=False)
    sync_guild_id = _parse_optional_int_env("HOLLY_SYNC_GUILD_ID", minimum=1)

    if require_secrets and not token:
        raise RuntimeError("Missing required environment variable: HOLLY_DISCORD_TOKEN")
    if require_secrets and not api_key:
        raise RuntimeError("Missing required environment variable: DDTOOLS_API_KEY")

    return HollyConfig(
        discord_token=token,
        api_base_url=base_url,
        api_key=api_key,
        public_nation_id=nation_id,
        api_timeout_seconds=timeout_s,
        easter_egg_chance=egg_chance,
        easter_egg_cooldown_seconds=egg_cooldown,
        enable_message_content=enable_msg_content,
        sync_guild_id=sync_guild_id,
    )
