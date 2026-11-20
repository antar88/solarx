"""Backfill inverter_data from the SolaX Cloud per-day history endpoint.

The documented SolaX Cloud API V2 (tokenId auth, "SolaXCloud User API V2.0" v1.2)
only lists ``/api/v2/dataAccess/realtimeInfo/get``. The same base path also serves an
undocumented ``historyInfo/get`` that, with the same tokenId header and a body of
``{"wifiSn": ..., "date": "YYYY-MM-DD"}``, returns every 5-minute sample the cloud
stored for that local day — the same records realtimeInfo returns live (identical
uploadTime and values), so they slot into inverter_data with no transformation.
Used to fill the 2026-07-10 → 2026-11-20 ingestor outage.

Writes are INSERT IGNORE on the (inverterSN, sn, uploadTime) primary key: existing
rows are never modified, and re-running is a no-op. Two sanitisations, both making a
value NULL rather than inventing one:
  * lifetime counters (yieldtotal, feedinenergy, consumeenergy) reported as 0 — the
    history endpoint does this for the first sample of a day, where the realtime feed
    reported the real reading;
  * utcDateTime is NULL in the history payload, so it is derived from the local
    uploadTime in SOLARX_TZ (default Europe/Madrid), as realtimeInfo would report it.

The cloud API is rate limited (10 calls/min, 10,000/day), so days are fetched one by
one with a pause in between.

Usage (inside the ingestor container, which has the API + DB env):
    python -m jobs.backfill_history --start 2026-07-10 --end 2026-11-20
    python -m jobs.backfill_history --start 2026-07-11 --end 2026-07-11 --dry-run
Then recompute the rollup:  python -m jobs.rollup_daily --start ... --end ...
"""

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pymysql

HISTORY_URL = os.getenv(
    "SOLARX_HISTORY_URL", "https://global.solaxcloud.com/api/v2/dataAccess/historyInfo/get"
)
LOCAL_TZ = ZoneInfo(os.getenv("SOLARX_TZ", "Europe/Madrid"))

# inverter_data columns written, in order; mirrors solarx_ingestor.py.
COLUMNS = (
    "inverterSN",
    "sn",
    "acpower",
    "yieldtoday",
    "yieldtotal",
    "feedinpower",
    "feedinenergy",
    "consumeenergy",
    "feedinpowerM2",
    "soc",
    "peps1",
    "peps2",
    "peps3",
    "inverterType",
    "inverterStatus",
    "uploadTime",
    "batPower",
    "powerdc1",
    "powerdc2",
    "powerdc3",
    "powerdc4",
    "batStatus",
    "utcDateTime",
)
# Cumulative lifetime counters: a 0 here is a missing reading, not a real value.
_LIFETIME_COUNTERS = ("yieldtotal", "feedinenergy", "consumeenergy")

_INSERT = (
    f"INSERT IGNORE INTO inverter_data ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(COLUMNS))})"
)


def _int_or_none(value):
    return None if value is None or value == "" else int(value)


def _utc_from_local(upload_time: str) -> datetime:
    local = datetime.strptime(upload_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=LOCAL_TZ)
    return local.astimezone(UTC).replace(tzinfo=None)


def row_from_record(rec: dict) -> tuple:
    """Map one historyInfo record to an inverter_data value tuple (COLUMNS order)."""
    values = {c: rec.get(c) for c in COLUMNS}
    # historyInfo spells it inverterSn; realtimeInfo uses inverterSN.
    values["inverterSN"] = rec.get("inverterSN") or rec.get("inverterSn")
    values["inverterType"] = _int_or_none(rec.get("inverterType"))
    values["inverterStatus"] = _int_or_none(rec.get("inverterStatus"))
    for c in _LIFETIME_COUNTERS:
        if values[c] is not None and float(values[c]) == 0:
            values[c] = None
    utc = rec.get("utcDateTime")
    if utc:
        values["utcDateTime"] = datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ")
    else:
        values["utcDateTime"] = _utc_from_local(rec["uploadTime"])
    return tuple(values[c] for c in COLUMNS)


def rows_from_payload(payload: dict, day: date) -> list[tuple]:
    """Extract inverter_data rows for ``day`` from a historyInfo response.

    Raises RuntimeError on an API-level failure. Records without an uploadTime, or
    whose uploadTime falls outside ``day``, are skipped.
    """
    if not payload.get("success"):
        raise RuntimeError(f"API error: {payload.get('exception')} (code {payload.get('code')})")
    rows = []
    for rec in payload.get("result") or []:
        upload = rec.get("uploadTime")
        if not upload or not upload.startswith(day.isoformat()):
            continue
        if not (rec.get("inverterSN") or rec.get("inverterSn")) or not rec.get("sn"):
            continue
        rows.append(row_from_record(rec))
    return rows


def fetch_day(day: date, token: str, wifi_sn: str) -> dict:
    body = json.dumps({"wifiSn": wifi_sn, "date": day.isoformat()}).encode()
    req = urllib.request.Request(
        HISTORY_URL,
        data=body,
        method="POST",
        headers={"tokenId": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 (trusted host)
        return json.loads(resp.read().decode())


def insert_rows(conn, rows: list[tuple]) -> int:
    """INSERT IGNORE rows into inverter_data. Returns rows actually inserted."""
    if not rows:
        return 0
    with conn.cursor() as cur:
        inserted = cur.executemany(_INSERT, rows)
    conn.commit()
    return inserted or 0


def _connect():
    return pymysql.connect(
        host=os.getenv("SOLARX_DB_HOST", "localhost"),
        port=int(os.getenv("SOLARX_DB_PORT", "3306")),
        user=os.environ["SOLARX_DB_USER"],
        password=os.environ["SOLARX_DB_PASSWORD"],
        database=os.environ["SOLARX_DB"],
        connect_timeout=10,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill inverter_data from SolaX history.")
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="YYYY-MM-DD")
    parser.add_argument("--sleep", type=float, default=8.0, help="seconds between API calls")
    parser.add_argument("--dry-run", action="store_true", help="fetch and count, don't write")
    args = parser.parse_args(argv)
    if args.end < args.start:
        parser.error("--end is before --start")

    token = os.environ["SOLARX_API_TOKEN"]
    wifi_sn = os.environ["SOLARX_API_SN"]
    conn = None if args.dry_run else _connect()
    failed: list[date] = []
    total_fetched = total_inserted = 0
    day = args.start
    try:
        while day <= args.end:
            rows = None
            for attempt in (1, 2):
                try:
                    rows = rows_from_payload(fetch_day(day, token, wifi_sn), day)
                    break
                except Exception as e:  # network or API error: retry once, then move on
                    print(f"{day}: attempt {attempt} failed: {e}", flush=True)
                    time.sleep(args.sleep * 4)
            if rows is None:
                failed.append(day)
            else:
                inserted = 0 if conn is None else insert_rows(conn, rows)
                total_fetched += len(rows)
                total_inserted += inserted
                print(f"{day}: fetched {len(rows)}, inserted {inserted}", flush=True)
            day += timedelta(days=1)
            if day <= args.end:
                time.sleep(args.sleep)
    finally:
        if conn is not None:
            conn.close()

    mode = " (dry run)" if args.dry_run else ""
    print(
        f"backfill {args.start}..{args.end}{mode}: fetched {total_fetched}, "
        f"inserted {total_inserted}, failed days {[d.isoformat() for d in failed]}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
