"""Start a Daily audio recording and keep a local copy of it.

The room is created with ``enable_recording: "cloud-audio-only"``; the
recording itself is started from the server once the candidate is in the room.
Daily's ``start_cloud_recording`` token flag only works with the plain
``cloud`` mode, which is why it silently produced nothing before.
"""

import asyncio
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from loguru import logger


# Read these at call time: bot.py imports this module before load_dotenv(), so
# a module-level value would ignore .env when the app runs from the CLI.
def _recording_dir() -> Path:
    return Path(os.getenv("CALL_RECORDING_DIR", "logs/recordings"))


def _wait_seconds() -> int:
    return int(os.getenv("RECORDING_WAIT_SECONDS", "180"))


# Rooms where a recording start succeeded. The frontend consults this before
# polling Daily, so a room that never got a candidate costs no extra requests.
_STARTED: set[str] = set()


def _api_url() -> str:
    return os.getenv("DAILY_API_URL", "https://api.daily.co/v1").rstrip("/")


def _headers() -> dict[str, str] | None:
    api_key = os.getenv("DAILY_API_KEY")
    if not api_key:
        return None
    return {"Authorization": f"Bearer {api_key}"}


def recording_started(room_name: str) -> bool:
    """Whether this process successfully started a recording for the room."""
    return room_name in _STARTED


async def start_room_recording(room_name: str) -> bool:
    """Ask Daily to record the live room as audio only.

    The room is active once the candidate has joined, but Daily can take a
    moment to register that; a 404 is retried briefly. If audio-only is
    rejected, a plain cloud recording is tried so the call still has audio.
    """
    headers = _headers()
    if not headers or not room_name:
        return False

    last = None
    for recording_type in ("cloud-audio-only", "cloud"):
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.post(
                        f"{_api_url()}/rooms/{room_name}/recordings/start",
                        headers=headers,
                        json={"type": recording_type},
                    )
            except Exception as error:
                logger.warning(f"Could not start recording for {room_name}: {error}")
                return False

            last = response
            if response.status_code == 404 and attempt < 2:
                await asyncio.sleep(1)
                continue
            break
        if last is not None and last.status_code < 400:
            break

    if last is None or last.status_code >= 400:
        logger.warning(
            f"Could not start recording for {room_name}: "
            f"{last.status_code if last else 'no response'} "
            f"{last.text[:300] if last else ''}"
        )
        return False

    _STARTED.add(room_name)
    logger.info(f"Started audio recording for {room_name}")
    return True


async def stop_room_recording(room_name: str) -> None:
    """Stop recording before the room is deleted so Daily can finalize it."""
    headers = _headers()
    if not headers or not room_name:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                f"{_api_url()}/rooms/{room_name}/recordings/stop",
                headers=headers,
            )
        if response.status_code >= 400 and response.status_code != 404:
            logger.debug(
                f"Could not stop recording for {room_name}: "
                f"{response.status_code} {response.text[:200]}"
            )
    except Exception as error:
        logger.debug(f"Could not stop recording for {room_name}: {error}")


async def _find_finished(client: httpx.AsyncClient, room_name: str) -> dict | None:
    response = await client.get(
        f"{_api_url()}/recordings",
        headers=_headers(),
        params={"limit": 10, "room_name": room_name},
    )
    response.raise_for_status()
    for recording in response.json().get("data") or []:
        if recording.get("status") == "finished":
            return recording
        if recording.get("status") == "canceled":
            return None
    return None


async def fetch_room_recording(room_name: str, session_id: str) -> Path | None:
    """Wait for the room's audio recording, then download it under logs/."""
    headers = _headers()
    if not headers or not room_name:
        return None

    existing = saved_recording(session_id)
    if existing:
        return existing

    deadline = time.monotonic() + _wait_seconds()
    recording = None
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            while time.monotonic() < deadline:
                recording = await _find_finished(client, room_name)
                if recording:
                    break
                await asyncio.sleep(3)

            if not recording:
                logger.warning(f"No finished recording for {room_name}")
                return None

            link_response = await client.get(
                f"{_api_url()}/recordings/{recording['id']}/access-link",
                headers=headers,
            )
            link_response.raise_for_status()
            download_link = link_response.json()["download_link"]
            media = await client.get(download_link)
            media.raise_for_status()
    except Exception as error:
        logger.warning(f"Could not download recording for {room_name}: {error}")
        return None

    suffix = _suffix(download_link) or ".m4a"
    directory = _recording_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session_id}{suffix}"
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_bytes(media.content)
        temporary.replace(path)
    except OSError as error:
        logger.warning(f"Could not save recording {path}: {error}")
        return None

    logger.info(f"Saved recording for {room_name} to {path} ({len(media.content)} bytes)")
    return path


def _suffix(download_link: str) -> str:
    """Take the file extension Daily put in the signed link."""
    try:
        name = parse_qs(urlparse(download_link).query).get("dl", [""])[0]
        suffix = Path(name).suffix
        return suffix if suffix in {".m4a", ".mp4", ".wav", ".webm"} else ""
    except Exception:
        return ""


def saved_recording(session_id: str) -> Path | None:
    """Return an already-downloaded recording for a call, if there is one."""
    if not _is_session_id(session_id):
        return None
    directory = _recording_dir()
    for suffix in (".m4a", ".mp4", ".wav", ".webm"):
        path = directory / f"{session_id}{suffix}"
        if path.is_file():
            return path
    return None


def _is_session_id(session_id: str) -> bool:
    """Validate a session id before using it in a path."""
    return bool(re.fullmatch(r"[a-f0-9]{32}", session_id))
