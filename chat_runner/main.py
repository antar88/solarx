"""Host-side bridge exposing the Claude Code CLI as a tiny local HTTP service.

The dashboard API runs inside Docker, but the ``claude`` CLI and its subscription
credentials live on the host — so this service runs on the host (systemd user unit)
and the API forwards authenticated chat requests to it.

Security model:
- Binds to 127.0.0.1 only; never exposed beyond the machine.
- The CLI runs with ``--tools ""`` (no bash/file/web access — pure text Q&A) and the
  user message is passed via stdin, never interpolated into a shell command.
- Auth/rate-limiting stay in the dashboard API; this service trusts localhost.

Conversations: the first turn sends a ``--system-prompt`` with the solar-data digest;
follow-ups pass the returned ``session_id`` back as ``--resume`` so the CLI keeps the
context (and the digest) server-side without resending it.
"""

import json
import os
import subprocess

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="SolaX chat runner", docs_url=None, redoc_url=None)

CLAUDE_BIN = os.getenv("CLAUDE_BIN", os.path.expanduser("~/.local/bin/claude"))
CHAT_MODEL = os.getenv("CHAT_MODEL", "sonnet")
TIMEOUT_SECONDS = int(os.getenv("CHAT_TIMEOUT_SECONDS", "300"))


class ChatBody(BaseModel):
    message: str
    system_prompt: str | None = None
    session_id: str | None = None


def _build_command(body: ChatBody) -> list[str]:
    cmd = [
        CLAUDE_BIN,
        "-p",  # print mode: read the prompt from stdin, reply, exit
        "--model",
        CHAT_MODEL,
        "--tools",
        "",  # no tools at all: the assistant only sees the digest + question
        "--output-format",
        "json",
    ]
    if body.session_id:
        cmd += ["--resume", body.session_id]
    elif body.system_prompt:
        cmd += ["--system-prompt", body.system_prompt]
    return cmd


def run_claude(body: ChatBody) -> dict:
    """Invoke the CLI and normalize its JSON result to {reply, session_id}."""
    try:
        proc = subprocess.run(
            _build_command(body),
            input=body.message,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="assistant timed out") from exc

    if proc.returncode != 0:
        raise HTTPException(
            status_code=502, detail=f"claude CLI failed: {proc.stderr.strip()[:300]}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=502, detail="unparseable CLI output") from exc
    if data.get("is_error"):
        raise HTTPException(status_code=502, detail=str(data.get("result", "unknown error"))[:300])
    return {"reply": data.get("result", ""), "session_id": data.get("session_id")}


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/chat")
def chat(body: ChatBody) -> dict:
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="empty message")
    return run_claude(body)
