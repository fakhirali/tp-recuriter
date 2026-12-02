"""Services and helpers for Pipecat Evals scenarios.

The eval harness needs a judge, a voice for the simulated candidate and an STT
for the agent's spoken replies. Use the same providers as the app so an eval
tests the real speech path, not a local substitute.
"""

import asyncio
import atexit
import os

import aiohttp
from pipecat.services.deepgram.stt import DeepgramSegmentedSTTService
from pipecat.services.elevenlabs.tts import ElevenLabsHttpTTSService
from pipecat.services.openai.llm import OpenAILLMService

_http_session: aiohttp.ClientSession | None = None

# Sarah, a US female voice, distinct from Chris. Override with
# EVAL_CANDIDATE_VOICE_ID or a scenario's `user.speech.voice`.
DEFAULT_EVAL_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"


def _close_http() -> None:
    """Close the shared session cleanly when the eval process exits."""
    if _http_session is None or _http_session.closed:
        return
    try:
        asyncio.run(_http_session.close())
    except RuntimeError:
        pass


atexit.register(_close_http)


def _http() -> aiohttp.ClientSession:
    """One session for the eval process; the harness tears the process down."""
    global _http_session
    if _http_session is None or _http_session.closed:
        _http_session = aiohttp.ClientSession()
    return _http_session


def judge(config: dict):
    """The LLM that grades semantic assertions and simulated goals."""
    return OpenAILLMService(
        api_key=os.environ["OPENAI_API_KEY"],
        settings=OpenAILLMService.Settings(
            model=config.get("model") or os.getenv("EVAL_JUDGE_MODEL", "gpt-6-luna"),
            extra={"reasoning_effort": "none"},
        ),
    )


def voice(config: dict):
    """The simulated candidate's voice, using the app's ElevenLabs account."""
    voice_id = (
        config.get("voice")
        or os.getenv("EVAL_CANDIDATE_VOICE_ID")
        or DEFAULT_EVAL_VOICE_ID
    )
    return ElevenLabsHttpTTSService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        aiohttp_session=_http(),
        settings=ElevenLabsHttpTTSService.Settings(
            voice=voice_id,
            model=config.get("model") or "eleven_flash_v2_5",
            speed=float(config.get("speed", 1.0)),
        ),
    )


def transcriber(config: dict):
    """Transcribe the agent's spoken replies for the audio-mode judge."""
    return DeepgramSegmentedSTTService(
        api_key=os.environ["DEEPGRAM_API_KEY"],
        aiohttp_session=_http(),
        settings=DeepgramSegmentedSTTService.Settings(
            model=config.get("model") or "nova-3-general",
            language=config.get("language") or "en",
            smart_format=True,
            punctuate=True,
        ),
    )
