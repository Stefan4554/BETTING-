# Betting Edge Pro — Football Engine (paper trading)

A Python monitoring engine for football exchange strategies: FHG, Over 1.5 Split Stake, Late Goal, Prime Small,
and Prime Recovery (disabled). It includes a Telegram bot, an HTTP API, an event-driven backtester and advisory
AI agents.

> **PAPER TRADING ONLY.** There is no order-placement code for any exchange. The Betfair adapter is read-only.
> The process refuses to start if `PAPER_TRADING=false` or `REAL_MONEY_ENABLED=true`.
> **No profitability guarantee.** No backtest in this repo uses real historical exchange prices, so every
> result is labelled `INCOMPLETE`. Strategy rules are **not yet approved**: see
> [docs/football/STRATEGY_AUDIT.md](../docs/football/STRATEGY_AUDIT.md).

## Layout

| Path | Contents |
| --- | --- |
| `bep/pricing.py` | Exchange maths: liability, per-market commission, settlement, Prime scenarios, green-up/partial hedge, tick ladder, fill simulation (slippage, partial fills), EV |
| `bep/models/goals.py` | Poisson, Dixon-Coles, time-dependent goal hazard (incl. stoppage time), xG/red-card adjustment, joint final-score distribution, uncertainty intervals, calibration metrics |
| `bep/strategies/` | The five strategy modules. Every parameter comes from `config/strategies/<profile>/*.yaml` |
| `bep/engine.py`, `bep/states.py` | Deterministic state machine (DISCOVERED → … → SETTLED). Idempotent orders and alerts. Fails closed on stale or missing data |
| `bep/risk.py` | Per-match, daily, weekly, concurrent-exposure and drawdown limits; pause / resume / emergency stop |
| `bep/paper.py` | Paper broker: fills against the current book at executable prices |
| `bep/providers/` | API-Football, Betfair (read-only), Sportmonks (partial), OddAlerts (refuses: no verified API), replay, team-name reconciliation |
| `bep/worker.py` | Continuous loop: discovery → qualification → live ticks → alerts. Restart-safe because all state is in the DB |
| `bep/telegram/` | Bot: `/today /live /prime /fhg /over15 /late /positions /bankroll /performance /pause /resume /stop /settings /help` |
| `bep/api/app.py` | FastAPI for a dashboard. Read endpoints, plus admin-token `/control/*` and `/calc/prime` |
| `bep/backtest/` | Replay backtest through the same engine. Metrics, out-of-sample split, Monte Carlo, synthetic data generator |
| `bep/agents/` | AI agents A–D: versioned prompts and structured outputs. **Advisory only**: they cannot change state or place orders |
| `../supabase/migrations/20261204000001_football_engine.sql` | `football` schema. RLS enabled; no access for anon/authenticated |

## Run locally

```bash
cd engine
pip install -r requirements-dev.txt
```

```bash
cp .env.example .env   # fill in what you have; leave the rest blank
```

```bash
python -m bep check    # shows configured or NOT CONFIGURED per provider (prints no secrets)
```

```bash
python -m bep migrate && python -m bep worker   # SQLite by default
```

```bash
python -m bep api --port 8000
```

Without provider keys you can run the whole pipeline on synthetic data:

```bash
python -c "from bep.backtest import synthetic; synthetic.write('syn.json', n=80)"
```

```bash
python -m bep backtest syn.json
```

```bash
REPLAY_FILE=syn.json python -m bep worker
```

The worker runs against wall-clock time. A replay file is aimed at backtests and tests.

Full stack (Postgres + API + worker):

```bash
docker compose up --build
```

## Tests

```bash
python -m pytest -q
```

```bash
BEP_TEST_ON_PG=1 TEST_PG_URL=postgresql://postgres@127.0.0.1:5432/bep_test python -m pytest -q
```

CI runs both: see the `engine` job in `.github/workflows/ci.yml`. Provider tests use recorded or mocked
responses (`respx`). **No live API has been exercised.**

## Deployment (not done; these steps need your accounts)

1. **Supabase:** apply `supabase/migrations/20261204000001_football_engine.sql` with `supabase db push` or the SQL
   editor. The engine connects with the Postgres connection string (service role), and the browser never sees it.
2. **Railway** (or any container host): create two services from `engine/Dockerfile`, with `BEP_ROLE=worker`
   and `BEP_ROLE=api`. Give the worker **one replica** only. Set variables from `.env.example` in the
   service settings, never in files.
3. **Vercel dashboard:** the existing Next.js app can read `GET /runs/live`, `/positions`, `/bankroll` and
   `/performance` from the API. Add its domain to `CORS_ORIGINS`. Keep `API_ADMIN_TOKEN` server-side
   (route handler), never in `NEXT_PUBLIC_*`. *The dashboard pages themselves are not built yet.*
4. **Telegram:** create a bot with @BotFather, then set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS`.
   The bot ignores every other user and logs the attempt.

## Missing credentials and blockers

| Item | Needed for | Status |
| --- | --- | --- |
| `API_FOOTBALL_KEY` | Fixtures, live scores/stats, team history, pre-match odds | Not provided. The free plan (100 req/day) is too small for live polling; a paid plan is needed. |
| `BETFAIR_APP_KEY` + login (+ cert for bots) | Live exchange prices for all strategies | Not provided. A **delayed** app key lags by up to ~180 s, which makes the freshness checks suspend every trade. A **live** key is required. |
| Betfair / API access **from Slovenia** | Legal and technical availability | **Unverified.** Check Betfair's restricted-countries list and your account's jurisdiction before relying on it. |
| Historical exchange prices (Betfair historical data, PRO tier) | Faithful backtests | Not available. Backtests stay `INCOMPLETE`. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS` | Alerts and commands | Not provided. Alerts are stored in the DB only. |
| Supabase `DATABASE_URL` | Production DB | Not provided. |
| `API_ADMIN_TOKEN` | API pause/resume/stop | Not set. The endpoints return 503 until it is. |
| `ANTHROPIC_API_KEY` | Advisory agents A–D | Optional. Agents return "not configured" without it. |
| Sportmonks | Fallback stats | Adapter partial and untested. |
| OddAlerts | — | No documented API access was verified. The adapter refuses to run. |

## Security checklist

- [x] Real-money execution impossible: no placeOrders code; `assert_safe()` runs at API and worker start-up.
- [x] Secrets only in environment variables. `.env` is git-ignored and `.env.example` has placeholders only.
- [x] `python -m bep check` never prints secret values.
- [x] Telegram: allow-list by numeric user ID; unauthorized attempts are logged as risk events.
- [x] API: state-changing endpoints need a bearer token compared in constant time. CORS is restricted to configured origins.
- [x] DB: `football` schema has RLS enabled with no policies; anon/authenticated access revoked.
- [x] Fail-closed: stale state (>60 s), stale books (>20 s), missing clock or suspended market → SUSPENDED, with no new orders.
- [x] Recovery never opens positions; stakes are never increased after a loss.
- [x] AI agents get read-only context and return schema-validated JSON. Their output is never fed to the engine.
- [x] Docker image runs as a non-root user.
- [ ] Docker image build not verified (no Docker daemon in the build environment).
- [ ] Rotate any key that has ever been pasted into a chat or committed.
- [ ] Review provider terms of service (data redistribution, automated access) before going live.
