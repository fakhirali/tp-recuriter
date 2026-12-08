"""Persist finished calls so the admin viewer survives restarts."""

import json
import os
import re
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from transcript import CallRecord

ARCHIVE_DIR = Path(os.getenv("CALL_ARCHIVE_DIR", "logs/calls"))
LOG_ROOT = Path("logs")
SESSION_ID = re.compile(r"[a-f0-9]{32}")


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def save_call(
    session_id: str, session: dict, log_file: str | None = None
) -> Path | None:
    """Write or replace one call's transcript, timing, scores and cost."""
    record: CallRecord | None = session.get("record")
    if record is None:
        return None

    record.finish()
    metadata = record.metadata()
    payload = {
        "schema": 1,
        "session_id": session_id,
        "room_name": session.get("room_name", ""),
        "mode": session.get("mode", "cascade"),
        "started_at": _iso(record.started_at),
        "started_at_epoch": record.started_at,
        "ended_at": _iso(record.ended_at),
        "duration_seconds": metadata["duration_seconds"],
        "turns": [asdict(turn) for turn in record.turns],
        "metadata": metadata,
        "feedback": session.get("feedback"),
        "cost": session.get("cost") or record.cost,
        "usage": asdict(record.usage),
        "scoring_usage": asdict(record.scoring),
        "response_latencies": list(record.response_latencies),
        "recording_file": session.get("recording_file"),
        "log_file": log_file,
        "archived_at": _iso(time.time()),
    }

    path = ARCHIVE_DIR / f"{session_id}.json"
    temporary = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        temporary.replace(path)
        return path
    except OSError as error:
        logger.warning(f"Could not archive call {session_id}: {error}")
        return None


def load_calls() -> list[dict]:
    """Return every archived call, newest first."""
    if not ARCHIVE_DIR.is_dir():
        return []

    calls = []
    for path in ARCHIVE_DIR.glob("*.json"):
        if not SESSION_ID.fullmatch(path.stem):
            continue
        try:
            calls.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as error:
            logger.warning(f"Could not read {path}: {error}")
    calls.sort(key=lambda call: call.get("started_at_epoch") or 0, reverse=True)
    return calls


def load_call(session_id: str) -> dict | None:
    """Read one archived call by its session id."""
    if not SESSION_ID.fullmatch(session_id):
        return None
    path = ARCHIVE_DIR / f"{session_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as error:
        logger.warning(f"Could not read call {session_id}: {error}")
        return None


def read_log(call: dict) -> str | None:
    """Return the raw session log, but never read outside ``logs/``."""
    log_file = call.get("log_file")
    if not log_file:
        return None
    path = Path(log_file).resolve()
    try:
        if not path.is_relative_to(LOG_ROOT.resolve()) or not path.is_file():
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError as error:
        logger.warning(f"Could not read log {path}: {error}")
        return None
