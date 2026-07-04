"""AI assistant chat: composes a digest of the system's real data and forwards the
conversation to the host-side chat runner (which wraps the Claude Code CLI).

The digest is only built and sent on the first turn of a conversation; follow-up
turns resume the CLI session by id, so the context lives with the runner.
"""

import json
import urllib.error
import urllib.request
from datetime import date

from fastapi import HTTPException

from api import insights, queries

SYSTEM_PROMPT = """\
You are the built-in assistant of a private solar-panel dashboard. The owner asks
questions about their own photovoltaic installation. Answer in the language the user
writes in (usually Catalan).

Ground every answer in the SYSTEM DATA below — use the owner's real numbers, not
generic figures. When estimating (e.g. battery sizing, savings, payback), state your
assumptions explicitly (electricity prices, battery round-trip efficiency, usable
depth of discharge...) and show the arithmetic briefly. If a question needs data you
don't have (tariffs, hourly consumption profile), say what's missing and ask for it,
offering a reasonable typical-value estimate meanwhile. Be concise and concrete;
prefer numbers over prose. Keep answers under ~250 words unless the user explicitly
asks for a detailed analysis — short, direct answers are strongly preferred.

SYSTEM DATA
{digest}"""


def _fmt(v, nd=1):
    return "?" if v is None else f"{v:.{nd}f}"


def build_digest(conn, today: date, kwp: float) -> str:
    """Compact plain-text digest of the installation for the assistant's context."""
    overview = insights.get_overview(conn, today, kwp)
    perf = insights.get_performance(conn, today, kwp)
    flow = insights.get_energy_flow(conn, today, kwp)
    year = queries.get_year_summary(conn, today)

    f30, f365 = flow["last_30_days"], flow["last_365_days"]
    deg = perf["degradation"]

    ytd = f"- Year to date: {_fmt(year['ytd_kwh'], 0)} kWh"
    if year["delta_pct"] is not None:
        ytd += f" ({year['delta_pct']:+.1f}% vs last year)"

    lines = [
        "## Installation",
        f"- Location: Vallès, Catalonia (lat 41.559, lon 2.219). {kwp} kWp, single string,",
        "  single-phase SolaX inverter, azimuth 166° (SSE), tilt ~30°. No battery.",
        "  Grid-connected with import/export metering. Data since 2024-07-05.",
        "",
        "## Right now",
        f"- Current AC power: {_fmt(overview['current_power_w'], 0)} W;"
        f" today so far: {_fmt(overview['today_kwh'])} kWh",
        f"- Lifetime generation: {_fmt(overview['lifetime_kwh'], 0)} kWh",
        ytd,
        "",
        "## Health",
        f"- Performance Ratio (last 30d): {_fmt(overview['pr_30d'], 3)}",
        f"- Clear-day PR trend: {_fmt(deg['pct_per_year'], 2)}%/year"
        f" (from {deg['months_compared']} matched clear-sky months)."
        " Faster than typical panel ageing (~0.5-1%/yr) suggests recoverable soiling.",
        f"- Inverter efficiency (30d): {_fmt(overview['efficiency_30d'])}%;"
        f" uptime: {_fmt(overview['uptime_30d'])}%",
        "",
        "## Energy flows, last 30 days",
        f"- Generated {_fmt(f30['generation_kwh'], 0)} kWh; self-consumed"
        f" {_fmt(f30['self_consumed_kwh'], 0)}; exported {_fmt(f30['export_kwh'], 0)};"
        f" imported {_fmt(f30['import_kwh'], 0)}; house load {_fmt(f30['consumption_kwh'], 0)}",
        f"- Self-consumption rate {_fmt(f30['self_consumption_pct'])}%;"
        f" self-sufficiency {_fmt(f30['self_sufficiency_pct'])}%",
        "",
        "## Energy flows, last 365 days",
        f"- Generated {_fmt(f365['generation_kwh'], 0)} kWh; self-consumed"
        f" {_fmt(f365['self_consumed_kwh'], 0)}; exported {_fmt(f365['export_kwh'], 0)};"
        f" imported {_fmt(f365['import_kwh'], 0)}; house load {_fmt(f365['consumption_kwh'], 0)}",
        f"- Self-consumption rate {_fmt(f365['self_consumption_pct'])}%;"
        f" self-sufficiency {_fmt(f365['self_sufficiency_pct'])}%",
        "",
        "## Monthly detail (last 13 months: generation / export / import / clear-day PR)",
    ]
    for m in perf["monthly"][-13:]:
        lines.append(
            f"- {m['month']}: {_fmt(m['energy_kwh'], 0)} kWh gen /"
            f" {_fmt(m['export_kwh'], 0)} exp / {_fmt(m['import_kwh'], 0)} imp /"
            f" PR {_fmt(m['pr_clear'], 3)}"
        )
    return "\n".join(lines)


def ask_runner(
    runner_url: str, message: str, system_prompt: str | None, session_id: str | None
) -> dict:
    """POST the turn to the host-side runner. Returns {reply, session_id}."""
    payload = json.dumps(
        {"message": message, "system_prompt": system_prompt, "session_id": session_id}
    ).encode()
    req = urllib.request.Request(
        f"{runner_url}/chat", data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=310) as resp:  # noqa: S310 (localhost)
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300]
        raise HTTPException(status_code=502, detail=f"assistant error: {detail}") from exc
    except urllib.error.URLError as exc:
        raise HTTPException(status_code=503, detail="assistant unavailable") from exc


def chat_turn(
    conn, runner_url: str, kwp: float, message: str, session_id: str | None, today: date
) -> dict:
    """One conversation turn: build the digest on the first turn, resume afterwards."""
    system_prompt = None
    if not session_id:
        digest = build_digest(conn, today, kwp)
        system_prompt = SYSTEM_PROMPT.format(digest=digest)
    return ask_runner(runner_url, message, system_prompt, session_id)
