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

from bot import run_bot, setup_logging

load_dotenv()

app, rt = fast_app()

SESSIONS: dict[str, dict] = {}

STYLE = """
:root { color-scheme: dark; }
body {
  min-height: 100vh;
  background: radial-gradient(circle at 50% 0%, #1c2b55 0%, #0a0e1a 55%, #070910 100%);
  color: #eef2ff;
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
label { display: flex; gap: 10px; align-items: flex-start; text-align: left; font-size: 0.85rem; color: #c8d2ea; margin-bottom: 18px; }
input[type="checkbox"] { margin-top: 3px; accent-color: #6f8dff; }
button, .button {
  display: inline-block; width: 100%; border: 0; border-radius: 14px;
  padding: 15px 20px; font-size: 1rem; font-weight: 650;
  color: #081021; background: linear-gradient(135deg, #9ed8ff, #7e9bff);
  cursor: pointer; text-decoration: none;
}
button:hover, .button:hover { filter: brightness(1.06); }
.call {
  width: 100%; height: 62vh; min-height: 360px; border: 0; border-radius: 20px;
  background: #000; margin-top: 18px;
}
.status { margin-top: 16px; font-size: 0.9rem; color: #b9c3dd; min-height: 24px; }
a { color: #9ec5ff; }
"""


def page(*content, title: str = "Practice interview"):
    return Title(title), Style(STYLE), Main(*content, cls="container")


@rt
def index():
    return page(
        Div(
            Div(cls="orb"),
            H1("Practice interview"),
            P(
                "A five-minute voice interview for an entry-level customer service role. "
                "Maya asks a few questions, listens, and follows up. Feedback comes after the call."
            ),
            P("Find a quiet spot and use headphones if you can.", cls="muted"),
            Form(
                Label(
                    Input(type="checkbox", name="consent", id="consent", required=True),
                    Span(
                        "I understand that this practice call records my voice and sends it to "
                        "Daily, Deepgram, ElevenLabs and OpenAI to run the interview. I will not "
                        "share passwords or real personal details."
                    ),
                ),
                Button("Start practice interview", type="submit"),
                action=start.to(),
                method="post",
            ),
            P(
                "This is practice, not a real interview. Your accent is welcome; "
                "the feedback is about being understood, not sounding native.",
                cls="muted",
            ),
            cls="card",
        )
    )


async def create_daily_session() -> dict:
    api_key = os.environ["DAILY_API_KEY"]
    api_url = os.getenv("DAILY_API_URL", "https://api.daily.co/v1")
    headers = {"Authorization": f"Bearer {api_key}"}
    name = f"tp-{uuid.uuid4().hex[:10]}"
    exp = int(time.time()) + 3600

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
            json={"properties": {"room_name": name, "user_name": "Maya", "exp": exp}},
        )
        bot_response.raise_for_status()

    return {
        "room_name": name,
        "room_url": room["url"],
        "candidate_url": f"{room['url']}?t={candidate_response.json()['token']}",
        "bot_token": bot_response.json()["token"],
    }


@rt
async def start(consent: bool = False):
    if not consent:
        return Redirect(index.to())

    session = await create_daily_session()
    session_id = uuid.uuid4().hex

    setup_logging(session["room_url"])
    transport = DailyTransport(
        session["room_url"],
        session["bot_token"],
        "Maya",
        params=DailyParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    session["task"] = asyncio.create_task(run_bot(transport, session["room_url"]))
    SESSIONS[session_id] = session
    logger.info(f"Started UI session {session_id} in {session['room_name']}")

    return Redirect(call.to(session_id=session_id))


@rt
def call(session_id: str = ""):
    session = SESSIONS.get(session_id)
    if not session:
        return Redirect(index.to())

    return page(
        Div(
            Div(cls="orb"),
            H1("Maya"),
            P("The interview is in progress. Speak naturally and take your time."),
            Iframe(
                src=session["candidate_url"],
                allow="camera; microphone; autoplay; fullscreen; display-capture",
                allowfullscreen=True,
                cls="call",
                id="call",
            ),
            Div("Interview in progress…", cls="status", id="status"),
            P(
                A("Open the call in a new tab", href=session["candidate_url"], target="_blank"),
                cls="muted",
            ),
            Script(
                f"""
                async function poll() {{
                  try {{
                    const response = await fetch('{status.to(session_id=session_id)}');
                    const data = await response.json();
                    if (data.ended) {{
                      document.getElementById('call').style.display = 'none';
                      document.getElementById('status').innerHTML =
                        '<b>Practice complete.</b><br><a href="{index.to()}">Try again</a>';
                      return;
                    }}
                  }} catch (error) {{}}
                  setTimeout(poll, 3000);
                }}
                poll();
                """
            ),
            cls="card",
        ),
        title="Maya — practice interview",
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


serve(port=8000)
