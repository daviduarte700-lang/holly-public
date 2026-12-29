# Holly Public Bot

Lightweight, public-facing Discord bot for Politics & War powered exclusively by the read-only
`https://ddtools.com.br/api/*` HTTP API.

## Features

- Zero direct database access — communicates only over HTTPS with `X-API-Key` authentication.
- Public `/holly` slash command group:
  - `/holly ping` — Discord WebSocket latency and `ddtools.com.br` API health check.
  - `/holly range <score>` — Offensive, defensive, and espionage score ranges.
  - `/holly market [resource]` — Orbis global market snapshot or single-resource quote.
  - `/holly nation [query]` — Public nation profile, military standing, war range, and MMR.
- Built-in dry/sarcastic Holly Easter Egg (`send -> sleep -> edit`) with per-user cooldown.

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your HOLLY_DISCORD_TOKEN and DDTOOLS_API_KEY
python bot.py
```

## Security

- Never commit `.env`, Discord bot tokens, or API keys.
- All API interactions are strictly read-only.
