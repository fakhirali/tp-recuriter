"""A deliberately small FastHTML front end for the practice interview."""

import asyncio
import os
import time
import uuid

import httpx
from dotenv import load_dotenv
from fasthtml.common import *
from loguru import logger
from pipecat.transports.daily.transport import DailyParams, DailyTransport

from bot import SESSION_SECONDS, run_bot, setup_logging, stop_logging
from bot_live import run_bot as run_live_bot
from bot_live import setup_logging as setup_live_logging
from costs import log_call_cost
from scoring import score_interview
from transcript import CallRecord

load_dotenv()

app, rt = fast_app()

SESSIONS: dict[str, dict] = {}
RESULTS: dict[str, dict] = {}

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
.tips { margin-top: 8px; }
.tip { border-top: 1px solid rgba(255,255,255,0.09); padding: 14px 0; }
.tip h4 { margin: 0 0 6px; }
.quote { color: #9ec5ff; font-style: italic; }
.small { font-size: 0.75rem; }
@media (max-width: 480px) { .score-grid { grid-template-columns: 1fr; } }
[hidden] { display: none !important; }
"""


def page(*content, title: str = "Practice interview", main_cls: str = "container"):
    return (
        Title(title),
        Link(rel="icon", type="image/svg+xml", href="/static/favicon.svg"),
        Link(rel="icon", type="image/x-icon", href="/static/favicon.ico"),
        Link(rel="apple-touch-icon", href="/static/apple-touch-icon.png"),
        Meta(name="theme-color", content="#0a0e1a"),
        Style(STYLE),
        Main(*content, cls=main_cls),
    )


def landing(action, mode: str = "cascade"):
    return page(
        Div(
            Div(cls="orb"),
            H1("Practice interview"),
            P(
                "A five-minute voice interview for an entry-level customer service role. "
                "Chris asks a few questions, listens, and follows up."
            ),
            P("Find a quiet spot if you can.", cls="muted"),
            P(
                "Your browser will ask for microphone access when the call starts.",
                cls="muted",
            ),
            Form(
                Button("Start practice interview", type="submit"),
                action=action,
                method="post",
            ),
            P("Live conversation", cls="muted") if mode == "live" else "",
            cls="card",
        )
    )


@rt
def index():
    return landing(post.to())


@rt
def live():
    return landing(live_start.to(), "live")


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
                    "enable_recording": "cloud-audio-only",
                    "start_cloud_recording": True,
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
    if record:
        session["scoring_task"] = asyncio.create_task(score_session(session_id, session))
    else:
        stop_logging(session["log_sink"])

    logger.info(f"Ended UI session {session_id}")


async def start_session(mode: str):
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

    return Redirect(call.to(session_id=session_id))


@rt("/start")
async def post():
    return await start_session("cascade")


@rt("/live/start")
async def live_start():
    return await start_session("live")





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
                P("AI interviewer", cls="role"),
                P("Connecting…", id="status", cls="status", aria_live="polite"),
                cls="stage",
            ),
            Div(
                Button("End practice", id="end", cls="ghost", type="button"),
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
            H1("Practice complete"),
            P("Nice work. You can try again whenever you're ready.", cls="muted"),
            P("Chris has finished the practice.", id="done-status", cls="status"),
            A("See your feedback", href=result.to(session_id=session_id), cls="button"),
            A("Try again", href=index.to(), cls="ghost", style="margin-top:10px"),
            cls="done",
            id="done",
            hidden=True,
        ),
        Script(src="/static/call.js"),
        title="Chris — practice interview",
        main_cls="call-shell",
    )


def feedback_view(feedback: dict):
    scores = feedback.get("scores") or []
    tips = feedback.get("tips") or []
    summary = feedback.get("summary") or "Here is what stood out."

    score_cards = [
        Div(
            Div(f"{float(score['score']):.1f}", cls="score-value"),
            H3(score["label"]),
            P(score.get("note") or "", cls="muted"),
            cls="score",
        )
        for score in scores
    ]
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
        Div(*score_cards, cls="score-grid") if score_cards else "",
        H3("What to try next") if tip_cards else "",
        Div(*tip_cards, cls="tips") if tip_cards else "",
        P(
            "Based on your transcript and timing. We do not score accent.",
            cls="muted small",
        ),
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
            H1("Your practice feedback"),
            P("Here is how you came across, with a few things to try next.", cls="muted"),
            Div(
                "Scoring your interview…",
                id="feedback",
                cls="feedback loading",
                hx_get=score.to(session_id=session_id),
                hx_trigger="load",
                hx_swap="outerHTML",
            ),
            A("Try again", href=index.to(), cls="button"),
            cls="card result-card",
        ),
        title="Your feedback",
    )


@rt
async def score(session_id: str = ""):
    session = SESSIONS.get(session_id) or RESULTS.get(session_id)
    if not session:
        return Div("This practice is no longer available.", cls="feedback")

    scoring_task = session.get("scoring_task")
    if scoring_task:
        try:
            await scoring_task
        except Exception as error:
            logger.opt(exception=error).warning(f"Scoring task failed for {session_id}")

    if not session.get("feedback"):
        record = session.get("record")
        if record is None:
            return Div("We could not find a transcript for this practice.", cls="feedback")
        record.finish()
        session["feedback"] = await score_interview(record)
        logger.info(f"Scored UI session {session_id}")

    return feedback_view(session["feedback"])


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


serve(port=8000, reload=False)
