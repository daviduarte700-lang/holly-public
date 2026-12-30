"""Public Holly Discord bot consuming the read-only ddtools.com.br API."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import shlex
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote_plus

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from config import HollyConfig, load_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("holly_public")

EMBED_COLOR_PRIMARY: int = 0x9B59B6
EMBED_COLOR_AI: int = 0x5865F2
EMBED_COLOR_SUCCESS: int = 0x2ECC71
EMBED_COLOR_WARNING: int = 0xE67E22
EMBED_COLOR_ERROR: int = 0xE74C3C

MAX_SEARCH_RESULTS: int = 5
PREFIX_SEARCH_COOLDOWN_SECONDS: float = 2.0

_ALNUM_CHAR_RE = re.compile(r"[A-Za-z0-9À-ÿ]")
_URL_RE = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_MENTION_ONLY_RE = re.compile(r"^(?:<[@#][!&]?\d+>\s*)+$")
_MMR_RE = re.compile(r"^\d+/\d+/\d+/\d+$")
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_PATH_REDACT_RE = re.compile(r"(?:/[A-Za-z0-9._-]+){2,}")
_LEADING_NOISE_CHARS: str = "!?.,:;)]}-_=+*~`'\""
VALID_BUILD_MODES: Tuple[str, ...] = ("war", "econ", "balanced")
COMMAND_CATALOG_CACHE_TTL: float = 300.0
MAX_GENERIC_ARGS_LEN: int = 2048
MAX_BUILD_VALIDATE_LEN: int = 4096
MAX_SCORE_INPUT: float = 10_000_000.0

PUBLIC_ALLOWED_DOMAINS: Tuple[str, ...] = (
    "alliance",
    "audit",
    "baseball",
    "city",
    "core",
    "corps",
    "defaults",
    "econ",
    "imf",
    "market",
    "nation",
    "un",
    "war",
    "wto",
)

BLOCKED_DOMAINS: Tuple[str, ...] = (
    "admin",
    "bank",
    "concord",
    "games",
    "mailman",
    "pnw_api",
    "pnw_data",
    "tun",
    "ui",
)

SENSITIVE_OUTPUT_KEYS: Tuple[str, ...] = (
    "api_key",
    "bankrecs",
    "discord_id",
    "estimated_cash",
    "estimated_resources_json",
    "owner_discord_id",
    "password",
    "secret",
    "tax_id",
    "token",
)

MENTION_COMMAND_ALIASES: Dict[str, str] = {
    "alliance": "alliance.public_profile",
    "alliances": "alliance.public_rankings",
    "attack": "war.attack_projection",
    "audit": "audit.nation",
    "audit_aa": "audit.alliance",
    "baseball": "baseball.top_teams",
    "beige": "war.beige_watch",
    "city_purchases": "nation.city_purchases",
    "citycost": "core.city_cost",
    "compare": "war.compare_nations",
    "corp": "corps.profile",
    "corps": "corps.market_overview",
    "extended": "nation.extended",
    "high_mil": "war.targets_high_mil",
    "history": "market.price_history",
    "imf": "imf.econ_indicators",
    "infra": "core.infra_cost",
    "land": "core.land_cost",
    "mmr": "war.nation_mmr",
    "nuke_targets": "war.nuke_targets",
    "nuketargets": "war.nuke_targets",
    "profit": "market.production_profit",
    "rankings": "nation.ranking",
    "spread": "market.spread",
    "spy": "war.spy_odds",
    "targets": "war.targets",
    "tiering": "war.coalition_tiering",
    "trade": "market.trade_estimate",
    "un": "un.public_overview",
    "vwap": "market.vwap_prices",
    "wars": "war.global_active_summary",
    "wto": "wto.market_overview",
}

HOLLY_DELAY_RANGE: Tuple[float, float] = (1.5, 2.0)
REPEAT_WINDOW_SECONDS: float = 90.0
ERROR_WINDOW_SECONDS: float = 180.0
STATE_TTL_SECONDS: float = 300.0
MAX_STATE_ENTRIES: int = 1024

MARKET_DISPLAY_ORDER: Tuple[str, ...] = (
    "coal",
    "oil",
    "uranium",
    "iron",
    "bauxite",
    "lead",
    "gasoline",
    "munitions",
    "steel",
    "aluminum",
    "food",
    "credits",
)

HOLLY_QUIPS: Dict[str, Tuple[str, ...]] = {
    "repeated_command": (
        "Already checked that a moment ago, mate. Memory like a goldfish, eh?",
        "Same command again? Alright, I'll pretend I didn't just tell you.",
        "IQ of 6,000 and I'm still repeating myself. Give me a second...",
    ),
    "consecutive_errors": (
        "Two swings, two misses. Let me tidy this up before something catches fire.",
        "Brilliant effort. Truly inspiring. Fetching the actual answer now...",
    ),
    "random_query": (
        "Alright, hold on... I've got an IQ of 6,000, not infinite patience.",
        "Fetching your Orbis telemetry. Try not to press anything shiny.",
        "Running the numbers. Honestly, it's like babysitting a toaster.",
        "Just a tick — dusting off the spreadsheets for you.",
    ),
    "empty_mention": (
        "Alright, I'm awake. Try `@Holly !market`, `@Holly /build generate 2000 war`, "
        "or mention me with any search query (e.g. `@Holly war range`).",
        "IQ of 6,000 and you just waved at me? Run `@Holly !market`, "
        "`@Holly /build generate 2000 war`, or ask `@Holly beige exits`.",
        "Yes, mate? Try `@Holly !market`, `@Holly /build generate 2000 war`, "
        "or use `/holly find` and `/holly build`.",
    ),
}


class ApiClientError(RuntimeError):
    """Raised when the ddtools.com.br API returns an error or cannot be reached."""


class DDToolsApiClient:
    """Thin async HTTP client for the read-only `https://ddtools.com.br/api/*` endpoints."""

    def __init__(self, config: HollyConfig) -> None:
        self._base_url: str = config.api_base_url.rstrip("/")
        self._api_key: str = config.api_key
        self._timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=config.api_timeout_seconds
        )
        self._session: Optional[aiohttp.ClientSession] = None

    async def start(self) -> None:
        """Open the shared `aiohttp.ClientSession`."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=self._timeout,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "holly-public-bot/0.1",
                },
            )

    async def close(self) -> None:
        """Close the shared `aiohttp.ClientSession` cleanly."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _require_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            raise ApiClientError("HTTP client session is not initialized.")
        return self._session

    async def get_health(self) -> Tuple[Dict[str, Any], float]:
        """Call `GET /api/health` and return `(payload, latency_ms)`."""
        session = self._require_session()
        url = f"{self._base_url}/api/health"
        started = time.perf_counter()
        try:
            async with session.get(url) as resp:
                latency_ms = (time.perf_counter() - started) * 1000.0
                payload = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(payload, Mapping):
                    raise ApiClientError(f"Health endpoint returned HTTP {resp.status}.")
                return dict(payload), latency_ms
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(f"Unable to reach ddtools API: {type(exc).__name__}") from exc

    async def list_commands(
        self,
        *,
        public_only: bool = True,
    ) -> List[Dict[str, Any]]:
        """Call `GET /api/commands` authenticated with `X-API-Key`."""
        session = self._require_session()
        suffix = "?public_only=true" if public_only else ""
        url = f"{self._base_url}/api/commands{suffix}"
        headers = {"X-API-Key": self._api_key}
        try:
            async with session.get(url, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(payload, Mapping):
                    raise ApiClientError(
                        f"Commands listing returned HTTP {resp.status}."
                    )
                raw = payload.get("commands") or []
                return [dict(item) for item in raw if isinstance(item, Mapping)]
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(
                f"Failed to list ddtools commands: {type(exc).__name__}"
            ) from exc

    async def execute_command(
        self,
        command_name: str,
        *,
        args: Optional[List[Any]] = None,
        kwargs: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Call `POST /api/command/{command_name}` authenticated with `X-API-Key`."""
        session = self._require_session()
        url = f"{self._base_url}/api/command/{command_name}"
        body: Dict[str, Any] = {"args": args or [], "kwargs": kwargs or {}}
        if user_id is not None and int(user_id) > 0:
            body["user_id"] = int(user_id)
        headers = {
            "Content-Type": "application/json",
            "X-API-Key": self._api_key,
        }
        try:
            async with session.post(url, json=body, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if not isinstance(payload, Mapping):
                    raise ApiClientError(f"Unexpected response from API (HTTP {resp.status}).")
                if resp.status == 401:
                    raise ApiClientError("API authentication failed (invalid X-API-Key).")
                if resp.status == 403:
                    raise ApiClientError("API key is not permitted to run this command.")
                if resp.status == 429:
                    raise ApiClientError("Rate limit exceeded on ddtools API. Try again shortly.")
                if resp.status >= 400 or not payload.get("ok"):
                    msg = _sanitize_client_error(
                        payload.get("error") or f"API error (HTTP {resp.status})."
                    )
                    raise ApiClientError(msg)
                return dict(payload)
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(f"Request to ddtools API failed: {type(exc).__name__}") from exc

    async def get_defaults(self, *, user_id: int) -> Dict[str, Any]:
        """Call `GET /api/defaults?user_id=...` authenticated with `X-API-Key`."""
        session = self._require_session()
        url = f"{self._base_url}/api/defaults?user_id={int(user_id)}"
        headers = {"X-API-Key": self._api_key}
        try:
            async with session.get(url, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(payload, Mapping) or not payload.get("ok"):
                    msg = _sanitize_client_error(
                        (payload.get("error") if isinstance(payload, Mapping) else None)
                        or f"Defaults request failed (HTTP {resp.status})."
                    )
                    raise ApiClientError(msg)
                return dict(payload)
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(f"Defaults request failed: {type(exc).__name__}") from exc

    async def set_defaults(
        self,
        *,
        user_id: int,
        updates: Mapping[str, Any],
    ) -> Dict[str, Any]:
        """Call `PUT /api/defaults` authenticated with `X-API-Key`."""
        session = self._require_session()
        url = f"{self._base_url}/api/defaults"
        body: Dict[str, Any] = {"user_id": int(user_id), **dict(updates)}
        headers = {
            "Content-Type": "application/json",
            "X-API-Key": self._api_key,
        }
        try:
            async with session.put(url, json=body, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(payload, Mapping) or not payload.get("ok"):
                    msg = _sanitize_client_error(
                        (payload.get("error") if isinstance(payload, Mapping) else None)
                        or f"Failed to save defaults (HTTP {resp.status})."
                    )
                    raise ApiClientError(msg)
                return dict(payload)
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(f"Failed to save defaults: {type(exc).__name__}") from exc

    async def clear_defaults(
        self,
        *,
        user_id: int,
        field: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Call `DELETE /api/defaults` authenticated with `X-API-Key`."""
        session = self._require_session()
        suffix = f"&field={quote_plus(field)}" if field else ""
        url = f"{self._base_url}/api/defaults?user_id={int(user_id)}{suffix}"
        headers = {"X-API-Key": self._api_key}
        try:
            async with session.delete(url, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(payload, Mapping) or not payload.get("ok"):
                    msg = _sanitize_client_error(
                        (payload.get("error") if isinstance(payload, Mapping) else None)
                        or f"Failed to clear defaults (HTTP {resp.status})."
                    )
                    raise ApiClientError(msg)
                return dict(payload)
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(f"Failed to clear defaults: {type(exc).__name__}") from exc

    async def search_commands(
        self,
        query: str,
        *,
        limit: int = MAX_SEARCH_RESULTS,
        use_ai: bool = True,
    ) -> Dict[str, Any]:
        """Call `POST /api/commands/search` authenticated with `X-API-Key`."""
        session = self._require_session()
        url = f"{self._base_url}/api/commands/search"
        body = {
            "query": query,
            "limit": max(1, min(15, int(limit))),
            "use_ai": bool(use_ai),
        }
        headers = {
            "Content-Type": "application/json",
            "X-API-Key": self._api_key,
        }
        try:
            async with session.post(url, json=body, headers=headers) as resp:
                payload = await resp.json(content_type=None)
                if not isinstance(payload, Mapping):
                    raise ApiClientError(
                        f"Unexpected search response from API (HTTP {resp.status})."
                    )
                if resp.status == 401:
                    raise ApiClientError("API authentication failed (invalid X-API-Key).")
                if resp.status == 403:
                    raise ApiClientError("API key is not permitted to search commands.")
                if resp.status == 429:
                    raise ApiClientError(
                        "Rate limit exceeded on ddtools API. Try again shortly."
                    )
                if resp.status >= 400 or not payload.get("ok"):
                    msg = str(payload.get("error") or f"API error (HTTP {resp.status}).")
                    raise ApiClientError(msg)
                return dict(payload)
        except ApiClientError:
            raise
        except Exception as exc:
            raise ApiClientError(
                f"Search request to ddtools API failed: {type(exc).__name__}"
            ) from exc


def parse_question_query(content: str) -> Optional[str]:
    """
    Extract a valid `?` command-search query while suppressing chat false positives.

    Ignores bare `?`, `??`, `???`, `?!`, leading punctuation noise, URLs,
    multi-line messages, mention-only strings, and single-character prompts.
    """
    raw = str(content or "").strip()
    if not raw.startswith("?") or raw.startswith("??"):
        return None
    query = raw[1:].strip()
    if not query or "\n" in query or len(query) > 200:
        return None
    if query[0] in _LEADING_NOISE_CHARS:
        return None
    if _URL_RE.search(query) or _MENTION_ONLY_RE.match(query):
        return None
    if len(_ALNUM_CHAR_RE.findall(query)) < 2:
        return None
    return query


@dataclass(frozen=True)
class ParsedMention:
    """Structured result of parsing a direct `@Holly` message."""

    mode: str
    prefix: str = ""
    command: str = ""
    subcommand: str = ""
    args_text: str = ""
    raw_query: str = ""


def _parse_prefixed_command(prefix: str, body: str) -> ParsedMention:
    """Parse the command, optional subcommand, and raw arguments after `/` or `!`."""
    clean_body = body[:4000].strip()
    parts = clean_body.split(None, 1)
    cmd = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "holly":
        if not rest:
            return ParsedMention(mode="empty")
        next_parts = rest.split(None, 1)
        cmd = next_parts[0].lower()
        rest = next_parts[1].strip() if len(next_parts) > 1 else ""
        clean_body = f"{cmd} {rest}".strip()

    raw_query = " ".join(clean_body.splitlines()).strip()[:200]
    if cmd == "build":
        if rest:
            sub_parts = rest.split(None, 1)
            return ParsedMention(
                mode="command",
                prefix=prefix,
                command="build",
                subcommand=sub_parts[0].lower(),
                args_text=sub_parts[1].strip() if len(sub_parts) > 1 else "",
                raw_query=raw_query,
            )
        return ParsedMention(
            mode="command",
            prefix=prefix,
            command="build",
            subcommand="",
            args_text="",
            raw_query="build",
        )

    return ParsedMention(
        mode="command",
        prefix=prefix,
        command=cmd,
        subcommand="",
        args_text=rest,
        raw_query=raw_query,
    )


def parse_bot_mention(
    content: str,
    bot_id: int,
    *,
    directly_mentioned: bool = False,
) -> Optional[ParsedMention]:
    """
    Detect a direct `@Holly` mention and classify it as command, search, or empty.

    Works with `intents.message_content = False` because Discord still delivers
    `message.content` whenever the bot user is directly mentioned.
    """
    if bot_id <= 0:
        return None

    raw = str(content or "")
    mention_re = re.compile(rf"<@!?{int(bot_id)}>")
    matches = list(mention_re.finditer(raw))
    if not matches and not directly_mentioned:
        return None

    if matches:
        after = mention_re.sub(" ", raw[matches[0].end():]).strip()
        candidate = after if after else mention_re.sub(" ", raw).strip()
    else:
        candidate = raw.strip()

    candidate = candidate.lstrip(" \t,:;-").strip()
    if not candidate:
        return ParsedMention(mode="empty")

    if candidate[0] in ("/", "!"):
        if len(candidate) >= 2 and candidate[1].isalpha():
            return _parse_prefixed_command(candidate[0], candidate[1:])
        return ParsedMention(mode="empty")

    if "\n" in candidate:
        candidate = candidate.splitlines()[0].strip()
    if len(candidate) > 200:
        candidate = candidate[:200].strip()
    if (
        not candidate
        or candidate[0] in _LEADING_NOISE_CHARS
        or _URL_RE.search(candidate)
        or _MENTION_ONLY_RE.match(candidate)
        or len(_ALNUM_CHAR_RE.findall(candidate)) < 2
    ):
        return ParsedMention(mode="empty")
    return ParsedMention(mode="search", raw_query=candidate)


def parse_bot_mention_query(
    content: str,
    bot_id: int,
    *,
    directly_mentioned: bool = False,
) -> Tuple[bool, Optional[str]]:
    """Backward-compatible wrapper returning `(is_mentioned, query_or_empty)`."""
    parsed = parse_bot_mention(
        content,
        bot_id,
        directly_mentioned=directly_mentioned,
    )
    if parsed is None:
        return False, None
    if parsed.mode == "empty":
        return True, ""
    return True, parsed.raw_query


def _parse_int_token(raw: str) -> Optional[int]:
    """Parse an integer token allowing thousand-separator commas."""
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        return None


def _parse_float_token(raw: str) -> Optional[float]:
    """Parse a float token allowing thousand-separator commas."""
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_build_generate_args(
    args_text: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse positional or `key=value` arguments for `build generate`."""
    infra: int = 2000
    infra_set: bool = False
    mode: str = "balanced"
    mmr: Optional[str] = None
    land: Optional[int] = None

    tokens = args_text.strip().split()
    for tok in tokens:
        if "=" in tok:
            key, val = tok.split("=", 1)
            k = key.strip().lower()
            v = val.strip()
            if k == "infra":
                parsed_i = _parse_int_token(v)
                if parsed_i is None or not (50 <= parsed_i <= 10000):
                    return None, "Infra must be an integer between `50` and `10000`."
                infra = parsed_i
                infra_set = True
            elif k == "mode":
                low = v.lower()
                if low not in VALID_BUILD_MODES:
                    return None, "Mode must be one of `war`, `econ`, or `balanced`."
                mode = low
            elif k == "mmr":
                if not (_MMR_RE.match(v) or (len(v) == 4 and v.isdigit()) or v.lower() == "any"):
                    return None, "MMR must use `B/F/H/D` (`5/5/5/3`), 4 digits (`5553`), or `any`."
                mmr = v
            elif k == "land":
                parsed_l = _parse_int_token(v)
                if parsed_l is None or not (1 <= parsed_l <= 50000):
                    return None, "Land must be an integer between `1` and `50000`."
                land = parsed_l
            else:
                return None, f"Unknown option `{k}` for `build generate`."
            continue

        low = tok.lower()
        if low in VALID_BUILD_MODES:
            mode = low
        elif _MMR_RE.match(tok) or low == "any" or (
            mmr is None
            and infra_set
            and len(tok) == 4
            and tok.isdigit()
            and not tok.endswith("00")
            and all(int(ch) <= cap for ch, cap in zip(tok, (5, 5, 5, 3)))
        ):
            mmr = tok
        else:
            num = _parse_int_token(tok)
            if num is None:
                return (
                    None,
                    "Invalid argument "
                    f"`{tok}`. Usage: `@Holly !build generate [infra] [war|econ|balanced] "
                    "[mmr] [land]`.",
                )
            if not infra_set:
                if not (50 <= num <= 10000):
                    return None, "Infra must be an integer between `50` and `10000`."
                infra = num
                infra_set = True
            elif land is None:
                if not (1 <= num <= 50000):
                    return None, "Land must be an integer between `1` and `50000`."
                land = num
            else:
                return (
                    None,
                    "Too many numeric arguments. Usage: "
                    "`@Holly !build generate [infra] [mode] [mmr] [land]`.",
                )

    result: Dict[str, Any] = {"infra": infra, "mode": mode}
    if mmr is not None:
        result["mmr"] = mmr
    if land is not None:
        result["land"] = land
    return result, None


def parse_build_validate_args(
    args_text: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse JSON payload and optional `infra`/`land` overrides for `build validate`."""
    raw = args_text.strip()
    if not raw:
        return (
            None,
            'Usage: `@Holly /build validate {"nuclear_power":1,"barracks":5} [infra] [land]`',
        )

    if raw.strip() and len(raw) > MAX_BUILD_VALIDATE_LEN:
        return None, f"Payload exceeds maximum length of {MAX_BUILD_VALIDATE_LEN} characters."
    fenced = _CODE_FENCE_RE.search(raw)
    if fenced:
        json_candidate = fenced.group(1).strip()
        extra_text = (raw[: fenced.start()] + " " + raw[fenced.end() :]).strip()
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end <= start:
            return (
                None,
                "Please provide a JSON object for `build validate` "
                '(e.g. `@Holly /build validate {"nuclear_power":1,"barracks":5}`).',
            )
        json_candidate = raw[start : end + 1].strip()
        extra_text = (raw[:start] + " " + raw[end + 1 :]).replace("`", " ").strip()

    try:
        parsed_obj = json.loads(json_candidate)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON payload: `{exc.msg}`."
    if not isinstance(parsed_obj, Mapping):
        return None, "Building payload must be a JSON object (`{...}`)."

    infra: Optional[int] = None
    land: Optional[int] = None
    for tok in extra_text.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            key = k.strip().lower()
            val = _parse_int_token(v)
            if key == "infra":
                if val is None or not (50 <= val <= 10000):
                    return None, "Infra must be an integer between `50` and `10000`."
                infra = val
            elif key == "land":
                if val is None or not (1 <= val <= 50000):
                    return None, "Land must be an integer between `1` and `50000`."
                land = val
            else:
                return None, f"Unknown option `{key}` for `build validate`."
            continue

        num = _parse_int_token(tok)
        if num is None:
            return (
                None,
                f"Unexpected token `{tok}`. Usage: `@Holly /build validate <json> [infra] [land]`.",
            )
        if infra is None:
            if not (50 <= num <= 10000):
                return None, "Infra must be an integer between `50` and `10000`."
            infra = num
        elif land is None:
            if not (1 <= num <= 50000):
                return None, "Land must be an integer between `1` and `50000`."
            land = num
        else:
            return None, "Too many extra arguments for `build validate`."

    result: Dict[str, Any] = {"buildings_json": json_candidate}
    if infra is not None:
        result["infra"] = infra
    if land is not None:
        result["land"] = land
    return result, None


def format_synced_commands(commands_list: Sequence[Any]) -> List[str]:
    """Return sorted leaf slash-command paths returned by `CommandTree.sync()`."""
    paths: List[str] = []

    def _walk(prefix: str, options: Sequence[Any]) -> None:
        sub_items = [opt for opt in options if hasattr(opt, "options")]
        if not sub_items:
            paths.append(prefix)
            return
        for opt in sub_items:
            opt_name = str(getattr(opt, "name", "")).strip()
            opt_children = getattr(opt, "options", None) or []
            _walk(f"{prefix} {opt_name}".strip(), opt_children)

    for cmd in commands_list:
        name = str(getattr(cmd, "name", "")).strip()
        if not name:
            continue
        _walk(f"/{name}", getattr(cmd, "options", None) or [])

    return sorted(paths)


def format_tree_commands(tree: app_commands.CommandTree) -> List[str]:
    """Return sorted leaf slash-command paths currently registered on a `CommandTree`."""
    paths: List[str] = []

    def _walk(prefix: str, node: Any) -> None:
        children = getattr(node, "commands", None)
        if not children:
            paths.append(prefix)
            return
        for child in children:
            child_name = str(getattr(child, "name", "")).strip()
            _walk(f"{prefix} {child_name}".strip(), child)

    for cmd in tree.get_commands():
        name = str(getattr(cmd, "name", "")).strip()
        if not name:
            continue
        _walk(f"/{name}", cmd)

    return sorted(paths)


@dataclass
class _UserSarcasmState:
    last_command: str = ""
    last_command_ts: float = 0.0
    consecutive_errors: int = 0
    last_error_ts: float = 0.0
    last_quip_ts: float = 0.0
    last_seen_ts: float = 0.0


class HollySarcasmTracker:
    """In-memory cooldown and trigger tracker for Holly's sarcastic Easter Egg."""

    def __init__(
        self,
        *,
        random_chance: float = 0.06,
        cooldown_seconds: float = 120.0,
    ) -> None:
        self.random_chance = max(0.0, min(1.0, float(random_chance)))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._states: Dict[Tuple[int, int], _UserSarcasmState] = {}

    def _prune(self, now: float) -> None:
        cutoff = now - STATE_TTL_SECONDS
        expired = [k for k, st in self._states.items() if st.last_seen_ts < cutoff]
        for key in expired:
            self._states.pop(key, None)
        if len(self._states) > MAX_STATE_ENTRIES:
            oldest = sorted(self._states.items(), key=lambda kv: kv[1].last_seen_ts)
            for key, _ in oldest[: len(oldest) // 2]:
                self._states.pop(key, None)

    def _state(self, user_id: int, channel_id: int, now: float) -> _UserSarcasmState:
        self._prune(now)
        key = (int(user_id), int(channel_id))
        state = self._states.get(key)
        if state is None:
            state = _UserSarcasmState(last_seen_ts=now)
            self._states[key] = state
        return state

    def _in_cooldown(self, state: _UserSarcasmState, now: float) -> bool:
        return (
            self.cooldown_seconds > 0.0
            and state.last_quip_ts > 0.0
            and (now - state.last_quip_ts) < self.cooldown_seconds
        )

    def pick_quip(
        self,
        user_id: int,
        channel_id: int,
        command_sig: str,
    ) -> Optional[str]:
        """Record a command invocation and optionally return a dry Holly quip."""
        now = time.monotonic()
        state = self._state(user_id, channel_id, now)
        state.last_seen_ts = now
        state.consecutive_errors = 0

        normalized = " ".join(command_sig.strip().lower().split())
        is_repeat = (
            bool(normalized)
            and state.last_command == normalized
            and (now - state.last_command_ts) <= REPEAT_WINDOW_SECONDS
        )
        state.last_command = normalized
        state.last_command_ts = now

        if self._in_cooldown(state, now):
            return None
        if is_repeat:
            state.last_quip_ts = now
            return random.choice(HOLLY_QUIPS["repeated_command"])
        if self.random_chance > 0.0 and random.random() < self.random_chance:
            state.last_quip_ts = now
            return random.choice(HOLLY_QUIPS["random_query"])
        return None

    def record_error(self, user_id: int, channel_id: int) -> Optional[str]:
        """Record a command error and return a quip on two consecutive errors."""
        now = time.monotonic()
        state = self._state(user_id, channel_id, now)
        state.last_seen_ts = now
        if state.last_error_ts > 0.0 and (now - state.last_error_ts) <= ERROR_WINDOW_SECONDS:
            state.consecutive_errors += 1
        else:
            state.consecutive_errors = 1
        state.last_error_ts = now

        if state.consecutive_errors >= 2:
            state.consecutive_errors = 0
            if not self._in_cooldown(state, now):
                state.last_quip_ts = now
                return random.choice(HOLLY_QUIPS["consecutive_errors"])
        return None


async def deliver_with_holly_easter_egg(
    interaction: discord.Interaction,
    *,
    quip: Optional[str],
    work: Callable[[], Awaitable[discord.Embed]],
    view: Optional[discord.ui.View] = None,
    delay_range: Tuple[float, float] = HOLLY_DELAY_RANGE,
) -> None:
    """
    Execute `work()` and deliver the embed (plus optional clickable link view).

    When `quip` is set, runs Holly's signature `send -> sleep -> edit` flow so the
    dry one-liner appears briefly before morphing into the real telemetry embed.
    """
    edit_kwargs: Dict[str, Any] = {}
    if view is not None:
        edit_kwargs["view"] = view

    if quip:
        await interaction.response.send_message(content=quip)
        delay_s = random.uniform(*delay_range)
        started = time.monotonic()
        embed = await work()
        remaining = delay_s - (time.monotonic() - started)
        if remaining > 0.0:
            await asyncio.sleep(remaining)
        await interaction.edit_original_response(content=None, embed=embed, **edit_kwargs)
        return

    await interaction.response.defer()
    embed = await work()
    await interaction.edit_original_response(embed=embed, **edit_kwargs)


def _fmt_usd(value: Any) -> str:
    try:
        return f"${float(value):,.0f}"
    except (TypeError, ValueError):
        return "N/A"


def _fmt_num(value: Any, decimals: int = 0) -> str:
    try:
        num = float(value)
        return f"{num:,.{decimals}f}"
    except (TypeError, ValueError):
        return "N/A"


def _sanitize_client_error(raw: Any, fallback: str = "Request could not be completed.") -> str:
    """Strip file paths, control characters, and overly long details from error messages."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    if not text or "traceback" in text.lower():
        return fallback
    cleaned = _PATH_REDACT_RE.sub("[redacted]", text)
    return cleaned[:240] or fallback


def _error_embed(title: str, message: str) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=_sanitize_client_error(message),
        color=EMBED_COLOR_ERROR,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br")
    return embed


def build_defaults_embed(title: str, payload: Mapping[str, Any]) -> discord.Embed:
    """Render saved user defaults into a clean Discord embed."""
    defs = payload.get("defaults") if isinstance(payload.get("defaults"), Mapping) else {}
    embed = discord.Embed(
        title=title,
        description=(
            "Saved defaults are automatically used when omitted in nation, "
            "war, audit, and city build commands."
        ),
        color=EMBED_COLOR_PRIMARY,
    )
    embed.add_field(
        name="Default Nation ID",
        value=f"`{defs.get('default_nation_id') or 'Not set'}`",
        inline=True,
    )
    embed.add_field(
        name="Default Alliance ID",
        value=f"`{defs.get('default_alliance_id') or 'Not set'}`",
        inline=True,
    )
    embed.add_field(
        name="Default MMR",
        value=f"`{defs.get('default_mmr') or 'Not set'}`",
        inline=True,
    )
    embed.add_field(
        name="Default Infra",
        value=f"`{defs.get('default_infra') or 'Not set'}`",
        inline=True,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br • /holly defaults")
    return embed


def _catalog_search_url(base_url: str, query: str) -> str:
    clean_base = base_url.rstrip("/")
    encoded = quote_plus(str(query or "").strip()[:80])
    return f"{clean_base}/pnw/commands?q={encoded}" if encoded else f"{clean_base}/pnw/commands"


def build_catalog_link_view(base_url: str, query: str) -> discord.ui.View:
    """Create a lightweight view with a clickable link to the ddtools command catalog."""
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="Browse on ddtools.com.br",
            url=_catalog_search_url(base_url, query),
            style=discord.ButtonStyle.link,
        )
    )
    return view


def build_search_embed(
    query: str,
    payload: Mapping[str, Any],
    *,
    base_url: str,
) -> discord.Embed:
    """Format `POST /api/commands/search` JSON results into a clean clickable embed."""
    safe_query = str(payload.get("query") or query).strip()[:80]
    results = payload.get("results") or []
    total_indexed = int(payload.get("total_indexed") or 0)
    used_ai = bool(payload.get("used_ai"))
    ai_model = str(payload.get("ai_model") or "").strip()
    catalog_url = _catalog_search_url(base_url, safe_query)

    if not results:
        embed = discord.Embed(
            title=f'Command Search — "{safe_query}"'[:256],
            url=catalog_url,
            description=(
                f"No commands matched `{safe_query}` across **{total_indexed:,}** "
                f"indexed commands.\n"
                f"Try broader keywords or [browse the full catalog]({catalog_url})."
            ),
            color=EMBED_COLOR_WARNING,
        )
        embed.set_footer(text="Holly Public • ddtools.com.br • Offline Index")
        return embed

    if used_ai:
        mode_label = f"Groq AI ({ai_model})" if ai_model else "Groq AI"
        color = EMBED_COLOR_AI
    else:
        mode_label = "Instant Offline Index"
        color = EMBED_COLOR_PRIMARY

    embed = discord.Embed(
        title=f'Command Search — "{safe_query}"'[:256],
        url=catalog_url,
        description=(
            f"Showing top **{len(results)}** of **{total_indexed:,}** indexed commands "
            f"via **{mode_label}**.\n"
            f"[Open interactive catalog on ddtools.com.br]({catalog_url})"
        ),
        color=color,
    )

    for item in results[:MAX_SEARCH_RESULTS]:
        if not isinstance(item, Mapping):
            continue
        cmd_label = str(item.get("command") or item.get("qualified_name") or "unknown").strip()
        source = str(item.get("source") or "").strip()
        bot_label = str(item.get("bot") or ("ddtools-api" if source == "command_bus" else "Fleet"))
        summary = str(
            item.get("reason")
            or item.get("description")
            or item.get("category")
            or "No description available."
        ).strip()
        if len(summary) > 160:
            summary = summary[:157].rstrip() + "..."
        usage = str(item.get("usage") or cmd_label).strip()
        web_url = str(item.get("web_url") or catalog_url).strip()

        field_name = f"{cmd_label}  •  {bot_label}"[:256]
        field_val = (
            f"{summary}\n"
            f"**Usage:** `{usage[:180]}` • [Catalog]({web_url})"
        )[:1024]
        embed.add_field(name=field_name, value=field_val, inline=False)

    embed.set_footer(text=f"Holly Public • ddtools.com.br • {mode_label}"[:2048])
    return embed


def _format_buildings_summary(buildings: Mapping[str, Any]) -> str:
    """Format non-zero building counts into a compact multi-column list."""
    parts = [
        f"`{str(name).replace('_', ' ')}`: **{int(cnt)}**"
        for name, cnt in buildings.items()
        if isinstance(cnt, (int, float)) and int(cnt) > 0
    ]
    return " • ".join(parts) if parts else "None"


def build_city_generate_embed(data: Mapping[str, Any]) -> discord.Embed:
    """Render `city.build_generate` payload into a clean copyable Discord embed."""
    infra = _fmt_num(data.get("infra"), 0)
    land = _fmt_num(data.get("land"), 0)
    mode = str(data.get("mode") or "balanced").upper()
    mmr = str(data.get("mmr") or "0/0/0/0")
    slots = data.get("slots") or {}
    cats = slots.get("by_category") or {}
    metrics = data.get("metrics") or {}
    buildings = data.get("buildings") or {}
    import_json = str(data.get("import_json") or "").strip()
    eval_summary = str(data.get("evaluated_summary") or "").strip()
    if not eval_summary and data.get("evaluated_count"):
        eval_summary = f"Evaluated {int(data['evaluated_count']):,} valid builds"
    top_alts = list(data.get("top_alternatives") or [])

    desc_lines = [
        (
            f"Slots: **{int(slots.get('used') or 0)}/{int(slots.get('max') or 0)}** | "
            f"Land: `{land}` | Power: `{_fmt_num(metrics.get('power_capacity'))}` "
            f"({'OK' if metrics.get('powered') else 'LOW'})"
        )
    ]
    if eval_summary:
        desc_lines.append(f"**{eval_summary}** • Best overall shown below.")

    embed = discord.Embed(
        title=f"City Build Plan — {infra} Infra ({mode} • MMR {mmr})",
        description="\n".join(desc_lines),
        color=EMBED_COLOR_SUCCESS if metrics.get("powered") else EMBED_COLOR_WARNING,
    )
    embed.add_field(
        name="Slot Distribution",
        value=(
            f"Power: `{int(cats.get('power') or 0)}` | "
            f"Commerce: `{int(cats.get('commerce') or 0)}` | "
            f"Military: `{int(cats.get('military') or 0)}`\n"
            f"Civil: `{int(cats.get('civil') or 0)}` | "
            f"Production: `{int(cats.get('production') or 0)}` | "
            f"Unused: `{int(slots.get('unused') or 0)}`"
        ),
        inline=False,
    )
    net_inc = metrics.get("net_income_usd")
    net_cash = metrics.get("net_cash_income_usd")
    res_val = metrics.get("resource_net_value_usd")
    upkeep_note = (
        f" (incl. {data.get('military_upkeep_mode', 'peace')} mil upkeep)"
        if data.get("military_upkeep_included")
        else " (before mil upkeep)"
    )
    econ_lines = []
    if net_inc is not None:
        econ_lines.append(f"Net Income/Day: **{_fmt_usd(net_inc)}**{upkeep_note}")
    if net_cash is not None and res_val is not None:
        econ_lines.append(
            f"Net Cash: `{_fmt_usd(net_cash)}` | Resources: `{_fmt_usd(res_val)}`"
        )
    econ_lines.append(
        f"Commerce: `{_fmt_num(metrics.get('commerce_pct'), 1)}%` | "
        f"Pollution: `{_fmt_num(metrics.get('pollution'), 1)}` | "
        f"Crime: `{_fmt_num(metrics.get('crime_pct'), 2)}%` | "
        f"Disease: `{_fmt_num(metrics.get('disease_pct'), 2)}%`"
    )
    econ_lines.append(
        f"Build Cost: `{_fmt_usd(metrics.get('build_cost_usd'))}` | "
        f"Imp Upkeep/Day: `{_fmt_usd(metrics.get('daily_upkeep_usd'))}`"
    )
    embed.add_field(
        name="Estimated Net Income & Metrics",
        value="\n".join(econ_lines)[:1024],
        inline=False,
    )
    embed.add_field(
        name="Best Build Improvements",
        value=_format_buildings_summary(buildings)[:1024],
        inline=False,
    )
    if len(top_alts) > 1:
        alt_lines = []
        for alt in top_alts[:5]:
            rank = int(alt.get("rank") or 0)
            focus = str(alt.get("focus") or "Alternative")
            inc = _fmt_usd(alt.get("net_income_usd"))
            delta = float(alt.get("delta_vs_best_usd") or 0.0)
            delta_str = "best" if rank == 1 else f"{delta:+,.0f}/d"
            alt_lines.append(f"`#{rank}` **{focus}** — `{inc}/d` ({delta_str})")
        embed.add_field(
            name="Top Alternatives",
            value="\n".join(alt_lines)[:1024],
            inline=False,
        )
    if import_json:
        embed.add_field(
            name="P&W Bulk Import JSON",
            value=f"```json\n{import_json[:990]}\n```",
            inline=False,
        )
    embed.set_footer(text="Holly Public • ddtools.com.br • city.build_generate")
    return embed


def build_city_validate_embed(data: Mapping[str, Any]) -> discord.Embed:
    """Render `city.build_validate` payload into a clean validation Discord embed."""
    is_valid = bool(data.get("valid"))
    infra = _fmt_num(data.get("infra"), 0)
    slots = data.get("slots") or {}
    metrics = data.get("metrics") or {}
    errors = list(data.get("errors") or [])
    warnings = list(data.get("warnings") or [])

    status_label = "VALID" if is_valid else "INVALID"
    embed = discord.Embed(
        title=f"City Build Validation — {status_label} ({infra} Infra)",
        description=(
            f"Slots: **{int(slots.get('used') or 0)}/{int(slots.get('max') or 0)}** | "
            f"MMR: `{data.get('mmr', '0/0/0/0')}` | "
            f"Power: `{'OK' if metrics.get('powered') else 'INSUFFICIENT'}` "
            f"(`{_fmt_num(metrics.get('power_capacity'))}`)"
        ),
        color=EMBED_COLOR_SUCCESS if is_valid else EMBED_COLOR_ERROR,
    )
    embed.add_field(
        name="Estimated Metrics",
        value=(
            f"Commerce: `{_fmt_num(metrics.get('commerce_pct'), 1)}%` | "
            f"Pollution: `{_fmt_num(metrics.get('pollution'), 1)}`\n"
            f"Crime: `{_fmt_num(metrics.get('crime_pct'), 2)}%` | "
            f"Disease: `{_fmt_num(metrics.get('disease_pct'), 2)}%`\n"
            f"Build Cost: `{_fmt_usd(metrics.get('build_cost_usd'))}` | "
            f"Upkeep/Day: `{_fmt_usd(metrics.get('daily_upkeep_usd'))}`"
        ),
        inline=False,
    )
    if errors:
        err_text = "\n".join(f"• {str(item)}" for item in errors[:8])
        embed.add_field(name="Rule Violations", value=err_text[:1024], inline=False)
    if warnings:
        warn_text = "\n".join(f"• {str(item)}" for item in warnings[:8])
        embed.add_field(name="Warnings", value=warn_text[:1024], inline=False)
    if not errors and not warnings:
        embed.add_field(
            name="Audit Result",
            value="All slot limits, power, building caps, crime, and disease checks passed.",
            inline=False,
        )
    embed.set_footer(text="Holly Public • ddtools.com.br • city.build_validate")
    return embed


def build_city_presets_embed(data: Mapping[str, Any]) -> discord.Embed:
    """Render `city.build_presets` payload into a clean Discord embed."""
    presets = list(data.get("presets") or [])
    if len(presets) == 1 and isinstance(presets[0], Mapping):
        item = presets[0]
        metrics = item.get("metrics") or {}
        slots = item.get("slots") or {}
        import_json = str(item.get("import_json") or "").strip()
        embed = discord.Embed(
            title=f"City Build Preset — {item.get('title', item.get('name'))}",
            description=str(item.get("description") or ""),
            color=EMBED_COLOR_PRIMARY,
        )
        embed.add_field(
            name="Overview",
            value=(
                f"Target Infra: `{_fmt_num(item.get('target_infra'))}` | "
                f"MMR: `{item.get('mmr', '0/0/0/0')}` | "
                f"Slots: `{int(slots.get('used') or 0)}/{int(slots.get('max') or 0)}`\n"
                f"Commerce: `{_fmt_num(metrics.get('commerce_pct'), 1)}%` | "
                f"Crime: `{_fmt_num(metrics.get('crime_pct'), 2)}%` | "
                f"Disease: `{_fmt_num(metrics.get('disease_pct'), 2)}%`\n"
                f"Build Cost: `{_fmt_usd(metrics.get('build_cost_usd'))}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Improvements",
            value=_format_buildings_summary(item.get("buildings") or {})[:1024],
            inline=False,
        )
        if import_json:
            embed.add_field(
                name="P&W Bulk Import JSON",
                value=f"```json\n{import_json[:990]}\n```",
                inline=False,
            )
        embed.set_footer(text="Holly Public • ddtools.com.br • city.build_presets")
        return embed

    embed = discord.Embed(
        title="City Build Presets — Politics & War",
        description=(
            "Use `/holly build presets preset:<name>` for copyable Bulk Import JSON, "
            "or `/holly build generate` for custom infra."
        ),
        color=EMBED_COLOR_PRIMARY,
    )
    for item in presets[:6]:
        if not isinstance(item, Mapping):
            continue
        metrics = item.get("metrics") or {}
        slots = item.get("slots") or {}
        name = str(item.get("name") or "preset")
        title = str(item.get("title") or name)
        desc = str(item.get("description") or "")
        summary = _format_buildings_summary(item.get("buildings") or {})
        val = (
            f"{desc}\n"
            f"Infra: `{_fmt_num(item.get('target_infra'))}` | "
            f"MMR: `{item.get('mmr', '0/0/0/0')}` | "
            f"Slots: `{int(slots.get('used') or 0)}/{int(slots.get('max') or 0)}` | "
            f"Commerce: `{_fmt_num(metrics.get('commerce_pct'), 0)}%` | "
            f"Cost: `{_fmt_usd(metrics.get('build_cost_usd'))}`\n"
            f"{summary}"
        )
        embed.add_field(name=f"`{name}` — {title}"[:256], value=val[:1024], inline=False)
    embed.set_footer(text="Holly Public • ddtools.com.br • city.build_presets")
    return embed


def build_nuke_targets_embed(data: Mapping[str, Any]) -> discord.Embed:
    """Render `war.nuke_targets` payload into a concise tactical Discord embed."""
    sort_by = str(data.get("sort_by") or "nuke").upper()
    w_range = data.get("war_range") or {}
    targets = list(data.get("targets") or [])
    guiding = "Yes (+20%)" if data.get("has_guiding_satellite") else "No"

    embed = discord.Embed(
        title=f"Top {sort_by} Targets — Expected Infra Rebuild Damage",
        description=(
            f"War Range: `{_fmt_num(w_range.get('offensive_min'), 0)}` – "
            f"`{_fmt_num(w_range.get('offensive_max'), 0)}` | "
            f"Guiding Sat: `{guiding}` | Found: **{len(targets)}**"
        ),
        color=EMBED_COLOR_PRIMARY,
    )
    if not targets:
        embed.add_field(
            name="No Targets",
            value="No eligible targets matched the range and treaty filters.",
            inline=False,
        )
    else:
        lines = []
        for idx, t in enumerate(targets[:10], start=1):
            aa = f" [{t['alliance_acronym']}]" if t.get("alliance_acronym") else ""
            def_flags = []
            if t.get("has_vds"):
                def_flags.append("VDS")
            if t.get("has_iron_dome"):
                def_flags.append("ID")
            flag_str = f" ({'/'.join(def_flags)})" if def_flags else ""
            dmg_key = (
                "expected_missile_damage_usd"
                if sort_by == "MISSILE"
                else "expected_nuke_damage_usd"
            )
            lines.append(
                f"`#{idx}` **{t.get('nation_name')}**{aa} (`#{t.get('id')}`) — "
                f"**{_fmt_usd(t.get(dmg_key))}** | Max Infra `{_fmt_num(t.get('max_infra'), 0)}` "
                f"| `{t.get('num_cities')}c` | Def `{t.get('defensive_wars')}/3`{flag_str}"
            )
        embed.add_field(name="Ranked Targets", value="\n".join(lines)[:1024], inline=False)
    embed.set_footer(text="Holly Public • ddtools.com.br • war.nuke_targets")
    return embed


def build_ping_embed(
    ws_ms: float,
    api_ms: float,
    health: Mapping[str, Any],
) -> discord.Embed:
    """Render `/api/health` telemetry into Holly's status embed."""
    embed = discord.Embed(
        title="Holly // System Status",
        description="All read-only telemetry relays nominal.",
        color=EMBED_COLOR_SUCCESS,
    )
    embed.add_field(name="Discord WS", value=f"`{ws_ms:.1f} ms`", inline=True)
    embed.add_field(name="ddtools API", value=f"`{api_ms:.1f} ms`", inline=True)
    embed.add_field(
        name="Commands",
        value=f"`{int(health.get('registered_commands') or 0)}` read-only",
        inline=True,
    )
    embed.set_footer(text=f"Service: {health.get('service', 'ddtools-api')}")
    return embed


def build_range_embed(data: Mapping[str, Any]) -> discord.Embed:
    """Render `war.range` payload into Holly's war and spy range embed."""
    embed = discord.Embed(
        title=f"War & Spy Range — Score {_fmt_num(data.get('score'), 2)}",
        color=EMBED_COLOR_PRIMARY,
    )
    embed.add_field(
        name="Offensive (0.75x - 2.50x)",
        value=(
            f"`{_fmt_num(data.get('offensive_min'), 2)}` to "
            f"`{_fmt_num(data.get('offensive_max'), 2)}`"
        ),
        inline=False,
    )
    embed.add_field(
        name="Defensive (0.40x - 1.33x)",
        value=(
            f"`{_fmt_num(data.get('defensive_min'), 2)}` to "
            f"`{_fmt_num(data.get('defensive_max'), 2)}`"
        ),
        inline=False,
    )
    embed.add_field(
        name="Espionage (0.40x - 2.50x)",
        value=(
            f"`{_fmt_num(data.get('spy_min'), 2)}` to "
            f"`{_fmt_num(data.get('spy_max'), 2)}`"
        ),
        inline=False,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br")
    return embed


def build_market_embed(
    prices: Mapping[str, Any],
    resource: Optional[str] = None,
) -> Tuple[discord.Embed, bool]:
    """Render `market.prices` payload into an embed and flag unknown resources."""
    clean_res = (resource or "").strip().lower()
    if clean_res:
        entry = prices.get(clean_res)
        if not isinstance(entry, Mapping):
            valid = ", ".join(MARKET_DISPLAY_ORDER)
            return (
                _error_embed(
                    "Unknown Resource",
                    f"Resource `{clean_res}` not found. Valid options: `{valid}`.",
                ),
                True,
            )
        embed = discord.Embed(
            title=f"Orbis Market — {clean_res.upper()}",
            color=EMBED_COLOR_PRIMARY,
        )
        embed.add_field(name="Average", value=f"`{_fmt_usd(entry.get('avg'))}`", inline=True)
        embed.add_field(
            name="Best Buy",
            value=f"`{_fmt_usd(entry.get('best_buy'))}`",
            inline=True,
        )
        embed.add_field(
            name="Best Sell",
            value=f"`{_fmt_usd(entry.get('best_sell'))}`",
            inline=True,
        )
        embed.set_footer(text="Holly Public • ddtools.com.br")
        return embed, False

    lines: List[str] = []
    for key in MARKET_DISPLAY_ORDER:
        entry = prices.get(key)
        if not isinstance(entry, Mapping):
            continue
        lines.append(
            f"`{key.upper():<9}` Avg `{_fmt_usd(entry.get('avg'))}` | "
            f"Buy `{_fmt_usd(entry.get('best_buy'))}` | "
            f"Sell `{_fmt_usd(entry.get('best_sell'))}`"
        )
    embed = discord.Embed(
        title="Orbis Global Market Snapshot",
        description="\n".join(lines) or "No market quotes currently available.",
        color=EMBED_COLOR_PRIMARY,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br")
    return embed, False


def build_nation_embed(
    data: Mapping[str, Any],
    target: str,
) -> Tuple[discord.Embed, bool]:
    """Render `nation.profile` payload into an embed and flag missing nations."""
    if not data.get("found") or not isinstance(data.get("nation"), Mapping):
        return (
            _error_embed(
                "Nation Not Found",
                str(data.get("error") or f"Could not resolve nation `{target}`."),
            ),
            True,
        )

    nation = data["nation"]
    alliance = data.get("alliance") or {}
    war_range = data.get("war_range") or {}
    mmr = data.get("mmr_readiness") or {}
    nid = int(nation.get("id") or 0)
    nation_name = str(nation.get("nation_name") or f"Nation #{nid}")
    leader_name = str(nation.get("leader_name") or "Unknown")
    aa_name = str(alliance.get("name") or "Unaligned")
    aa_acr = str(alliance.get("acronym") or "").strip()
    aa_display = f"{aa_name} [{aa_acr}]" if aa_acr else aa_name

    embed = discord.Embed(
        title=f"{nation_name} (#{nid})",
        url=f"https://politicsandwar.com/nation/id={nid}",
        description=f"Leader: **{leader_name}** | Alliance: **{aa_display}**",
        color=EMBED_COLOR_PRIMARY,
    )
    embed.add_field(
        name="Core Stats",
        value=(
            f"Score: `{_fmt_num(nation.get('score'), 2)}`\n"
            f"Cities: `{_fmt_num(nation.get('num_cities'))}`\n"
            f"Color: `{nation.get('color') or 'N/A'}`"
        ),
        inline=True,
    )
    embed.add_field(
        name="Military Standing",
        value=(
            f"Soldiers: `{_fmt_num(nation.get('soldiers'))}`\n"
            f"Tanks: `{_fmt_num(nation.get('tanks'))}`\n"
            f"Aircraft: `{_fmt_num(nation.get('aircraft'))}` | "
            f"Ships: `{_fmt_num(nation.get('ships'))}`"
        ),
        inline=True,
    )
    embed.add_field(
        name="War Range & MMR",
        value=(
            f"Off: `{_fmt_num(war_range.get('offensive_min'), 1)}` - "
            f"`{_fmt_num(war_range.get('offensive_max'), 1)}`\n"
            f"MMR: `{mmr.get('mmr_string', 'N/A')}` "
            f"(Readiness `{_fmt_num(mmr.get('overall_readiness_pct'), 1)}%`)"
        ),
        inline=False,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br")
    return embed, False


def is_public_bus_command(
    command_name: str,
    spec: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Return True only if `command_name` belongs to an allowed public domain."""
    clean = str(command_name or "").strip().lower()
    if not clean or "." not in clean:
        return False
    domain = clean.split(".", 1)[0]
    if domain in BLOCKED_DOMAINS or domain not in PUBLIC_ALLOWED_DOMAINS:
        return False
    if spec is not None and spec.get("public") is False:
        return False
    return True


def _coerce_cli_scalar(raw: str) -> Any:
    """Coerce a CLI argument token into bool, int, float, or string."""
    text = raw.strip()
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    if text and text[0] in ("{", "["):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    cleaned_num = text.replace(",", "")
    if re.fullmatch(r"-?\d+", cleaned_num):
        try:
            return int(cleaned_num)
        except ValueError:
            return text
    if re.fullmatch(r"-?\d+\.\d+", cleaned_num):
        try:
            return float(cleaned_num)
        except ValueError:
            return text
    return text


def parse_generic_command_args(
    args_text: str,
) -> Tuple[List[Any], Dict[str, Any], Optional[str]]:
    """
    Parse free-form command arguments into `(positional_args, kwargs_dict, error)`.

    Supports:
    - Raw JSON object payloads (e.g. `{"start_infra": 1000, "target_infra": 2000}`)
    - Mixed positional and `key=value` tokens with optional shell-style quotes.
    """
    raw = str(args_text or "").strip()
    if not raw:
        return [], {}, None
    if len(raw) > MAX_GENERIC_ARGS_LEN:
        return [], {}, f"Arguments exceed maximum length of {MAX_GENERIC_ARGS_LEN} characters."

    if raw.strip() and len(raw) > MAX_BUILD_VALIDATE_LEN:
        return None, f"Payload exceeds maximum length of {MAX_BUILD_VALIDATE_LEN} characters."
    fenced = _CODE_FENCE_RE.search(raw)
    if fenced:
        raw = fenced.group(1).strip()

    if raw.startswith("{") and raw.endswith("}"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return [], {}, f"Invalid JSON arguments: `{exc.msg}`."
        if not isinstance(parsed, Mapping):
            return [], {}, "JSON arguments must be an object (`{...}`)."
        return [], dict(parsed), None

    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()

    pos_args: List[Any] = []
    kw_args: Dict[str, Any] = {}
    for tok in tokens:
        if "=" in tok:
            key_raw, val_raw = tok.split("=", 1)
            key = key_raw.strip().lower()
            if key and re.fullmatch(r"[a-z][a-z0-9_]*", key):
                kw_args[key] = _coerce_cli_scalar(val_raw)
                continue
        pos_args.append(_coerce_cli_scalar(tok))
    return pos_args, kw_args, None


def sanitize_public_payload(obj: Any) -> Any:
    """Recursively strip any sensitive keys before rendering public Discord embeds."""
    if isinstance(obj, Mapping):
        clean: Dict[str, Any] = {}
        for k, v in obj.items():
            key_low = str(k).strip().lower()
            if key_low in SENSITIVE_OUTPUT_KEYS:
                continue
            clean[str(k)] = sanitize_public_payload(v)
        return clean
    if isinstance(obj, (list, tuple)):
        return [sanitize_public_payload(item) for item in obj]
    return obj


def _format_scalar_value(value: Any) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if abs(value) >= 1000.0 or value.is_integer():
            return f"{value:,.2f}" if not value.is_integer() else f"{int(value):,}"
        return f"{value:.2f}"
    text = str(value).strip()
    return text if len(text) <= 80 else text[:77] + "..."


def _summarize_list_items(items: Sequence[Any], *, max_items: int = 8) -> str:
    lines: List[str] = []
    for idx, item in enumerate(items[:max_items], start=1):
        if isinstance(item, Mapping):
            parts = []
            for k, v in list(item.items())[:5]:
                if isinstance(v, (Mapping, list, tuple)):
                    continue
                parts.append(f"{str(k).replace('_', ' ')}: `{_format_scalar_value(v)}`")
            lines.append(f"**{idx}.** " + " • ".join(parts))
        else:
            lines.append(f"• `{_format_scalar_value(item)}`")
    if len(items) > max_items:
        lines.append(f"*...and {len(items) - max_items} more item(s)*")
    return "\n".join(lines)[:1024] or "Empty"


def _summarize_mapping_block(mapping: Mapping[str, Any], *, max_keys: int = 12) -> str:
    lines: List[str] = []
    for k, v in list(mapping.items())[:max_keys]:
        label = str(k).replace("_", " ").title()
        if isinstance(v, Mapping):
            sub_parts = [
                f"{sk}: `{_format_scalar_value(sv)}`"
                for sk, sv in list(v.items())[:4]
                if not isinstance(sv, (Mapping, list, tuple))
            ]
            if sub_parts:
                lines.append(f"**{label}:** " + " | ".join(sub_parts))
        elif isinstance(v, (list, tuple)):
            lines.append(f"**{label}:** `{len(v)}` item(s)")
        else:
            lines.append(f"**{label}:** `{_format_scalar_value(v)}`")
    return "\n".join(lines)[:1024] or "N/A"


def build_generic_command_embed(
    command_name: str,
    data: Any,
) -> discord.Embed:
    """Render any public `command_bus` response into a readable Discord embed."""
    safe = sanitize_public_payload(data)

    if command_name == "war.range" and isinstance(safe, Mapping):
        return build_range_embed(safe)
    if command_name == "market.prices" and isinstance(safe, Mapping):
        embed, _ = build_market_embed(safe)
        return embed
    if command_name == "city.build_generate" and isinstance(safe, Mapping):
        return build_city_generate_embed(safe)
    if command_name == "city.build_validate" and isinstance(safe, Mapping):
        return build_city_validate_embed(safe)
    if command_name == "city.build_presets" and isinstance(safe, Mapping):
        return build_city_presets_embed(safe)
    if command_name == "war.nuke_targets" and isinstance(safe, Mapping):
        return build_nuke_targets_embed(safe)

    if isinstance(safe, Mapping) and safe.get("found") is False:
        return _error_embed(
            f"{command_name} — Not Found",
            str(safe.get("error") or "No matching record was found."),
        )

    embed = discord.Embed(
        title=f"Holly // `{command_name}`"[:256],
        color=EMBED_COLOR_PRIMARY,
    )

    if isinstance(safe, Mapping):
        scalar_lines: List[str] = []
        complex_entries: List[Tuple[str, Any]] = []
        for k, v in safe.items():
            if k == "found":
                continue
            if isinstance(v, (Mapping, list, tuple)):
                complex_entries.append((str(k), v))
            else:
                label = str(k).replace("_", " ").title()
                scalar_lines.append(f"**{label}:** `{_format_scalar_value(v)}`")

        if scalar_lines:
            embed.description = "\n".join(scalar_lines[:16])[:4096]

        for key, val in complex_entries[:8]:
            field_title = key.replace("_", " ").title()[:256]
            if isinstance(val, Mapping):
                embed.add_field(
                    name=field_title,
                    value=_summarize_mapping_block(val),
                    inline=False,
                )
            elif isinstance(val, (list, tuple)):
                embed.add_field(
                    name=f"{field_title} ({len(val)})"[:256],
                    value=_summarize_list_items(val),
                    inline=False,
                )
        if not embed.description and not embed.fields:
            embed.description = "Command executed with empty result."
    elif isinstance(safe, (list, tuple)):
        embed.description = _summarize_list_items(safe, max_items=12)
    else:
        embed.description = f"Result: `{_format_scalar_value(safe)}`"

    embed.set_footer(text=f"Holly Public • ddtools.com.br • {command_name}"[:2048])
    return embed


def build_public_commands_list_embed(
    specs: Mapping[str, Mapping[str, Any]],
    *,
    prefix: Optional[str] = None,
) -> discord.Embed:
    """Render a grouped summary of executable public `command_bus` commands."""
    clean_prefix = (prefix or "").strip().lower()
    grouped: Dict[str, List[str]] = {}
    for name in sorted(specs):
        if clean_prefix and not name.startswith(clean_prefix):
            continue
        domain = name.split(".", 1)[0]
        grouped.setdefault(domain, []).append(name)

    total = sum(len(v) for v in grouped.values())
    embed = discord.Embed(
        title=f"Holly Public Executable Commands ({total})",
        description=(
            "Run any command via `/holly run <command> [args]` or "
            "`@Holly !<command> [args]`."
        ),
        color=EMBED_COLOR_PRIMARY,
    )
    for domain in sorted(grouped):
        cmds = grouped[domain]
        val = ", ".join(f"`{c}`" for c in cmds)[:1024]
        embed.add_field(
            name=f"{domain.upper()} ({len(cmds)})",
            value=val,
            inline=False,
        )
    if not grouped:
        embed.description = f"No public commands matched prefix `{clean_prefix}`."
    embed.set_footer(text="Holly Public • ddtools.com.br • Read-Only Command Bus")
    return embed


def build_city_usage_embed() -> discord.Embed:
    """Render concise usage examples for the `build` command group."""
    embed = discord.Embed(
        title="City Build Commands — Usage",
        description=(
            "Use `/holly build ...` or mention Holly with `!build` / `/build`:\n"
            "• `@Holly !build presets [preset]`\n"
            "• `@Holly !build generate [infra] [war|econ|balanced] [mmr] [land]`\n"
            "• `@Holly /build validate <json> [infra] [land]`"
        ),
        color=EMBED_COLOR_PRIMARY,
    )
    embed.set_footer(text="Holly Public • ddtools.com.br • city.build")
    return embed


class HollyPublicBot(commands.Bot):
    """Standalone public Discord bot backed exclusively by ddtools.com.br."""

    def __init__(
        self,
        config: HollyConfig,
        *,
        enable_message_content: bool = False,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = bool(enable_message_content)
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.config: HollyConfig = config
        self.api: DDToolsApiClient = DDToolsApiClient(config)
        self.sarcasm: HollySarcasmTracker = HollySarcasmTracker(
            random_chance=config.easter_egg_chance,
            cooldown_seconds=config.easter_egg_cooldown_seconds,
        )
        self._prefix_cooldowns: Dict[Tuple[int, int], float] = {}
        self._public_cmds_cache: Dict[str, Dict[str, Any]] = {}
        self._public_cmds_loaded_at: float = 0.0

    async def get_public_command_specs(
        self,
        *,
        force_refresh: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch and cache permitted public `command_bus` metadata from ddtools API."""
        now = time.monotonic()
        if (
            not force_refresh
            and self._public_cmds_cache
            and (now - self._public_cmds_loaded_at) < COMMAND_CATALOG_CACHE_TTL
        ):
            return self._public_cmds_cache
        try:
            items = await self.api.list_commands(public_only=True)
        except ApiClientError as exc:
            logger.warning("Failed to refresh public command catalog: %s", exc)
            return self._public_cmds_cache

        filtered: Dict[str, Dict[str, Any]] = {}
        for item in items:
            name = str(item.get("name") or "").strip().lower()
            if is_public_bus_command(name, item):
                filtered[name] = dict(item)
        self._public_cmds_cache = filtered
        self._public_cmds_loaded_at = now
        return filtered

    async def run_bus_command(
        self,
        user_id: int,
        channel_id: int,
        command_name: str,
        args_text: str = "",
    ) -> Tuple[discord.Embed, bool]:
        """
        Execute a permitted public `command_bus` command via ddtools API.

        Returns `(embed, fell_back_to_search)`. Blocked, internal, or unknown
        commands automatically fall back to `POST /api/commands/search`.
        """
        clean_cmd = str(command_name or "").strip().lower().lstrip("/!")
        if clean_cmd in MENTION_COMMAND_ALIASES:
            clean_cmd = MENTION_COMMAND_ALIASES[clean_cmd]

        specs = await self.get_public_command_specs()
        spec = specs.get(clean_cmd)
        if spec is None or not is_public_bus_command(clean_cmd, spec):
            search_q = f"{clean_cmd} {args_text}".strip()[:200] or clean_cmd
            embed = await self.run_find(user_id, channel_id, search_q)
            return embed, True

        pos_args, kw_args, parse_err = parse_generic_command_args(args_text)
        if parse_err:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Invalid Command Arguments", parse_err), False

        if (
            clean_cmd == "war.coalition_tiering"
            and pos_args
            and "alliances" not in kw_args
        ):
            kw_args["alliances"] = pos_args
            pos_args = []

        try:
            res = await self.api.execute_command(
                clean_cmd,
                args=pos_args,
                kwargs=kw_args,
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            params = spec.get("parameters") or []
            hint = f"\nParameters: `{', '.join(params)}`" if params else ""
            return _error_embed(f"Command Error — {clean_cmd}", f"{exc}{hint}"), False

        return build_generic_command_embed(clean_cmd, res.get("data")), False

    async def setup_hook(self) -> None:
        await self.api.start()
        self.tree.clear_commands(guild=None)
        self.tree.add_command(build_holly_group(self))

        local_paths = format_tree_commands(self.tree)
        logger.info(
            "Registered %d local slash command(s): %s",
            len(local_paths),
            ", ".join(local_paths) or "(none)",
        )

        synced = await self.tree.sync()
        global_paths = format_synced_commands(synced)
        logger.info(
            "Synced %d global top-level command(s) (%d leaf): %s",
            len(synced),
            len(global_paths),
            ", ".join(global_paths) or "(none)",
        )

        if self.config.sync_guild_id is not None:
            guild_obj = discord.Object(id=self.config.sync_guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            guild_synced = await self.tree.sync(guild=guild_obj)
            guild_paths = format_synced_commands(guild_synced)
            logger.info(
                "Synced %d guild top-level command(s) to test guild (%d leaf): %s",
                len(guild_synced),
                len(guild_paths),
                ", ".join(guild_paths) or "(none)",
            )

    async def on_ready(self) -> None:
        user_label = str(self.user) if self.user else "Holly"
        logger.info(
            "Holly Public online as %s (API: %s, message_content=%s).",
            user_label,
            self.config.api_base_url,
            self.intents.message_content,
        )

    async def run_ping(self, user_id: int, channel_id: int) -> discord.Embed:
        """Execute `/api/health` and render the status embed."""
        try:
            health, api_ms = await self.api.get_health()
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("API Health Check Failed", str(exc))
        ws_ms = round(self.latency * 1000.0, 1)
        return build_ping_embed(ws_ms, api_ms, health)

    async def run_range(
        self,
        user_id: int,
        channel_id: int,
        score: float,
    ) -> discord.Embed:
        """Execute `war.range` and render the war/spy range embed."""
        if not math.isfinite(score) or score < 0 or score > MAX_SCORE_INPUT:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed(
                "Invalid Score",
                f"Score must be between `0` and `{int(MAX_SCORE_INPUT):,}`.",
            )
        try:
            res = await self.api.execute_command(
                "war.range",
                kwargs={"score": score},
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("War Range Error", str(exc))
        return build_range_embed(res.get("data") or {})

    async def run_market(
        self,
        user_id: int,
        channel_id: int,
        resource: Optional[str] = None,
    ) -> discord.Embed:
        """Execute `market.prices` and render the market embed."""
        try:
            res = await self.api.execute_command(
                "market.prices",
                kwargs={},
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Market Query Failed", str(exc))
        embed, is_err = build_market_embed(res.get("data") or {}, resource=resource)
        if is_err:
            self.sarcasm.record_error(user_id, channel_id)
        return embed

    async def run_nation(
        self,
        user_id: int,
        channel_id: int,
        query: Optional[str] = None,
    ) -> discord.Embed:
        """Execute strictly public `nation.extended` and render the nation embed."""
        target = (query or "").strip()
        if not target:
            try:
                defs = await self.api.get_defaults(user_id=user_id)
                saved_nid = (defs.get("defaults") or {}).get("default_nation_id")
                target = str(saved_nid) if saved_nid else str(self.config.public_nation_id)
            except ApiClientError:
                target = str(self.config.public_nation_id)
        try:
            res = await self.api.execute_command(
                "nation.extended",
                kwargs={"nation_identifier": target},
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Nation Lookup Failed", str(exc))
        embed, is_err = build_nation_embed(res.get("data") or {}, target)
        if is_err:
            self.sarcasm.record_error(user_id, channel_id)
        return embed

    async def run_defaults_show(self, user_id: int, channel_id: int) -> discord.Embed:
        """Fetch and display saved defaults for `user_id`."""
        try:
            payload = await self.api.get_defaults(user_id=user_id)
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Defaults Lookup Failed", str(exc))
        return build_defaults_embed("Holly // Saved Defaults", payload)

    async def run_defaults_set(
        self,
        user_id: int,
        channel_id: int,
        *,
        nation_id: Optional[int] = None,
        alliance_id: Optional[int] = None,
        mmr: Optional[str] = None,
        infra: Optional[int] = None,
    ) -> discord.Embed:
        """Save one or more default arguments for `user_id`."""
        updates: Dict[str, Any] = {}
        if nation_id is not None:
            updates["default_nation_id"] = int(nation_id)
        if alliance_id is not None:
            updates["default_alliance_id"] = int(alliance_id)
        if mmr is not None and mmr.strip():
            updates["default_mmr"] = mmr.strip()
        if infra is not None:
            updates["default_infra"] = float(infra)
        if not updates:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed(
                "Invalid Defaults",
                "Provide at least one field (`nation_id`, `alliance_id`, `mmr`, or `infra`).",
            )
        try:
            payload = await self.api.set_defaults(user_id=user_id, updates=updates)
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Defaults Save Failed", str(exc))
        return build_defaults_embed("Holly // Defaults Updated", payload)

    async def run_defaults_clear(
        self,
        user_id: int,
        channel_id: int,
        *,
        field: Optional[str] = None,
    ) -> discord.Embed:
        """Clear one field or all saved defaults for `user_id`."""
        try:
            payload = await self.api.clear_defaults(user_id=user_id, field=field)
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Defaults Clear Failed", str(exc))
        return build_defaults_embed("Holly // Defaults Cleared", payload)

    async def run_find(
        self,
        user_id: int,
        channel_id: int,
        query: str,
    ) -> discord.Embed:
        """Execute `/api/commands/search` and render the search embed."""
        try:
            payload = await self.api.search_commands(query, limit=MAX_SEARCH_RESULTS)
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("Command Search Failed", str(exc))
        return build_search_embed(query, payload, base_url=self.config.api_base_url)

    async def run_build_generate(
        self,
        user_id: int,
        channel_id: int,
        *,
        infra: Optional[int] = None,
        mode: str = "balanced",
        mmr: Optional[str] = None,
        land: Optional[int] = None,
    ) -> discord.Embed:
        """Execute `city.build_generate` and render the build plan embed."""
        kwargs: Dict[str, Any] = {"mode": mode}
        if infra is not None:
            kwargs["infra"] = infra
        if land is not None:
            kwargs["land"] = land
        if mmr is not None:
            kwargs["mmr"] = mmr
        try:
            res = await self.api.execute_command(
                "city.build_generate",
                kwargs=kwargs,
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("City Build Generator Failed", str(exc))
        return build_city_generate_embed(res.get("data") or {})

    async def run_build_validate(
        self,
        user_id: int,
        channel_id: int,
        *,
        buildings_json: str,
        infra: Optional[int] = None,
        land: Optional[int] = None,
    ) -> discord.Embed:
        """Execute `city.build_validate` and render the validation embed."""
        kwargs: Dict[str, Any] = {"buildings": buildings_json}
        if infra is not None:
            kwargs["infra"] = infra
        if land is not None:
            kwargs["land"] = land
        try:
            res = await self.api.execute_command(
                "city.build_validate",
                kwargs=kwargs,
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("City Build Validation Failed", str(exc))
        return build_city_validate_embed(res.get("data") or {})

    async def run_build_presets(
        self,
        user_id: int,
        channel_id: int,
        *,
        preset: Optional[str] = None,
    ) -> discord.Embed:
        """Execute `city.build_presets` and render the presets embed."""
        kwargs: Dict[str, Any] = {"preset": preset} if preset else {}
        try:
            res = await self.api.execute_command(
                "city.build_presets",
                kwargs=kwargs,
                user_id=user_id,
            )
        except ApiClientError as exc:
            self.sarcasm.record_error(user_id, channel_id)
            return _error_embed("City Build Presets Failed", str(exc))
        return build_city_presets_embed(res.get("data") or {})

    def _allow_prefix_search(self, user_id: int, channel_id: int) -> bool:
        now = time.monotonic()
        key = (int(user_id), int(channel_id))
        last = self._prefix_cooldowns.get(key, 0.0)
        if (now - last) < PREFIX_SEARCH_COOLDOWN_SECONDS:
            return False
        self._prefix_cooldowns[key] = now
        if len(self._prefix_cooldowns) > MAX_STATE_ENTRIES:
            cutoff = now - 60.0
            self._prefix_cooldowns = {
                k: ts for k, ts in self._prefix_cooldowns.items() if ts >= cutoff
            }
        return True

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.mention_everyone:
            return

        bot_user = self.user
        if bot_user is not None:
            direct_mention = (
                bot_user.mentioned_in(message)
                and any(u.id == bot_user.id for u in message.mentions)
            )
            parsed = parse_bot_mention(
                message.content,
                bot_user.id,
                directly_mentioned=direct_mention,
            )
            if parsed is not None:
                if not self._allow_prefix_search(message.author.id, message.channel.id):
                    return
                if parsed.mode == "empty":
                    await self._handle_empty_mention(message)
                elif parsed.mode == "command":
                    await self._handle_mention_command(message, parsed)
                else:
                    await self._handle_prefix_search(
                        message,
                        parsed.raw_query,
                        trigger_sig=f"@holly {parsed.raw_query}",
                    )
                return

        query = parse_question_query(message.content)
        if query is not None:
            if not self._allow_prefix_search(message.author.id, message.channel.id):
                return
            await self._handle_prefix_search(message, query, trigger_sig=f"?{query}")
            return

        await self.process_commands(message)

    async def _handle_empty_mention(self, message: discord.Message) -> None:
        quip = random.choice(HOLLY_QUIPS["empty_mention"])
        view = build_catalog_link_view(self.config.api_base_url, "")
        try:
            await message.reply(content=quip, view=view, mention_author=False)
        except discord.HTTPException as exc:
            logger.warning("Failed to send empty mention reply: %s", type(exc).__name__)

    async def _deliver_message_embed(
        self,
        message: discord.Message,
        *,
        quip: Optional[str],
        work: Callable[[], Awaitable[discord.Embed]],
        view: Optional[discord.ui.View] = None,
    ) -> None:
        """Send a reply embed in `on_message`, with optional Holly quip transition."""
        edit_kwargs: Dict[str, Any] = {"view": view} if view is not None else {}
        reply_kwargs: Dict[str, Any] = {"view": view} if view is not None else {}
        try:
            if quip:
                sent = await message.reply(content=quip, mention_author=False)
                delay_s = random.uniform(*HOLLY_DELAY_RANGE)
                started = time.monotonic()
                embed = await work()
                remaining = delay_s - (time.monotonic() - started)
                if remaining > 0.0:
                    await asyncio.sleep(remaining)
                await sent.edit(content=None, embed=embed, **edit_kwargs)
            else:
                async with message.channel.typing():
                    embed = await work()
                await message.reply(embed=embed, mention_author=False, **reply_kwargs)
        except discord.HTTPException as exc:
            logger.warning("Failed to send message reply: %s", type(exc).__name__)

    async def _handle_prefix_search(
        self,
        message: discord.Message,
        query: str,
        *,
        trigger_sig: Optional[str] = None,
    ) -> None:
        channel_id = message.channel.id
        sig = trigger_sig or f"?{query}"
        quip = self.sarcasm.pick_quip(message.author.id, channel_id, sig)
        view = build_catalog_link_view(self.config.api_base_url, query)
        await self._deliver_message_embed(
            message,
            quip=quip,
            work=lambda: self.run_find(message.author.id, channel_id, query),
            view=view,
        )

    async def _handle_mention_command(
        self,
        message: discord.Message,
        parsed: ParsedMention,
    ) -> None:
        """Execute `@Holly /...` or `@Holly !...` directly, or fall back to search."""
        user_id = message.author.id
        channel_id = message.channel.id
        cmd = parsed.command
        args_text = parsed.args_text

        if cmd == "ping":
            quip = self.sarcasm.pick_quip(user_id, channel_id, "holly ping")
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_ping(user_id, channel_id),
            )
            return

        if cmd == "range":
            raw_tok = args_text.split()[0] if args_text.split() else ""
            if raw_tok.lower().startswith("score="):
                raw_tok = raw_tok.split("=", 1)[1]
            score = _parse_float_token(raw_tok)
            if score is None or not math.isfinite(score) or score < 0 or score > MAX_SCORE_INPUT:
                err_quip = self.sarcasm.record_error(user_id, channel_id)
                err_embed = _error_embed(
                    "Invalid Score",
                    "Provide a score between `0` and `10,000,000` (e.g. `@Holly !range 2000`).",
                )
                await self._deliver_message_embed(
                    message,
                    quip=err_quip,
                    work=lambda: _async_embed(err_embed),
                )
                return
            quip = self.sarcasm.pick_quip(user_id, channel_id, f"holly range {score}")
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_range(user_id, channel_id, score),
            )
            return

        if cmd == "market":
            resolved_cmd, resolved_args = await self._resolve_mention_bus_command(
                cmd,
                args_text,
            )
            if resolved_cmd is not None and resolved_cmd != "market.prices":
                await self._dispatch_mention_bus_or_search(
                    message,
                    resolved_cmd,
                    resolved_args,
                    parsed.raw_query or cmd,
                    parsed.prefix,
                )
                return
            raw_tok = args_text.split()[0] if args_text.split() else ""
            if raw_tok.lower().startswith("resource="):
                raw_tok = raw_tok.split("=", 1)[1]
            clean_res = raw_tok.strip().lower() or None
            quip = self.sarcasm.pick_quip(
                user_id,
                channel_id,
                f"holly market {clean_res or ''}",
            )
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_market(user_id, channel_id, resource=clean_res),
            )
            return

        if cmd == "nation":
            resolved_cmd, resolved_args = await self._resolve_mention_bus_command(
                cmd,
                args_text,
            )
            if resolved_cmd is not None and resolved_cmd != "nation.extended":
                await self._dispatch_mention_bus_or_search(
                    message,
                    resolved_cmd,
                    resolved_args,
                    parsed.raw_query or cmd,
                    parsed.prefix,
                )
                return
            target_raw = args_text.strip()
            if target_raw.lower().startswith("query="):
                target_raw = target_raw.split("=", 1)[1].strip()
            quip = self.sarcasm.pick_quip(
                user_id,
                channel_id,
                f"holly nation {target_raw or 'default'}",
            )
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_nation(user_id, channel_id, query=target_raw or None),
            )
            return

        if cmd == "defaults":
            await self._handle_mention_defaults(message, args_text)
            return

        if cmd == "find":
            clean_query = args_text.strip()
            if clean_query.lower().startswith("query="):
                clean_query = clean_query.split("=", 1)[1].strip()
            clean_query = clean_query[:200]
            if len(_ALNUM_CHAR_RE.findall(clean_query)) < 2:
                err_quip = self.sarcasm.record_error(user_id, channel_id)
                err_embed = _error_embed(
                    "Invalid Query",
                    "Please provide at least two letters or numbers (e.g. `@Holly !find steel`).",
                )
                await self._deliver_message_embed(
                    message,
                    quip=err_quip,
                    work=lambda: _async_embed(err_embed),
                )
                return
            await self._handle_prefix_search(
                message,
                clean_query,
                trigger_sig=f"holly find {clean_query}",
            )
            return

        if cmd == "build":
            await self._handle_mention_build(message, parsed)
            return

        if cmd in ("commands", "cmds", "help"):
            specs = await self.get_public_command_specs()
            prefix_filter = args_text.split()[0] if args_text.split() else None
            embed = build_public_commands_list_embed(specs, prefix=prefix_filter)
            await self._deliver_message_embed(
                message,
                quip=None,
                work=lambda: _async_embed(embed),
            )
            return

        if cmd == "run":
            run_parts = args_text.split(None, 1)
            if not run_parts:
                specs = await self.get_public_command_specs()
                embed = build_public_commands_list_embed(specs)
                await self._deliver_message_embed(
                    message,
                    quip=None,
                    work=lambda: _async_embed(embed),
                )
                return
            target_cmd = run_parts[0].strip().lower()
            target_args = run_parts[1].strip() if len(run_parts) > 1 else ""
            await self._dispatch_mention_bus_or_search(
                message,
                target_cmd,
                target_args,
                parsed.raw_query or f"{target_cmd} {target_args}".strip(),
                parsed.prefix,
            )
            return

        resolved_cmd, resolved_args = await self._resolve_mention_bus_command(
            cmd,
            args_text,
        )
        if resolved_cmd is not None:
            await self._dispatch_mention_bus_or_search(
                message,
                resolved_cmd,
                resolved_args,
                parsed.raw_query or cmd,
                parsed.prefix,
            )
            return

        fallback_query = parsed.raw_query or cmd
        await self._handle_prefix_search(
            message,
            fallback_query,
            trigger_sig=f"@holly {parsed.prefix}{fallback_query}",
        )

    async def _resolve_mention_bus_command(
        self,
        cmd: str,
        args_text: str,
    ) -> Tuple[Optional[str], str]:
        """Resolve direct dotted, aliased, or `domain subcommand` mention syntax."""
        clean_cmd = cmd.strip().lower()
        specs = await self.get_public_command_specs()

        if clean_cmd in specs and is_public_bus_command(clean_cmd, specs[clean_cmd]):
            return clean_cmd, args_text

        if clean_cmd in MENTION_COMMAND_ALIASES:
            mapped = MENTION_COMMAND_ALIASES[clean_cmd]
            if mapped in specs and is_public_bus_command(mapped, specs[mapped]):
                return mapped, args_text

        parts = args_text.split(None, 1)
        if parts:
            candidate = f"{clean_cmd}.{parts[0].strip().lower()}"
            if candidate in specs and is_public_bus_command(candidate, specs[candidate]):
                rest = parts[1].strip() if len(parts) > 1 else ""
                return candidate, rest

        return None, args_text

    async def _dispatch_mention_bus_or_search(
        self,
        message: discord.Message,
        command_name: str,
        args_text: str,
        fallback_query: str,
        prefix: str,
    ) -> None:
        """Execute a public `command_bus` command or fall back to search."""
        user_id = message.author.id
        channel_id = message.channel.id
        specs = await self.get_public_command_specs()
        clean_cmd = command_name.strip().lower().lstrip("/!")
        if clean_cmd in MENTION_COMMAND_ALIASES:
            clean_cmd = MENTION_COMMAND_ALIASES[clean_cmd]

        spec = specs.get(clean_cmd)
        if spec is None or not is_public_bus_command(clean_cmd, spec):
            await self._handle_prefix_search(
                message,
                fallback_query,
                trigger_sig=f"@holly {prefix}{fallback_query}",
            )
            return

        quip = self.sarcasm.pick_quip(
            user_id,
            channel_id,
            f"holly run {clean_cmd} {args_text[:60]}",
        )

        async def _work() -> discord.Embed:
            embed, _ = await self.run_bus_command(
                user_id,
                channel_id,
                clean_cmd,
                args_text,
            )
            return embed

        await self._deliver_message_embed(message, quip=quip, work=_work)

    async def _handle_mention_defaults(
        self,
        message: discord.Message,
        args_text: str,
    ) -> None:
        """Dispatch `@Holly !defaults [show|set|clear] ...`."""
        user_id = message.author.id
        channel_id = message.channel.id
        parts = args_text.strip().split(None, 1)
        sub = parts[0].lower() if parts else "show"
        rest = parts[1].strip() if len(parts) > 1 else ""

        if sub in ("show", "get"):
            await self._deliver_message_embed(
                message,
                quip=None,
                work=lambda: self.run_defaults_show(user_id, channel_id),
            )
            return

        if sub == "clear":
            field_arg = rest.split()[0].lower() if rest.split() else None
            await self._deliver_message_embed(
                message,
                quip=None,
                work=lambda: self.run_defaults_clear(user_id, channel_id, field=field_arg),
            )
            return

        if sub == "set":
            _, kw, parse_err = parse_generic_command_args(rest)
            if parse_err:
                await self._deliver_message_embed(
                    message,
                    quip=None,
                    work=lambda: _async_embed(_error_embed("Invalid Defaults", parse_err)),
                )
                return
            nid = kw.get("nation_id") or kw.get("default_nation_id") or kw.get("nation")
            aid = kw.get("alliance_id") or kw.get("default_alliance_id") or kw.get("alliance")
            mmr = kw.get("mmr") or kw.get("default_mmr")
            infra = kw.get("infra") or kw.get("default_infra")
            await self._deliver_message_embed(
                message,
                quip=None,
                work=lambda: self.run_defaults_set(
                    user_id,
                    channel_id,
                    nation_id=int(nid) if nid is not None else None,
                    alliance_id=int(aid) if aid is not None else None,
                    mmr=str(mmr) if mmr is not None else None,
                    infra=int(infra) if infra is not None else None,
                ),
            )
            return

        usage = _error_embed(
            "Defaults Usage",
            "Use `@Holly !defaults show`, `@Holly !defaults set nation_id=731783 mmr=5/5/5/3 "
            "infra=2000`, or `@Holly !defaults clear`.",
        )
        await self._deliver_message_embed(
            message,
            quip=None,
            work=lambda: _async_embed(usage),
        )

    async def _handle_mention_build(
        self,
        message: discord.Message,
        parsed: ParsedMention,
    ) -> None:
        """Dispatch `@Holly !build ...` / `@Holly /build ...` subcommands."""
        user_id = message.author.id
        channel_id = message.channel.id
        sub = parsed.subcommand
        args_text = parsed.args_text

        if not sub:
            await self._deliver_message_embed(
                message,
                quip=None,
                work=lambda: _async_embed(build_city_usage_embed()),
            )
            return

        if sub == "presets":
            raw_tok = args_text.split()[0] if args_text.split() else ""
            if raw_tok.lower().startswith("preset="):
                raw_tok = raw_tok.split("=", 1)[1]
            chosen = raw_tok.strip().lower() or None
            quip = self.sarcasm.pick_quip(
                user_id,
                channel_id,
                f"holly build presets {chosen or 'all'}",
            )
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_build_presets(user_id, channel_id, preset=chosen),
            )
            return

        if sub == "generate":
            gen_args, err = parse_build_generate_args(args_text)
            if err or gen_args is None:
                err_quip = self.sarcasm.record_error(user_id, channel_id)
                err_embed = _error_embed("Invalid Build Arguments", err or "Invalid arguments.")
                await self._deliver_message_embed(
                    message,
                    quip=err_quip,
                    work=lambda: _async_embed(err_embed),
                )
                return
            sig = (
                f"holly build generate {gen_args['infra']} "
                f"{gen_args['mode']} {gen_args.get('mmr') or ''}"
            )
            quip = self.sarcasm.pick_quip(user_id, channel_id, sig)
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_build_generate(
                    user_id,
                    channel_id,
                    infra=gen_args["infra"],
                    mode=gen_args["mode"],
                    mmr=gen_args.get("mmr"),
                    land=gen_args.get("land"),
                ),
            )
            return

        if sub == "validate":
            val_args, err = parse_build_validate_args(args_text)
            if err or val_args is None:
                err_quip = self.sarcasm.record_error(user_id, channel_id)
                err_embed = _error_embed(
                    "Invalid Validation Arguments",
                    err or "Invalid arguments.",
                )
                await self._deliver_message_embed(
                    message,
                    quip=err_quip,
                    work=lambda: _async_embed(err_embed),
                )
                return
            sig = f"holly build validate {val_args.get('infra') or ''}"
            quip = self.sarcasm.pick_quip(user_id, channel_id, sig)
            await self._deliver_message_embed(
                message,
                quip=quip,
                work=lambda: self.run_build_validate(
                    user_id,
                    channel_id,
                    buildings_json=val_args["buildings_json"],
                    infra=val_args.get("infra"),
                    land=val_args.get("land"),
                ),
            )
            return

        fallback_query = parsed.raw_query or f"build {sub}"
        await self._handle_prefix_search(
            message,
            fallback_query,
            trigger_sig=f"@holly {parsed.prefix}{fallback_query}",
        )

    async def close(self) -> None:
        await self.api.close()
        await super().close()


def build_holly_group(bot: HollyPublicBot) -> app_commands.Group:
    """Create the `/holly` public slash-command group."""
    group = app_commands.Group(
        name="holly",
        description="Public Politics & War tools powered by ddtools.com.br",
    )

    @group.command(name="ping", description="Check Holly and ddtools.com.br API health.")
    async def holly_ping(interaction: discord.Interaction) -> None:
        channel_id = interaction.channel_id or 0
        quip = bot.sarcasm.pick_quip(interaction.user.id, channel_id, "holly ping")
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_ping(interaction.user.id, channel_id),
        )

    @group.command(name="range", description="Calculate offensive, defensive, and spy ranges.")
    @app_commands.describe(score="Nation score to calculate war and spy ranges for.")
    async def holly_range(interaction: discord.Interaction, score: float) -> None:
        channel_id = interaction.channel_id or 0
        if score < 0:
            err_quip = bot.sarcasm.record_error(interaction.user.id, channel_id)
            await deliver_with_holly_easter_egg(
                interaction,
                quip=err_quip,
                work=lambda: _async_embed(
                    _error_embed("Invalid Score", "Score must be zero or greater.")
                ),
            )
            return

        quip = bot.sarcasm.pick_quip(interaction.user.id, channel_id, f"holly range {score}")
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_range(interaction.user.id, channel_id, score),
        )

    @group.command(name="market", description="View Orbis market prices from ddtools.com.br.")
    @app_commands.describe(resource="Optional resource name (e.g. steel, food, uranium).")
    async def holly_market(
        interaction: discord.Interaction,
        resource: Optional[str] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        clean_res = (resource or "").strip().lower()
        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly market {clean_res}",
        )
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_market(
                interaction.user.id,
                channel_id,
                resource=clean_res or None,
            ),
        )

    @group.command(name="nation", description="Look up a public nation profile on ddtools.com.br.")
    @app_commands.describe(query="Nation ID, name, or P&W link (defaults to saved default).")
    async def holly_nation(
        interaction: discord.Interaction,
        query: Optional[str] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        target = (query or "").strip() or None
        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly nation {target or 'default'}",
        )
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_nation(interaction.user.id, channel_id, query=target),
        )

    @group.command(
        name="find",
        description="Search all Politics & War commands indexed on ddtools.com.br.",
    )
    @app_commands.describe(query="Keywords or natural-language question (e.g. beige exits, steel).")
    async def holly_find(interaction: discord.Interaction, query: str) -> None:
        channel_id = interaction.channel_id or 0
        clean_query = query.strip()[:200]
        if len(_ALNUM_CHAR_RE.findall(clean_query)) < 2:
            err_quip = bot.sarcasm.record_error(interaction.user.id, channel_id)
            await deliver_with_holly_easter_egg(
                interaction,
                quip=err_quip,
                work=lambda: _async_embed(
                    _error_embed(
                        "Invalid Query",
                        "Please provide at least two letters or numbers to search.",
                    )
                ),
            )
            return

        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly find {clean_query}",
        )
        view = build_catalog_link_view(bot.config.api_base_url, clean_query)
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_find(interaction.user.id, channel_id, clean_query),
            view=view,
        )

    @group.command(
        name="run",
        description="Execute any public read-only ddtools command_bus command.",
    )
    @app_commands.describe(
        command="Public command name (e.g. market.spread, core.infra_cost, corps.market_overview).",
        args="Optional positional, key=value, or JSON arguments.",
    )
    async def holly_run(
        interaction: discord.Interaction,
        command: str,
        args: Optional[str] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        clean_cmd = command.strip().lower().lstrip("/!")
        clean_args = (args or "").strip()
        if clean_cmd in ("list", "commands", "help"):
            specs = await bot.get_public_command_specs()
            embed = build_public_commands_list_embed(
                specs,
                prefix=clean_args or None,
            )
            await deliver_with_holly_easter_egg(
                interaction,
                quip=None,
                work=lambda: _async_embed(embed),
            )
            return

        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly run {clean_cmd} {clean_args[:60]}",
        )

        async def _work() -> discord.Embed:
            embed, _ = await bot.run_bus_command(
                interaction.user.id,
                channel_id,
                clean_cmd,
                clean_args,
            )
            return embed

        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=_work,
        )

    @holly_run.autocomplete("command")
    async def holly_run_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> List[app_commands.Choice[str]]:
        del interaction
        needle = str(current or "").strip().lower()
        specs = await bot.get_public_command_specs()
        matches: List[app_commands.Choice[str]] = []
        for name in sorted(specs):
            desc = str(specs[name].get("description") or "")
            if needle and needle not in name and needle not in desc.lower():
                continue
            label = f"{name} — {desc}"[:100] if desc else name
            matches.append(app_commands.Choice(name=label, value=name))
            if len(matches) >= 25:
                break
        return matches

    build_group = app_commands.Group(
        name="build",
        description="Politics & War city build generator, validator, and presets.",
    )

    @build_group.command(
        name="generate",
        description="Generate an optimal P&W city build plan with copyable import JSON.",
    )
    @app_commands.describe(
        infra="Target city infrastructure (50 to 10000, default 2000).",
        mode="Build optimization mode (war, econ, or balanced).",
        mmr="Optional MMR string like 5/5/5/3 or 0/0/0/0.",
        land="Optional city land (defaults to match infra).",
    )
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="War (5/5/5/3 default)", value="war"),
            app_commands.Choice(name="Econ (0/0/0/0 default)", value="econ"),
            app_commands.Choice(name="Balanced (2/2/5/1 default)", value="balanced"),
        ]
    )
    async def holly_build_generate(
        interaction: discord.Interaction,
        infra: Optional[app_commands.Range[int, 50, 10000]] = None,
        mode: Optional[app_commands.Choice[str]] = None,
        mmr: Optional[str] = None,
        land: Optional[app_commands.Range[int, 1, 50000]] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        chosen_mode = mode.value if mode is not None else "balanced"
        clean_mmr = (mmr or "").strip() or None
        sig = f"holly build generate {infra or 'def'} {chosen_mode} {clean_mmr or ''}"
        quip = bot.sarcasm.pick_quip(interaction.user.id, channel_id, sig)
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_build_generate(
                interaction.user.id,
                channel_id,
                infra=infra,
                mode=chosen_mode,
                mmr=clean_mmr,
                land=land,
            ),
        )

    @build_group.command(
        name="validate",
        description="Validate a city building JSON or P&W Bulk Import template.",
    )
    @app_commands.describe(
        buildings_json='Building counts JSON (e.g. {"nuclear_power":1,"barracks":5,...}).',
        infra="City infrastructure (optional if infra_needed is inside the JSON).",
        land="Optional city land (defaults to match infra).",
    )
    async def holly_build_validate(
        interaction: discord.Interaction,
        buildings_json: str,
        infra: Optional[app_commands.Range[int, 50, 10000]] = None,
        land: Optional[app_commands.Range[int, 1, 50000]] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly build validate {infra or ''}",
        )
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_build_validate(
                interaction.user.id,
                channel_id,
                buildings_json=buildings_json,
                infra=infra,
                land=land,
            ),
        )

    @build_group.command(
        name="presets",
        description="Browse ready-to-use P&W city build templates.",
    )
    @app_commands.describe(preset="Optional preset name for full details and import JSON.")
    @app_commands.choices(
        preset=[
            app_commands.Choice(name="war_5553 — Wartime 5/5/5/3 (2000 infra)", value="war_5553"),
            app_commands.Choice(name="econ_115 — Economy 115% ITC (2500 infra)", value="econ_115"),
            app_commands.Choice(
                name="raid_light — Raid Light 5/3/5/0 (1500 infra)",
                value="raid_light",
            ),
            app_commands.Choice(name="balanced — Balanced 2/2/5/1 (2000 infra)", value="balanced"),
        ]
    )
    async def holly_build_presets(
        interaction: discord.Interaction,
        preset: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        chosen = preset.value if preset is not None else None
        quip = bot.sarcasm.pick_quip(
            interaction.user.id,
            channel_id,
            f"holly build presets {chosen or 'all'}",
        )
        await deliver_with_holly_easter_egg(
            interaction,
            quip=quip,
            work=lambda: bot.run_build_presets(
                interaction.user.id,
                channel_id,
                preset=chosen,
            ),
        )

    group.add_command(build_group)

    defaults_group = app_commands.Group(
        name="defaults",
        description="Manage your saved default nation, alliance, MMR, and infra.",
    )

    @defaults_group.command(name="show", description="Display your saved default arguments.")
    async def holly_defaults_show(interaction: discord.Interaction) -> None:
        channel_id = interaction.channel_id or 0
        await deliver_with_holly_easter_egg(
            interaction,
            quip=None,
            work=lambda: bot.run_defaults_show(interaction.user.id, channel_id),
        )

    @defaults_group.command(name="set", description="Save default nation, alliance, MMR, or infra.")
    @app_commands.describe(
        nation_id="Default nation ID (e.g. 731783).",
        alliance_id="Default alliance ID (e.g. 14124).",
        mmr="Default MMR string (e.g. 5/5/5/3).",
        infra="Default city infrastructure (50-10000, e.g. 2000).",
    )
    async def holly_defaults_set(
        interaction: discord.Interaction,
        nation_id: Optional[app_commands.Range[int, 1, 10_000_000]] = None,
        alliance_id: Optional[app_commands.Range[int, 1, 1_000_000]] = None,
        mmr: Optional[str] = None,
        infra: Optional[app_commands.Range[int, 50, 10_000]] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        await deliver_with_holly_easter_egg(
            interaction,
            quip=None,
            work=lambda: bot.run_defaults_set(
                interaction.user.id,
                channel_id,
                nation_id=nation_id,
                alliance_id=alliance_id,
                mmr=mmr,
                infra=infra,
            ),
        )

    @defaults_group.command(name="clear", description="Clear one or all saved defaults.")
    @app_commands.describe(field="Optional field to clear (omit to clear all).")
    @app_commands.choices(
        field=[
            app_commands.Choice(name="default_nation_id", value="default_nation_id"),
            app_commands.Choice(name="default_alliance_id", value="default_alliance_id"),
            app_commands.Choice(name="default_mmr", value="default_mmr"),
            app_commands.Choice(name="default_infra", value="default_infra"),
        ]
    )
    async def holly_defaults_clear(
        interaction: discord.Interaction,
        field: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        channel_id = interaction.channel_id or 0
        chosen = field.value if field is not None else None
        await deliver_with_holly_easter_egg(
            interaction,
            quip=None,
            work=lambda: bot.run_defaults_clear(
                interaction.user.id,
                channel_id,
                field=chosen,
            ),
        )

    group.add_command(defaults_group)

    return group


async def _async_embed(embed: discord.Embed) -> discord.Embed:
    return embed


async def _run_bot(config: HollyConfig) -> None:
    """Start Holly cleanly without requiring privileged Message Content intent."""
    attempts: Tuple[bool, ...] = (True, False) if config.enable_message_content else (False,)
    for use_msg_content in attempts:
        bot = HollyPublicBot(config, enable_message_content=use_msg_content)
        try:
            await bot.start(config.discord_token)
            return
        except discord.errors.PrivilegedIntentsRequired:
            logger.warning(
                "Message Content intent rejected by Discord; "
                "falling back to slash + @mention mode."
            )
            await bot.close()
    raise RuntimeError("Unable to connect Holly Public even with default intents.")


def main() -> None:
    """Start the standalone Holly public Discord bot."""
    config = load_config(require_secrets=True)
    asyncio.run(_run_bot(config))


if __name__ == "__main__":
    main()
