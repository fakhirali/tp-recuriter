"""A deliberately small FastHTML front end for the customer service application conversation."""

import asyncio
import os
import secrets
import time
import uuid
from datetime import datetime

import httpx
from dotenv import load_dotenv
from fasthtml.common import *
from loguru import logger
from pipecat.transports.daily.transport import DailyParams, DailyTransport
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse, Response

from bot import SESSION_SECONDS, run_bot, setup_logging, stop_logging
from bot_live import run_bot as run_live_bot
from bot_live import setup_logging as setup_live_logging
from call_store import load_call, load_calls, read_log, save_call
from costs import log_call_cost
from recordings import fetch_room_recording, recording_started, saved_recording
from scoring import score_interview
from transcript import CallRecord

load_dotenv()

app, rt = fast_app()

SESSIONS: dict[str, dict] = {}
RESULTS: dict[str, dict] = {}

# A double tap, a refresh, or a browser retry must not create a second room and
# a second bot. Reuse an active session for this browser, and debounce the
# first request by client address before the cookie exists.
START_DEBOUNCE_SECONDS = 15
START_LOCK = asyncio.Lock()
RECENT_STARTS: dict[str, tuple[float, str]] = {}

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
if not ADMIN_TOKEN:
    ADMIN_TOKEN = secrets.token_urlsafe(24)
    logger.warning(
        "ADMIN_TOKEN is unset; the call viewer is at "
        f"/admin/calls/{ADMIN_TOKEN} and will change on restart"
    )

# Matches the Daily room expiry, so a call that never ends cannot hold memory.
ROOM_TTL_SECONDS = 3600


@rt("/health")
def health():
    return {"status": "ok", "sessions": len(SESSIONS)}

