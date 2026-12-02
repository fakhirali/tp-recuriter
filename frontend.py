"""A deliberately small FastHTML front end for the practice interview."""

import asyncio
import json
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

load_dotenv()

app, rt = fast_app()

SESSIONS: dict[str, dict] = {}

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
[hidden] { display: none !important; }
"""


def page(*content, title: str = "Practice interview", main_cls: str = "container"):
    return Title(title), Style(STYLE), Main(*content, cls=main_cls)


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
    task = asyncio.create_task(runner(transport, session["room_url"]))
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


CALL_JS = """
const Daily = window.Daily || window.DailyIframe;
const live = document.getElementById('live');
const done = document.getElementById('done');
const orb = document.getElementById('orb');
const status = document.getElementById('status');
const timer = document.getElementById('timer');
const mute = document.getElementById('mute');
const end = document.getElementById('end');
const sound = document.getElementById('sound');
const doneStatus = document.getElementById('done-status');

let ended = false;
let timerId = null;
let remaining = SESSION_SECONDS;
let audioEl = null;
let call = null;

function fmt(n) {
  const m = Math.floor(n / 60);
  const s = n % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function setOrb(mode) {
  orb.className = 'orb' + (mode ? ' ' + mode : '');
}

function setStatus(text) {
  status.textContent = text;
}

function showDone(message) {
  if (ended) return;
  ended = true;
  if (timerId) clearInterval(timerId);
  if (audioEl) audioEl.pause();
  live.hidden = true;
  done.hidden = false;
  if (message) doneStatus.textContent = message;
}

function finish(message) {
  showDone(message);
  if (Daily && call) call.leave().catch(() => {});
}

function startTimer() {
  if (timerId) return;
  timer.textContent = fmt(remaining);
  timerId = setInterval(() => {
    remaining -= 1;
    if (remaining <= 0) {
      remaining = 0;
      timer.textContent = '0:00';
      clearInterval(timerId);
      timerId = null;
      setStatus('Wrapping up…');
      return;
    }
    timer.textContent = fmt(remaining);
  }, 1000);
}

if (!Daily) {
  setOrb('error');
  setStatus('Could not load the call. Refresh and try again.');
} else {
  call = Daily.createCallObject({
    audioSource: true,
    videoSource: false,
    subscribeToTracksAutomatically: true,
    dailyConfig: { experimentalChromeVideoMuteLightOff: true },
  });

  call.on('joined-meeting', () => {
    setStatus('Chris is joining…');
    startTimer();
  });

  call.on('participant-joined', ({ participant }) => {
    if (!participant.local) setStatus('Take your time.');
  });

  call.on('track-started', ({ participant, track, type }) => {
    if (participant.local || type !== 'audio') return;
    audioEl = new Audio();
    audioEl.autoplay = true;
    audioEl.playsInline = true;
    audioEl.srcObject = new MediaStream([track]);
    document.body.appendChild(audioEl);
    audioEl.play().catch(() => { sound.hidden = false; });
  });

  call.on('track-stopped', ({ track }) => {
    if (audioEl && audioEl.srcObject && audioEl.srcObject.getTracks().includes(track)) {
      audioEl.pause();
      audioEl.srcObject = null;
      audioEl = null;
    }
  });

  call.on('active-speaker-change', ({ activeSpeaker }) => {
    if (ended) return;
    const local = call.participants().local;
    const id = activeSpeaker && activeSpeaker.peerId;
    if (!id) setOrb('');
    else if (local && id === local.session_id) setOrb('');
    else setOrb('interviewer');
  });

  call.on('participant-left', ({ participant }) => {
    if (!participant.local) finish('Chris has finished the practice.');
  });

  call.on('left-meeting', () => showDone('The practice has ended.'));

  call.on('camera-error', (event) => {
    console.error(event);
    setOrb('error');
    setStatus('We cannot hear you. Allow microphone access in your browser, then reload.');
  });

  call.on('error', (event) => {
    console.error(event);
    if (!ended) {
      setOrb('error');
      setStatus('Connection problem. Check your microphone and try again.');
    }
  });

  mute.addEventListener('click', () => {
    if (!call) return;
    const muted = call.localAudio();
    call.setLocalAudio(!muted);
    mute.textContent = !muted ? 'Unmute' : 'Mute';
    mute.classList.toggle('muted', !muted);
  });

  end.addEventListener('click', () => {
    if (!window.confirm('End this practice?')) return;
    finish('You ended the practice.');
  });

  sound.addEventListener('click', () => {
    if (audioEl) audioEl.play().catch(() => {});
    sound.hidden = true;
  });

  window.addEventListener('pagehide', () => {
    if (!ended) call.leave().catch(() => {});
  });

  call.join({ url: ROOM_URL, startVideoOff: true }).catch((event) => {
    console.error(event);
    setOrb('error');
    setStatus('Could not connect. Check your internet and microphone, then try again.');
  });
}

async function pollStatus() {
  if (ended) return;
  try {
    const response = await fetch(STATUS_URL);
    const data = await response.json();
    if (data.ended) showDone('Chris has finished the practice.');
  } catch (error) {}
}

setInterval(pollStatus, 5000);
"""


@rt
def call(session_id: str = ""):
    session = SESSIONS.get(session_id)
    if not session:
        return Redirect(index.to())

    script = CALL_JS.replace(
        "const Daily = window.Daily || window.DailyIframe;",
        "const Daily = window.Daily || window.DailyIframe;\n"
        f"const ROOM_URL = {json.dumps(session['candidate_url'])};\n"
        f"const STATUS_URL = {json.dumps(status.to(session_id=session_id))};\n"
        f"const SESSION_SECONDS = {SESSION_SECONDS};",
    )

    return page(
        Script(src="https://unpkg.com/@daily-co/daily-js"),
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
            A("Try again", href=index.to(), cls="button"),
            cls="done",
            id="done",
            hidden=True,
        ),
        Script(script),
        title="Chris — practice interview",
        main_cls="call-shell",
    )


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
