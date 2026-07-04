"""Tests for the AI assistant: data digest, /api/chat endpoint, and the CLI runner."""

import json
import subprocess
from datetime import date

import pytest
from fastapi import HTTPException

from api import chat
from tests.conftest import TEST_PASSWORD, seed_daily_full, seed_full_samples, seed_weather


def test_build_digest_contains_real_figures(db_conn):
    today = date(2026, 6, 20)
    seed_full_samples(
        db_conn,
        [
            {
                "uploadTime": "2026-06-19 14:00:00",
                "acpower": 1800,
                "yieldtoday": 15.0,
                "powerdc1": 1850,
                "feedinenergy": 1000.0,
                "consumeenergy": 500.0,
                "inverterStatus": 102,
            },
        ],
    )
    seed_daily_full(
        db_conn,
        [
            {
                "day": "2026-06-19",
                "energy_kwh": 15.0,
                "export_kwh": 9.0,
                "import_kwh": 4.0,
                "self_consumed_kwh": 6.0,
                "avg_efficiency_pct": 98.4,
                "uptime_pct": 100.0,
            },
        ],
    )
    seed_weather(db_conn, [("2026-06-19", 7.5)])
    digest = chat.build_digest(db_conn, today, 3.6)
    assert "3.6 kWp" in digest
    assert "self-consumed 6" in digest  # last-30d flow uses the seeded day
    assert "2026-06" in digest  # monthly detail present


def test_chat_endpoint_forwards_and_returns_session(client, db_conn, monkeypatch):
    captured = {}

    def fake_ask(runner_url, message, system_prompt, session_id):
        captured.update(
            url=runner_url, message=message, system_prompt=system_prompt, session_id=session_id
        )
        return {"reply": "Hola! Amb bateries...", "session_id": "sess-123"}

    monkeypatch.setattr(chat, "ask_runner", fake_ask)
    client.post("/api/login", json={"username": "hantaro88", "password": TEST_PASSWORD})

    r = client.post("/api/chat", json={"message": "Com milloraria l'autoconsum?"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"].startswith("Hola!")
    assert body["chat_session_id"] == "sess-123"
    # First turn: a digest-bearing system prompt is sent.
    assert captured["system_prompt"] and "SYSTEM DATA" in captured["system_prompt"]
    assert captured["session_id"] is None

    # Second turn resumes: no system prompt, session id forwarded.
    r2 = client.post(
        "/api/chat", json={"message": "I quant costaria?", "chat_session_id": "sess-123"}
    )
    assert r2.status_code == 200
    assert captured["system_prompt"] is None
    assert captured["session_id"] == "sess-123"


def test_chat_endpoint_requires_auth(client):
    assert client.post("/api/chat", json={"message": "hola"}).status_code == 401


def test_chat_endpoint_rejects_empty_message(client):
    client.post("/api/login", json={"username": "hantaro88", "password": TEST_PASSWORD})
    assert client.post("/api/chat", json={"message": "   "}).status_code == 422


def test_chat_endpoint_rate_limits(client, monkeypatch):
    from api import auth, main

    monkeypatch.setattr(chat, "ask_runner", lambda *a, **k: {"reply": "ok", "session_id": "s"})
    main._chat_limiter = auth.LoginRateLimiter(2, 60)
    client.post("/api/login", json={"username": "hantaro88", "password": TEST_PASSWORD})
    assert client.post("/api/chat", json={"message": "1"}).status_code == 200
    assert client.post("/api/chat", json={"message": "2"}).status_code == 200
    assert client.post("/api/chat", json={"message": "3"}).status_code == 429


# ---------------------------------------------------------------------------
# chat_runner: CLI wrapper
# ---------------------------------------------------------------------------


def _completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_runner_parses_cli_json(monkeypatch):
    from chat_runner import main as runner

    def fake_run(cmd, **kwargs):
        assert kwargs["input"] == "hola"
        assert "--resume" not in cmd
        i = cmd.index("--system-prompt")
        assert cmd[i + 1] == "context here"
        assert cmd[cmd.index("--tools") + 1] == ""
        out = {"result": "resposta", "session_id": "abc", "is_error": False}
        return _completed(stdout=json.dumps(out))

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    body = runner.ChatBody(message="hola", system_prompt="context here")
    assert runner.run_claude(body) == {"reply": "resposta", "session_id": "abc"}


def test_runner_resumes_session(monkeypatch):
    from chat_runner import main as runner

    def fake_run(cmd, **kwargs):
        assert cmd[cmd.index("--resume") + 1] == "abc"
        assert "--system-prompt" not in cmd  # resumed sessions keep their context
        return _completed(stdout=json.dumps({"result": "ok", "session_id": "abc"}))

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    body = runner.ChatBody(message="segueix", system_prompt="ignored", session_id="abc")
    assert runner.run_claude(body)["session_id"] == "abc"


def test_runner_surfaces_cli_failure(monkeypatch):
    from chat_runner import main as runner

    monkeypatch.setattr(
        runner.subprocess, "run", lambda *a, **k: _completed(returncode=1, stderr="boom")
    )
    with pytest.raises(HTTPException) as exc:
        runner.run_claude(runner.ChatBody(message="hola"))
    assert exc.value.status_code == 502