STYLE = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh;
  background: radial-gradient(circle at 50% 0%, #1c2b55 0%, #0a0e1a 55%, #070910 100%);
  color: #eef2ff; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
}
main.container { display: grid; place-items: center; min-height: 100vh; padding: 20px; }
.card {
  width: min(560px, 100%); padding: 32px; border-radius: 28px;
  background: rgba(17, 24, 44, 0.9); border: 1px solid rgba(255,255,255,0.08);
  box-shadow: 0 30px 80px rgba(0,0,0,0.45); text-align: center;
}
.orb {
  width: 92px; height: 92px; margin: 0 auto 22px; border-radius: 50%;
  background: radial-gradient(circle at 35% 30%, #b7e4ff, #5b8cff 42%, #7a4dff 70%, #2a1a5e);
  box-shadow: 0 0 40px rgba(110, 150, 255, 0.55), inset 0 0 25px rgba(255,255,255,0.25);
  animation: breathe 3.2s ease-in-out infinite;
}
@keyframes breathe {
  0%, 100% { transform: scale(0.94); box-shadow: 0 0 30px rgba(110,150,255,0.4); }
  50% { transform: scale(1.04); box-shadow: 0 0 55px rgba(130,170,255,0.7); }
}
h1 { margin: 0 0 10px; font-size: 1.6rem; letter-spacing: -0.02em; }
p { line-height: 1.55; color: #b9c3dd; margin: 10px 0; }
.muted { font-size: 0.85rem; color: #7f8aa8; }
form { margin-top: 22px; }
button, .button {
  display: inline-block; width: 100%; border: 0; border-radius: 14px;
  padding: 15px 20px; font-size: 1rem; font-weight: 650;
  color: #081021; background: linear-gradient(135deg, #9ed8ff, #7e9bff);
  cursor: pointer; text-decoration: none;
}
button:hover, .button:hover { filter: brightness(1.06); }
a { color: #9ec5ff; }

/* call screen */
.call-shell {
  min-height: 100svh; display: flex; flex-direction: column;
  padding: max(18px, env(safe-area-inset-top)) 18px max(18px, env(safe-area-inset-bottom));
  overflow: hidden;
}
.topbar { display: flex; align-items: center; justify-content: space-between; }
.timer {
  font-variant-numeric: tabular-nums; font-size: 0.9rem; color: #c8d2ea;
  background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.08);
  border-radius: 999px; padding: 7px 12px;
}
.chip {
  width: auto; padding: 8px 14px; font-size: 0.82rem; color: #dfe7ff;
  background: rgba(255,255,255,0.07); border: 1px solid rgba(255,255,255,0.1);
  border-radius: 999px;
}
.chip.muted { color: #ffb4b4; border-color: rgba(255,120,120,0.3); }
.live { display: flex; flex-direction: column; flex: 1; min-height: 0; }
.stage { flex: 1; display: grid; place-content: center; justify-items: center; text-align: center; gap: 6px; }
.orb-wrap { position: relative; display: grid; place-items: center; width: 190px; height: 190px; margin-bottom: 14px; }
.orb-wrap .orb { width: 132px; height: 132px; margin: 0; animation: breathe 3.2s ease-in-out infinite; }
.ring {
  position: absolute; inset: 0; border-radius: 50%;
  border: 1px solid rgba(130,170,255,0.22);
  animation: ring 3.2s ease-in-out infinite;
}
@keyframes ring {
  0%, 100% { transform: scale(0.82); opacity: 0.3; }
  50% { transform: scale(1); opacity: 0.8; }
}
.orb.interviewer {
  animation-duration: 1.1s;
  box-shadow: 0 0 65px rgba(130, 170, 255, 0.75), inset 0 0 25px rgba(255,255,255,0.3);
}
.orb.error { background: radial-gradient(circle at 35% 30%, #ffd4d4, #ff6b6b 45%, #8a1f2d 75%); box-shadow: 0 0 40px rgba(255, 100, 100, 0.4); animation: none; }
.role { font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.14em; color: #7f8aa8; margin: 0; }
.status { min-height: 26px; font-size: 0.95rem; color: #c8d2ea; margin-top: 10px; }
.controls { display: flex; justify-content: center; padding: 8px 0 4px; }
.ghost {
  width: auto; padding: 11px 18px; color: #c8d2ea; background: transparent;
  border: 1px solid rgba(255,255,255,0.14); border-radius: 999px; font-size: 0.85rem;
}
.ghost:hover { background: rgba(255,255,255,0.06); }
.sound {
  position: fixed; left: 50%; bottom: 78px; transform: translateX(-50%);
  width: auto; padding: 10px 16px; font-size: 0.85rem; border-radius: 999px;
}
.done { flex: 1; display: grid; place-content: center; justify-items: center; text-align: center; padding: 24px; }
.done .orb { width: 92px; height: 92px; margin-bottom: 22px; }
.done .button { width: min(320px, 100%); }
.result-card { width: min(680px, 100%); text-align: left; }
.result-card h1 { text-align: center; }
.result-card > p { text-align: center; }
.feedback { margin: 18px 0; }
.feedback.loading { text-align: center; color: #7f8aa8; padding: 30px 0; }
.summary { color: #dfe7ff; }
.score-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 18px 0; }
.score { padding: 16px; border-radius: 18px; background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.09); }
.score-value { font-size: 2rem; line-height: 1; font-weight: 750; color: #9ed8ff; }
.score h3 { margin: 6px 0 4px; font-size: 0.9rem; }
.score .muted { margin: 0; font-size: 0.8rem; }
.pace-badge { display: inline-block; margin-top: 7px; padding: 4px 9px; border-radius: 999px; font-size: 0.68rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; background: rgba(158,216,255,0.12); color: #9ed8ff; }
.pace-badge.good { color: #9ef0c0; background: rgba(120,255,180,0.12); }
.pace-badge.too-fast, .pace-badge.a-little-fast { color: #ffd27f; background: rgba(255,210,127,0.12); }
.pace-badge.too-slow, .pace-badge.a-little-slow { color: #ffb4b4; background: rgba(255,120,120,0.12); }
.tips { margin-top: 8px; }
.tip { border-top: 1px solid rgba(255,255,255,0.09); padding: 14px 0; }
.tip h4 { margin: 0 0 6px; }
.quote { color: #9ec5ff; font-style: italic; }
.small { font-size: 0.75rem; }
@media (max-width: 480px) { .score-grid { grid-template-columns: 1fr; } }
[hidden] { display: none !important; }
"""

ADMIN_STYLE = """
main.admin {
  display: block; min-height: 100vh; max-width: 1200px; margin: 0 auto;
  padding: 34px min(5vw, 54px) 60px;
}
main.admin h1 { font-size: 1.9rem; margin-bottom: 6px; }
main.admin h2 { font-size: 1.1rem; margin: 0 0 12px; letter-spacing: -0.01em; }
main.admin h3 { font-size: 0.95rem; margin: 18px 0 8px; }
.admin-nav { display: flex; justify-content: space-between; gap: 12px; margin-bottom: 24px; font-size: 0.85rem; }
.admin-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 20px 0 26px; }
.admin-stat { padding: 16px; border-radius: 18px; background: rgba(17,24,44,0.82); border: 1px solid rgba(255,255,255,0.08); }
.admin-stat strong { display: block; font-size: 1.45rem; color: #9ed8ff; letter-spacing: -0.02em; }
.admin-stat span { font-size: 0.76rem; color: #7f8aa8; text-transform: uppercase; letter-spacing: 0.08em; }
.table-wrap { overflow-x: auto; border-radius: 20px; border: 1px solid rgba(255,255,255,0.08); background: rgba(17,24,44,0.72); }
table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
th, td { padding: 12px 14px; text-align: left; border-bottom: 1px solid rgba(255,255,255,0.07); vertical-align: top; }
th { color: #7f8aa8; font-size: 0.7rem; font-weight: 650; text-transform: uppercase; letter-spacing: 0.09em; white-space: nowrap; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover td { background: rgba(255,255,255,0.035); }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.82rem; }
.admin-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 18px; margin: 20px 0; }
.panel { padding: 20px; border-radius: 20px; background: rgba(17,24,44,0.78); border: 1px solid rgba(255,255,255,0.08); }
.panel dl { display: grid; grid-template-columns: minmax(120px, 0.8fr) 1.2fr; gap: 8px 14px; margin: 0; font-size: 0.86rem; }
.panel dt { color: #7f8aa8; }
.panel dd { margin: 0; color: #dfe7ff; overflow-wrap: anywhere; }
.transcript { margin-top: 8px; }
.turn { padding: 12px 0; border-top: 1px solid rgba(255,255,255,0.07); }
.turn:first-child { border-top: 0; }
.turn-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 4px; }
.turn-who { font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.1em; }
.turn.candidate .turn-who { color: #9ed8ff; }
.turn.interviewer .turn-who { color: #c3a6ff; }
.turn-when { color: #6f7a96; font-size: 0.72rem; font-variant-numeric: tabular-nums; }
.turn p { margin: 0; color: #dfe7ff; }
.empty { padding: 42px 20px; text-align: center; }
.admin-table-link { color: #9ec5ff; text-decoration: none; }
.admin-table-link:hover { text-decoration: underline; }
"""

STYLE += ADMIN_STYLE


def page(*content, title: str = "Customer service application", main_cls: str = "container"):
    return (
        Title(title),
        Link(rel="icon", type="image/svg+xml", href="/static/favicon.svg"),
        Link(rel="icon", type="image/x-icon", href="/static/favicon.ico"),
        Link(rel="apple-touch-icon", href="/static/apple-touch-icon.png"),
        Meta(name="theme-color", content="#0a0e1a"),
        Style(STYLE),
        Main(*content, cls=main_cls),
    )


def landing(action, mode: str = "live"):
    mode_note = {
        "live": "Live speech-to-speech conversation",
        "cascade": "Chained pipeline: Deepgram → GPT-6-Luna → ElevenLabs",
    }.get(mode, "")
    return page(
        Div(
            Div(cls="orb"),
            H1("Customer service application"),
            P(
                "We would like to know more about you regarding the customer service "
                "application. Chris asks a few questions about your experience and how "
                "you would help health insurance members."
            ),
            P("Find a quiet spot if you can.", cls="muted"),
            P(
                "Your browser will ask for microphone access when the call starts.",
                cls="muted",
            ),
            Form(
                Button("Tell us about you", type="submit"),
                action=action,
                method="post",
                onsubmit=(
                    "const button=this.querySelector('button');"
                    "if(button){button.disabled=true;button.textContent='Starting…';}"
                ),
            ),
            P(mode_note, cls="muted") if mode_note else "",
            cls="card",
        )
    )


@rt
def index():
    # The live speech-to-speech model is the default. The cascade is at
    # /cascade for comparison and debugging.
    return landing(start.to(), "live")


@rt
def live():
    return landing(live_start.to(), "live")


@rt
def cascade():
    return landing(cascade_start.to(), "cascade")


async def create_daily_session() -> dict:
    api_key = os.environ["DAILY_API_KEY"]
    api_url = os.getenv("DAILY_API_URL", "https://api.daily.co/v1")
    headers = {"Authorization": f"Bearer {api_key}"}
    name = f"tp-{uuid.uuid4().hex[:10]}"
    exp = int(time.time()) + ROOM_TTL_SECONDS

    async with httpx.AsyncClient(timeout=20) as client:
        room_response = await client.post(
            f"{api_url}/rooms",
            headers=headers,
            json={
                "name": name,
                "properties": {
                    "exp": exp,
                    # Allow audio-only recording. The recording itself is
                    # started from the server once the candidate is in the
                    # room; Daily's start_cloud_recording token flag is only
                    # honoured for the plain "cloud" mode.
                    "enable_recording": "cloud-audio-only",
                    "max_participants": 2,
                },
            },
        )
        room_response.raise_for_status()
        room = room_response.json()

        candidate_response = await client.post(
            f"{api_url}/meeting-tokens",
            headers=headers,
            json={
                "properties": {
                    "room_name": name,
                    "user_name": "Candidate",
                    "exp": exp,
                }
            },
        )
        candidate_response.raise_for_status()

        bot_response = await client.post(
            f"{api_url}/meeting-tokens",
            headers=headers,
            json={"properties": {"room_name": name, "user_name": "Chris", "exp": exp}},
        )
        bot_response.raise_for_status()

    return {
        "room_name": name,
        "room_url": room["url"],
        "candidate_url": f"{room['url']}?t={candidate_response.json()['token']}",
        "bot_token": bot_response.json()["token"],
    }


async def expire_session(session_id: str, task: asyncio.Task) -> None:
    """Cancel a call that outlives its room, e.g. a tab closed before joining."""
    await asyncio.sleep(ROOM_TTL_SECONDS)
    if not task.done():
        logger.warning(f"Session {session_id} hit the room TTL; cancelling")
        task.cancel()


async def monitor_session(session_id: str, task: asyncio.Task) -> None:
    """Cancel the bot when its Daily room disappears, however it went away."""
    session = SESSIONS.get(session_id)
    if not session:
        return

    api_key = os.environ["DAILY_API_KEY"]
    api_url = os.getenv("DAILY_API_URL", "https://api.daily.co/v1")
    headers = {"Authorization": f"Bearer {api_key}"}

    while not task.done():
        await asyncio.sleep(15)
        if task.done():
            return
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(
                    f"{api_url}/rooms/{session['room_name']}", headers=headers
                )
        except Exception:
            continue
        if response.status_code == 404:
            logger.info(f"Room {session['room_name']} is gone; ending session {session_id}")
            task.cancel()
            return


def _log_file(session: dict) -> str | None:
    path = getattr(session.get("log_sink"), "path", None)
    return str(path) if path else None


async def _with_session_logs(room_name: str | None, work) -> None:
    """Run one follow-up task with logs tagged to the session."""
    with logger.contextualize(session=room_name):
        await work


async def capture_recording(session_id: str, session: dict) -> None:
    """Download the Daily recording once the call has finished."""
    room_name = session.get("room_name")
    if not room_name or not recording_started(room_name):
        return
    path = await fetch_room_recording(room_name, session_id)
    if not path:
        return
    session["recording_file"] = str(path)
    save_call(session_id, session, _log_file(session))
    logger.info(f"Attached recording to UI session {session_id}")


async def score_session(session_id: str, session: dict) -> None:
    """Score as soon as the call ends, not when the result page is opened."""
    record = session.get("record")
    if record is None:
        stop_logging(session["log_sink"])
        return
    record.finish()
    try:
        session["feedback"] = await score_interview(record)
        logger.info(f"Scored UI session {session_id}")
    finally:
        # Include the scorer's tokens in the call's final cost. This runs even
        # if scoring fails, so a broken scorer cannot hide the call's cost.
        try:
            session["cost"] = log_call_cost(
                record, session.get("mode", "cascade"), session_id
            )
            save_call(session_id, session, _log_file(session))
        finally:
            # Keep the per-call log open through scoring so it contains both
            # the transcript and the final CALL COST line.
            stop_logging(session["log_sink"])


def end_session(session_id: str, task: asyncio.Task) -> None:
    """Drop the session and its log sink once the bot task finishes."""
    session = SESSIONS.pop(session_id, None)
    if session is None:
        return

    for key in ("expiry", "monitor"):
        watcher = session.get(key)
        if watcher and not watcher.done():
            watcher.cancel()

    if not task.cancelled() and (error := task.exception()):
        logger.opt(exception=error).error(f"Session {session_id} failed")

    record = session.get("record")
    if record:
        record.finish()
    RESULTS[session_id] = session
    room_name = session.get("room_name")
    if record:
        # Make the call visible immediately; scoring replaces this archive
        # with the scored and costed version when it finishes.
        save_call(session_id, session, _log_file(session))
        session["scoring_task"] = asyncio.create_task(
            _with_session_logs(room_name, score_session(session_id, session))
        )
        if room_name and recording_started(room_name):
            session["recording_task"] = asyncio.create_task(
                _with_session_logs(room_name, capture_recording(session_id, session))
            )
    else:
        stop_logging(session["log_sink"])

    logger.info(f"Ended UI session {session_id}")


def _client_key(request: Request) -> str:
    """Identify a browser before its session cookie exists."""
    cookie = request.cookies.get("tp_session")
    if cookie:
        return f"cookie:{cookie}"
    forwarded = request.headers.get("x-forwarded-for", "")
    host = forwarded.split(",")[0].strip()
    if not host and request.client:
        host = request.client.host
    return f"ip:{host}"


def _reuse_session(request: Request, mode: str) -> str | None:
    """Return an active session to reuse instead of creating another."""
    candidates = [request.cookies.get("tp_session", "")]
    recent = RECENT_STARTS.get(_client_key(request))
    if recent and time.time() - recent[0] < START_DEBOUNCE_SECONDS:
        candidates.append(recent[1])
    for session_id in candidates:
        if not session_id:
            continue
        existing = SESSIONS.get(session_id)
        if (
            existing
            and existing.get("mode") == mode
            and not existing["task"].done()
        ):
            return session_id
    return None


def _remember_start(request: Request, session_id: str) -> None:
    now = time.time()
    RECENT_STARTS[_client_key(request)] = (now, session_id)
    if len(RECENT_STARTS) > 256:
        for key, (stamp, _) in list(RECENT_STARTS.items()):
            if now - stamp > START_DEBOUNCE_SECONDS:
                RECENT_STARTS.pop(key, None)


async def start_session(mode: str, request: Request):
    existing = _reuse_session(request, mode)
    if existing:
        logger.info(f"Reusing active {mode} session for {_client_key(request)}")
        return Redirect(call.to(session_id=existing))

    async with START_LOCK:
        existing = _reuse_session(request, mode)
        if existing:
            logger.info(f"Reusing active {mode} session for {_client_key(request)}")
            return Redirect(call.to(session_id=existing))

        session = await create_daily_session()
        session_id = uuid.uuid4().hex

        if mode == "live":
            session["log_sink"] = setup_live_logging(session["room_url"])
            runner = run_live_bot
        else:
            session["log_sink"] = setup_logging(session["room_url"])
            runner = run_bot

        transport = DailyTransport(
            session["room_url"],
            session["bot_token"],
            "Chris",
            params=DailyParams(audio_in_enabled=True, audio_out_enabled=True),
        )
        record = CallRecord()
        session["record"] = record
        task = asyncio.create_task(runner(transport, session["room_url"], record))
        session["task"] = task
        session["mode"] = mode
        SESSIONS[session_id] = session
        session["expiry"] = asyncio.create_task(expire_session(session_id, task))
        session["monitor"] = asyncio.create_task(monitor_session(session_id, task))
        task.add_done_callback(lambda finished: end_session(session_id, finished))
        logger.info(f"Started {mode} UI session {session_id} in {session['room_name']}")
        _remember_start(request, session_id)

        response = RedirectResponse(call.to(session_id=session_id), status_code=303)
        response.set_cookie(
            "tp_session",
            session_id,
            max_age=ROOM_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return response


@rt("/start")
async def start(request: Request):
    # Default entrypoint: the live speech-to-speech build.
    return await start_session("live", request)


@rt("/live/start")
async def live_start(request: Request):
    return await start_session("live", request)


@rt("/cascade/start")
async def cascade_start(request: Request):
    return await start_session("cascade", request)





@rt
def call(session_id: str = ""):
    session = SESSIONS.get(session_id)
    if not session:
        return Redirect(index.to())

    return page(
        Script(src="https://unpkg.com/@daily-co/daily-js"),
        Div(
            id="call-config",
            hidden=True,
            **{
                "data-room-url": session["candidate_url"],
                "data-status-url": status.to(session_id=session_id),
                "data-session-seconds": str(SESSION_SECONDS),
            },
        ),
        Div(
            Div(
                Div("5:00", id="timer", cls="timer", aria_label="Time remaining"),
                Button("Mute", id="mute", cls="chip", type="button"),
                cls="topbar",
            ),
            Div(
                Div(Div(cls="orb", id="orb"), Div(cls="ring"), cls="orb-wrap"),
                H1("Chris"),
                P("Application conversation", cls="role"),
                P("Connecting…", id="status", cls="status", aria_live="polite"),
                cls="stage",
            ),
            Div(
                Button("End conversation", id="end", cls="ghost", type="button"),
                cls="controls",
            ),
            Button(
                "Tap to hear Chris", id="sound", cls="sound", type="button", hidden=True
            ),
            cls="live",
            id="live",
        ),
        Div(
            Div(cls="orb"),
            H1("Thanks — that's everything"),
            P("Your application conversation is complete.", cls="muted"),
            P("Chris has finished the conversation.", id="done-status", cls="status"),
            A("See your feedback", href=result.to(session_id=session_id), cls="button"),
            cls="done",
            id="done",
            hidden=True,
        ),
        Script(src="/static/call.js"),
        title="Chris — customer service application",
        main_cls="call-shell",
    )


def feedback_view(feedback: dict, retry: bool = True, retry_href: str = "/"):
    scores = feedback.get("scores") or []
    tips = feedback.get("tips") or []
    summary = feedback.get("summary") or "Here is what stood out."
    measurements = feedback.get("measurements") or {}
    pace_label = feedback.get("pace_label") or ""

    def score_card(score: dict):
        badge = ""
        if score.get("key") == "pace" and pace_label:
            wpm = measurements.get("words_per_minute")
            text = f"{pace_label} · {float(wpm):.0f} wpm" if wpm else pace_label
            badge = Div(text, cls=f"pace-badge {pace_label.replace(' ', '-')}")
        return Div(
            Div(f"{float(score['score']):.1f}", cls="score-value"),
            H3(score["label"]),
            badge,
            P(score.get("note") or "", cls="muted"),
            cls="score",
        )

    score_cards = [score_card(score) for score in scores]
    measured_bits = []
    if measurements.get("candidate_words") is not None:
        measured_bits.append(f"{measurements['candidate_words']} words")
    if measurements.get("candidate_speech_seconds"):
        measured_bits.append(f"{measurements['candidate_speech_seconds']}s speech")
    if measurements.get("words_per_minute"):
        measured_bits.append(f"{measurements['words_per_minute']} wpm")
    if measurements.get("filler_count") is not None:
        measured_bits.append(f"{measurements['filler_count']} fillers")
    if measurements.get("long_pause_count") is not None:
        measured_bits.append(f"{measurements['long_pause_count']} long pauses")
    measured = (
        P("Measured from this conversation: " + " · ".join(measured_bits), cls="muted small")
        if measured_bits
        else ""
    )

    tip_cards = [
        Div(
            H4(tip["title"]),
            P(tip["detail"]),
            P(f"“{tip['quote']}”", cls="quote") if tip.get("quote") else "",
            cls="tip",
        )
        for tip in tips
    ]

    return Div(
        P(summary, cls="summary"),
        measured,
        Div(*score_cards, cls="score-grid") if score_cards else "",
        H3("What to try next") if tip_cards else "",
        Div(*tip_cards, cls="tips") if tip_cards else "",
        P(
            "Based on your transcript and timing. We do not score accent.",
            cls="muted small",
        ),
        A("Try again", href=retry_href, cls="button", style="margin-top:18px;")
        if retry
        else "",
        cls="feedback",
    )


@rt
def result(session_id: str = ""):
    session = SESSIONS.get(session_id) or RESULTS.get(session_id)
    if not session:
        return Redirect(index.to())

    return page(
        Div(
            Div(cls="orb"),
            H1("Your application feedback"),
            P("Here is how you came across, with a few things to try next.", cls="muted"),
            Div(
                "Scoring your conversation…",
                id="feedback",
                cls="feedback loading",
                hx_get=score.to(session_id=session_id),
                hx_trigger="load",
                hx_swap="outerHTML",
            ),
            cls="card result-card",
        ),
        title="Your feedback",
    )


@rt
async def score(session_id: str = ""):
    session = SESSIONS.get(session_id) or RESULTS.get(session_id)
    if not session:
        return Div("This application conversation is no longer available.", cls="feedback")

    scoring_task = session.get("scoring_task")
    if scoring_task:
        try:
            await scoring_task
        except Exception as error:
            logger.opt(exception=error).warning(f"Scoring task failed for {session_id}")

    if not session.get("feedback"):
        record = session.get("record")
        if record is None:
            return Div("We could not find a transcript for this conversation.", cls="feedback")
        record.finish()
        session["feedback"] = await score_interview(record)
        logger.info(f"Scored UI session {session_id}")

    retry_href = "/cascade" if session.get("mode") == "cascade" else "/"
    return feedback_view(session["feedback"], retry_href=retry_href)


@rt
async def status(session_id: str = ""):
    session = SESSIONS.get(session_id)
    if not session:
        return {"ended": True}

    task = session.get("task")
    if task and task.done():
        return {"ended": True}

    api_key = os.environ["DAILY_API_KEY"]
    api_url = os.getenv("DAILY_API_URL", "https://api.daily.co/v1")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                f"{api_url}/rooms/{session['room_name']}",
                headers={"Authorization": f"Bearer {api_key}"},
            )
        return {"ended": response.status_code == 404}
    except Exception:
        return {"ended": False}


COST_LABELS = (
    ("llm_usd", "Chris LLM"),
    ("scoring_usd", "Scoring LLM"),
    ("tts_usd", "ElevenLabs TTS"),
    ("stt_usd", "Deepgram Flux"),
    ("daily_usd", "Daily audio"),
    ("recording_usd", "Daily recording"),
    ("live_usd", "GPT-Live voice"),
)


def _admin_ok(token: str) -> bool:
    if not ADMIN_TOKEN:
        return False
    try:
        return secrets.compare_digest(token, ADMIN_TOKEN)
    except TypeError:
        return False


def _admin_denied() -> Response:
    return Response(
        "Not found", status_code=404, headers={"X-Robots-Tag": "noindex, nofollow"}
    )


def _admin_page(*content, title: str = "Call log"):
    return (
        Meta(name="robots", content="noindex, nofollow"),
        *page(*content, title=title, main_cls="admin"),
    )


def _fmt_money(value) -> str:
    try:
        return f"${float(value):.4f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_seconds(value) -> str:
    try:
        total = float(value)
    except (TypeError, ValueError):
        return "—"
    if total < 60:
        return f"{total:.0f}s"
    return f"{int(total // 60)}m {int(total % 60):02d}s"


def _fmt_latency(value) -> str:
    """Latency needs sub-second precision; whole seconds would hide most of it."""
    try:
        return f"{float(value):.2f}s"
    except (TypeError, ValueError):
        return "—"


def _fmt_when(value) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


def _fmt_turn_time(call: dict, turn: dict) -> str:
    try:
        offset = max(
            0.0, float(turn.get("at")) - float(call.get("started_at_epoch"))
        )
    except (TypeError, ValueError):
        return ""
    return f"{int(offset // 60)}:{int(offset % 60):02d}"


def _timing_rows(metadata: dict) -> list:
    rows = [
        ("Call duration (end-to-end)", _fmt_seconds(metadata.get("duration_seconds"))),
        ("Response latency p50", _fmt_latency(metadata.get("response_latency_p50_seconds"))),
        ("Response latency p95", _fmt_latency(metadata.get("response_latency_p95_seconds"))),
        ("Response latency max", _fmt_latency(metadata.get("response_latency_max_seconds"))),
        ("Response latency average", _fmt_latency(metadata.get("response_latency_avg_seconds"))),
        ("Measured responses", metadata.get("response_latency_count", 0)),
        ("Candidate turns", metadata.get("candidate_turns", "—")),
        ("Candidate words", metadata.get("candidate_words", "—")),
        ("Candidate speech", _fmt_seconds(metadata.get("candidate_speech_seconds"))),
        ("Words per minute", metadata.get("words_per_minute", "—")),
        ("Timing source", metadata.get("timing_source", "—")),
        ("Filler words", metadata.get("filler_count", "—")),
        ("Fillers per minute", metadata.get("filler_rate_per_minute", "—")),
        ("Long pauses", metadata.get("long_pause_count", "—")),
        ("Longest pause", _fmt_seconds(metadata.get("longest_pause_seconds"))),
    ]
    return [part for label, value in rows for part in (Dt(label), Dd(str(value)))]


def _usage_rows(call: dict) -> list:
    usage = call.get("usage") or {}
    scoring = call.get("scoring_usage") or {}
    rows = [
        ("Chris prompt tokens", usage.get("llm_prompt_tokens", 0)),
        ("Chris completion tokens", usage.get("llm_completion_tokens", 0)),
        ("Cached input tokens", usage.get("llm_cached_tokens", 0)),
        ("Cache-write tokens", usage.get("llm_cache_write_tokens", 0)),
        ("TTS characters", usage.get("tts_characters", 0)),
        ("STT audio", _fmt_seconds(usage.get("stt_seconds"))),
        ("Scoring prompt tokens", scoring.get("llm_prompt_tokens", 0)),
        ("Scoring completion tokens", scoring.get("llm_completion_tokens", 0)),
    ]
    return [part for label, value in rows for part in (Dt(label), Dd(str(value)))]


def _call_rows(calls: list[dict], token: str) -> list:
    rows = []
    for call in calls:
        cost = call.get("cost") or {}
        metadata = call.get("metadata") or {}
        session_id = call.get("session_id", "")
        rows.append(
            Tr(
                Td(
                    A(
                        _fmt_when(call.get("started_at")),
                        href=f"/admin/calls/{token}/{session_id}",
                        cls="admin-table-link",
                    )
                ),
                Td(call.get("mode", "—")),
                Td(call.get("room_name") or "—"),
                Td(_fmt_seconds(call.get("duration_seconds")), cls="num"),
                Td(_fmt_latency(metadata.get("response_latency_p95_seconds")), cls="num"),
                Td(str(metadata.get("candidate_turns", "—")), cls="num"),
                Td(str(metadata.get("candidate_words", "—")), cls="num"),
                Td(_fmt_money(cost.get("total_usd")), cls="num"),
            )
        )
    return rows


@rt("/admin/calls/{token}")
def admin_calls(token: str):
    if not _admin_ok(token):
        return _admin_denied()

    calls = load_calls()
    total_cost = sum(
        float((call.get("cost") or {}).get("total_usd") or 0) for call in calls
    )
    total_seconds = sum(float(call.get("duration_seconds") or 0) for call in calls)

    return _admin_page(
        Div(
            A("← Customer service app", href="/"),
            Span("Admin", cls="muted"),
            cls="admin-nav",
        ),
        H1("Call log"),
        P("Every finished application conversation, newest first.", cls="muted"),
        Div(
            Div(Strong(str(len(calls))), Span("calls"), cls="admin-stat"),
            Div(Strong(_fmt_seconds(total_seconds)), Span("total time"), cls="admin-stat"),
            Div(Strong(_fmt_money(total_cost)), Span("estimated cost"), cls="admin-stat"),
            Div(
                Strong(_fmt_money(total_cost / len(calls) if calls else 0)),
                Span("average call"),
                cls="admin-stat",
            ),
            cls="admin-stats",
        ),
        Div(
            Table(
                Thead(
                    Tr(
                        Th("Started"),
                        Th("Mode"),
                        Th("Room"),
                        Th("Duration", cls="num"),
                        Th("p95 latency", cls="num"),
                        Th("Turns", cls="num"),
                        Th("Words", cls="num"),
                        Th("Cost", cls="num"),
                    )
                ),
                Tbody(*_call_rows(calls, token)),
            )
            if calls
            else Div(P("No finished calls yet."), cls="empty"),
            cls="table-wrap",
        ),
        title="Call log",
    )


@rt("/admin/calls/{token}/{session_id}")
def admin_call(token: str, session_id: str):
    if not _admin_ok(token):
        return _admin_denied()

    call = load_call(session_id)
    if call is None:
        return _admin_denied()

    metadata = call.get("metadata") or {}
    cost = call.get("cost") or {}
    feedback = call.get("feedback")
    recording = saved_recording(session_id)

    transcript = [
        Div(
            Div(
                Span(
                    "Chris" if turn.get("role") == "interviewer" else "Candidate",
                    cls="turn-who",
                ),
                Span(_fmt_turn_time(call, turn), cls="turn-when"),
                cls="turn-head",
            ),
            P(turn.get("text", "")),
            cls=f"turn {turn.get('role', '')}",
        )
        for turn in call.get("turns") or []
    ]

    cost_rows = [
        Tr(Td(label), Td(_fmt_money(cost.get(key)), cls="num"))
        for key, label in COST_LABELS
        if cost.get(key) is not None
    ]
    if cost:
        cost_rows.append(
            Tr(
                Td(Strong("Total")),
                Td(Strong(_fmt_money(cost.get("total_usd"))), cls="num"),
            )
        )

    return _admin_page(
        Div(
            A("← All calls", href=f"/admin/calls/{token}"),
            A("Customer service app", href="/"),
            cls="admin-nav",
        ),
        H1("Call detail"),
        P(
            f"{_fmt_when(call.get('started_at'))} · {call.get('mode', '—')} · "
            f"room {call.get('room_name') or '—'} · {call.get('session_id', '')}",
            cls="muted mono",
        ),
        Div(
            Div(
                Strong(_fmt_seconds(call.get("duration_seconds"))),
                Span("duration"),
                cls="admin-stat",
            ),
            Div(
                Strong(str(metadata.get("candidate_words", "—"))),
                Span("candidate words"),
                cls="admin-stat",
            ),
            Div(
                Strong(str(metadata.get("words_per_minute", "—"))),
                Span("words / minute"),
                cls="admin-stat",
            ),
            Div(
                Strong(_fmt_money(cost.get("total_usd"))),
                Span("estimated cost"),
                cls="admin-stat",
            ),
            cls="admin-stats",
        ),
        Div(
            Div(
                H2("Scores"),
                feedback_view(feedback, retry=False)
                if feedback
                else P("Scoring did not finish for this call.", cls="muted"),
                cls="panel",
            ),
            Div(
                H2("Cost"),
                Table(Tbody(*cost_rows))
                if cost_rows
                else P("Cost was not recorded for this call.", cls="muted"),
                cls="panel",
            ),
            cls="admin-grid",
        ),
        Div(
            Div(H2("Timing"), Dl(*_timing_rows(metadata)), cls="panel"),
            Div(H2("Usage"), Dl(*_usage_rows(call)), cls="panel"),
            cls="admin-grid",
        ),
        Div(
            H2("Recording"),
            Audio(
                controls=True,
                src=f"/admin/calls/{token}/{session_id}/recording",
                style="width:100%;margin:8px 0;",
            )
            if recording
            else P(
                "No audio recording was saved for this call.",
                cls="muted",
            ),
            A(
                "Download audio →",
                href=f"/admin/calls/{token}/{session_id}/recording",
                download=recording.name,
            )
            if recording
            else "",
            cls="panel",
        ),
        Div(
            H2("Transcript"),
            Div(*transcript, cls="transcript")
            if transcript
            else P("No transcript was recorded.", cls="muted"),
            cls="panel",
        ),
        Div(
            H2("Raw log"),
            P(
                "The full Pipecat session log, including per-turn latency and "
                "service metrics.",
                cls="muted",
            ),
            A(
                "Open raw session log →",
                href=f"/admin/calls/{token}/{session_id}/log",
                target="_blank",
                rel="noreferrer",
            )
            if call.get("log_file")
            else P("No log file was archived.", cls="muted"),
            cls="panel",
        ),
        title="Call detail",
    )


@rt("/admin/calls/{token}/{session_id}/recording")
def admin_call_recording(token: str, session_id: str):
    if not _admin_ok(token):
        return _admin_denied()

    path = saved_recording(session_id)
    if path is None:
        return PlainTextResponse(
            "No audio recording was saved for this call.",
            status_code=404,
            headers={"X-Robots-Tag": "noindex, nofollow"},
        )

    media_type = {
        ".m4a": "audio/mp4",
        ".mp4": "video/mp4",
        ".wav": "audio/wav",
        ".webm": "audio/webm",
    }.get(path.suffix, "application/octet-stream")
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name,
        headers={"X-Robots-Tag": "noindex, nofollow"},
    )


@rt("/admin/calls/{token}/{session_id}/log")
def admin_call_log(token: str, session_id: str):
    if not _admin_ok(token):
        return _admin_denied()

    call = load_call(session_id)
    if call is None:
        return _admin_denied()

    text = read_log(call)
    if text is None:
        return PlainTextResponse(
            "No log file was archived for this call.",
            status_code=404,
            headers={"X-Robots-Tag": "noindex, nofollow"},
        )
    return PlainTextResponse(
        text, headers={"X-Robots-Tag": "noindex, nofollow"}
    )


if __name__ == "__main__":
    serve(port=8000, reload=False)
