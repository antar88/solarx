# SolaX Dashboard

Secure web dashboard for solar generation data at **solar.antarmf.com**. A tabbed,
dark/light single-page app with four views:

- **Overview** — headline KPIs + current month daily energy vs the same month last year.
- **Health** — **Performance Ratio** (vs Open-Meteo irradiance) and a clear-day
  **degradation rate** (separates dirt/ageing from weather), inverter efficiency, peak DC.
- **Energy** — self-consumption and self-sufficiency (autarky), grid import/export.
- **Day** — the day's 5-minute power curve (AC, DC, instantaneous efficiency).
- **Assistant** — AI chat grounded in the installation's real data (production, PR,
  degradation, self-consumption). Answers via the owner's Claude subscription through
  the Claude Code CLI — no API key.

See [`DESIGN.md`](DESIGN.md) for architecture and [`IMPLEMENTATION.md`](IMPLEMENTATION.md)
for the build plan.

## Layout
```
api/         FastAPI backend (auth + read endpoints + analytics + AI chat)
jobs/        rollup_daily.py (daily_yield rollup) + fetch_weather.py (Open-Meteo)
chat_runner/ host-side bridge: wraps the Claude Code CLI for the AI assistant
frontend/    React + Vite + TypeScript + Tailwind + Recharts SPA
sql/         schema for daily_yield/daily_weather + read-only DB user
deploy/      systemd units, nginx site, setup.sh
tests/       pytest suite (auth, rollup, weather, queries, insights, API, frontend contract)
check.sh     quality gate: ruff lint + format + pytest — run on every change
```

## Data model
- `inverter_data` (existing): raw 5-minute samples, ingested by `solarx_ingestor.py`.
- `daily_yield`: one row per local day. **Daily energy = MAX(yieldtoday)**, bucketed
  by `DATE(uploadTime)` (uploadTime is local time and spans the full history;
  utcDateTime is NULL before 2026-05-16). Also stores `peak_powerdc`, daily grid
  `export_kwh`/`import_kwh` (deltas of the lifetime counters), `self_consumed_kwh`,
  load-weighted `avg_efficiency_pct`, and `uptime_pct`.
- `daily_weather`: one row per day of Open-Meteo plane-of-array insolation
  (`poa_kwh_m2`), used for the Performance Ratio `PR = energy_kwh / (kWp × POA)`.

This system has a **single PV string and no battery**, so per-string and battery
metrics are intentionally absent; grid metering is present and drives the energy view.

## Development
Requires [uv](https://docs.astral.sh/uv/) and a local MySQL.

```bash
uv sync                       # create venv + install deps
./check.sh                    # lint + format-check + run all tests
uv run uvicorn api.main:app --port 8001   # run the API locally
```

### Frontend
Lives in `frontend/` (React + Vite + TS + Tailwind + Recharts). Node isn't installed on
the server, so npm runs through Docker:

```bash
cd frontend
docker run --rm -v "$PWD":/app -w /app node:22-alpine npm install
docker run --rm -v "$PWD":/app -w /app node:22-alpine npm run build   # -> frontend/dist
```
The `solar-web` nginx container serves `frontend/dist` (see the home_server
docker-compose). After changing frontend code: rebuild — nginx picks up the new files
immediately (no restart needed). For local dev with hot reload: `npm run dev` (proxies
`/api` to 127.0.0.1:8001).

Tests use a throwaway MySQL database configured in `.env.test`
(`TEST_DB_HOST/USER/PASSWORD/NAME`). They build the schema fresh each run.

## Rollup & weather jobs
```bash
uv run python -m jobs.rollup_daily            # recompute last 35 days (nightly default)
uv run python -m jobs.rollup_daily --full     # rebuild entire history

uv run python -m jobs.fetch_weather           # refresh last 7 days of irradiance (nightly)
uv run python -m jobs.fetch_weather --full    # backfill irradiance from 2024-07-05 to today
```
The weather job calls Open-Meteo (no API key). System geometry (lat/lon, tilt, azimuth)
defaults to the install in `jobs/fetch_weather.py` and is overridable via `SOLARX_LAT`,
`SOLARX_LON`, `SOLARX_TILT`, `SOLARX_AZIMUTH`. The API's `system_kwp` (default 3.6) feeds
the Performance Ratio.

## Backfilling an ingestor outage
SolaX Cloud keeps the 5-minute samples, and the same tokenId serves an undocumented
`dataAccess/historyInfo/get` endpoint (`{"wifiSn", "date": "YYYY-MM-DD"}` → every sample of
that local day, identical to what `realtimeInfo` returned live). To fill a hole, run inside
the ingestor container (it has the API + DB env), then recompute the affected days:
```bash
python -m jobs.backfill_history --start 2026-07-10 --end 2026-11-20   # INSERT IGNORE, ~8 s/day
python -m jobs.rollup_daily --start 2026-07-10 --end 2026-11-19      # only days in range
python -m jobs.fetch_weather --start 2026-07-11 --end 2026-11-19
```
Existing rows are never modified. Zero lifetime counters in the history payload (first
sample of each day) are stored as NULL; `utcDateTime` is derived from local `uploadTime`.
Used once to fill the 2026-07-10 21:25 → 2026-11-20 11:56 outage: 20,112 samples recovered,
no day missing.

## Deployment
```bash
sudo DASH_PASSWORD='your-login-password' deploy/setup.sh
```
Generates secrets, creates the read-only DB user, writes `/etc/solarx-api.env`
(mode 640), installs the systemd service + nightly rollup timer, the nginx site, and
issues the TLS certificate. Idempotent.

## Endpoints
| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET  | `/api/health` | no | liveness |
| POST | `/api/login`  | no | username+password → HttpOnly JWT cookie |
| POST | `/api/logout` | cookie | clear session |
| GET  | `/api/summary` | cookie | current power, today, month-to-date vs last year |
| GET  | `/api/month?year=&month=` | cookie | per-day kWh this year vs last year |
| GET  | `/api/year?year=` | cookie | year-to-date energy vs prior year |
| GET  | `/api/overview` | cookie | headline KPIs (power, today, MTD, YTD, PR, efficiency, autarky, lifetime) |
| GET  | `/api/performance` | cookie | monthly PR/efficiency/peak series + clear-day degradation rate |
| GET  | `/api/energy-flow` | cookie | self-consumption & autarky (last 30d, last 365d, monthly) |
| GET  | `/api/day?date=YYYY-MM-DD` | cookie | the day's 5-minute power curve (AC, DC, efficiency) |
| POST | `/api/chat` | cookie | AI assistant turn: `{message, chat_session_id?}` → `{reply, chat_session_id}` |

## AI assistant
`POST /api/chat` builds a digest of the installation's real data (first turn only) and
forwards the conversation to `chat_runner/`, a small host-side service that wraps the
**Claude Code CLI** in print mode (`claude -p --tools ""`) — so it authenticates with
the owner's Claude subscription, no API key. Follow-up turns resume the CLI session by
id. The runner binds to the docker bridge gateway (containers + host only) and runs as
a systemd *user* unit; install steps are in `deploy/solarx-chat-runner.service`.
Rate-limited (default 20 messages/hour) since it consumes the owner's Claude plan.
