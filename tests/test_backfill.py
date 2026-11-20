"""Tests for the SolaX history backfill: record mapping and idempotent inserts."""

from datetime import date, datetime

import pytest

from jobs.backfill_history import COLUMNS, insert_rows, row_from_record, rows_from_payload
from jobs.rollup_daily import run_rollup_range
from tests.conftest import seed_full_samples


def _rec(upload_time, **kw):
    rec = {
        "inverterSn": "INV1",
        "sn": "WIFI1",
        "acpower": 1200.0,
        "yieldtoday": 5.5,
        "yieldtotal": 18100.0,
        "feedinpower": 300.0,
        "feedinenergy": 12820.0,
        "consumeenergy": 6190.0,
        "inverterType": "4",
        "inverterStatus": "102",
        "uploadTime": upload_time,
        "powerdc1": 1250.0,
        "powerdc2": 0.0,
        "utcDateTime": None,
        "temperature": 50.0,  # history-only field, ignored
    }
    rec.update(kw)
    return rec


def _as_dict(row):
    return dict(zip(COLUMNS, row, strict=True))


def test_row_from_record_maps_fields_and_derives_utc():
    row = _as_dict(row_from_record(_rec("2026-08-01 12:00:00")))
    assert row["inverterSN"] == "INV1"  # historyInfo's inverterSn spelling
    assert row["inverterType"] == 4 and row["inverterStatus"] == 102
    assert row["utcDateTime"] == datetime(2026, 8, 1, 10, 0, 0)  # CEST = UTC+2
    winter = _as_dict(row_from_record(_rec("2026-11-19 12:00:00")))
    assert winter["utcDateTime"] == datetime(2026, 11, 19, 11, 0, 0)  # CET = UTC+1


def test_row_from_record_nulls_zero_lifetime_counters():
    row = _as_dict(row_from_record(_rec("2026-08-01 06:30:00", feedinenergy=0.0, consumeenergy=0)))
    assert row["feedinenergy"] is None and row["consumeenergy"] is None
    assert row["yieldtotal"] == 18100.0
    assert row["powerdc2"] == 0.0  # instantaneous zeros are kept


def test_rows_from_payload_filters_other_days_and_raises_on_error():
    payload = {
        "success": True,
        "result": [_rec("2026-08-01 12:00:00"), _rec("2026-08-02 00:01:00"), _rec(None)],
    }
    rows = rows_from_payload(payload, date(2026, 8, 1))
    assert len(rows) == 1
    with pytest.raises(RuntimeError):
        rows_from_payload({"success": False, "exception": "param invalid", "code": 1002}, date.min)


def test_insert_rows_is_idempotent_and_never_overwrites(db_conn):
    seed_full_samples(db_conn, [{"uploadTime": "2026-08-01 12:00:00", "acpower": 999}])
    rows = [
        row_from_record(_rec("2026-08-01 12:00:00", inverterSn="TESTSN0001", sn="TESTSN0001")),
        row_from_record(_rec("2026-08-01 12:05:00", inverterSn="TESTSN0001", sn="TESTSN0001")),
    ]
    assert insert_rows(db_conn, rows) == 1  # only the new sample
    assert insert_rows(db_conn, rows) == 0  # re-run is a no-op
    with db_conn.cursor() as cur:
        cur.execute("SELECT uploadTime, acpower FROM inverter_data ORDER BY uploadTime")
        got = [(str(r["uploadTime"]), float(r["acpower"])) for r in cur.fetchall()]
    assert got == [("2026-08-01 12:00:00", 999.0), ("2026-08-01 12:05:00", 1200.0)]


def test_rollup_range_writes_only_days_inside_range(db_conn):
    seed_full_samples(
        db_conn,
        [
            {"uploadTime": "2025-06-01 14:00:00", "yieldtoday": 10, "feedinenergy": 100},
            {"uploadTime": "2025-06-02 14:00:00", "yieldtoday": 12, "feedinenergy": 107},
            {"uploadTime": "2025-06-03 14:00:00", "yieldtoday": 14, "feedinenergy": 115},
            {"uploadTime": "2025-06-04 14:00:00", "yieldtoday": 16, "feedinenergy": 120},
        ],
    )
    run_rollup_range(db_conn, date(2025, 6, 2), date(2025, 6, 3))
    with db_conn.cursor() as cur:
        cur.execute("SELECT day, energy_kwh, export_kwh FROM daily_yield ORDER BY day")
        got = {str(r["day"]): (float(r["energy_kwh"]), float(r["export_kwh"])) for r in cur}
    # 06-02 still gets its export delta from the 06-01 anchor; 06-01 and 06-04 untouched.
    assert got == {"2025-06-02": (12.0, 7.0), "2025-06-03": (14.0, 8.0)}
