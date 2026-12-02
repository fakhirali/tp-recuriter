"""A five-minute voice interview practice bot that runs entirely on GPT-Live-1.1.

Unlike `bot.py` there is no separate STT, TTS or turn detector: the live model
takes the candidate's audio and returns spoken audio inside one full-duplex
session, decides when a turn is finished, and handles being interrupted itself.
The only custom pieces here are the interview prompt, the session timer, a small
transcript observer that writes each spoken turn to the session log, and ending
the call when time is up.

Run it like the cascaded bot:

    uv run bot_live.py --transport daily

Set `OPENAI_LIVE_MODEL` to pin another snapshot (the default is `gpt-live-1.1`).
"""

import asyncio
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger
from pipecat.frames.frames import LLMRunFrame
from pipecat.observers.bot_speech_observer import BotSpeechObserver
from pipecat.observers.loggers.metrics_log_observer import MetricsLogObserver
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import DailyRunnerArguments, RunnerArguments
from pipecat.services.openai.live import events as live_events
from pipecat.services.openai.live.llm import OpenAILiveLLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.daily.transport import DailyParams, DailyTransport
from pipecat.workers.runner import WorkerRunner

from daily_room import delete_daily_room
from observers import CandidateTranscriptObserver

load_dotenv(override=True)

# Same interviewer brief as bot.py, kept here so this entrypoint stands alone.
SYSTEM_INSTRUCTION = """You are Chris, a warm interviewer for an entry-level customer service role.
The candidate is on a phone, may be nervous, and may speak English with an accent. Accent is not a problem.

Run a five-minute practice interview:
- Greet the candidate in one short sentence and ask the first question.
- Ask one question at a time. Cover: tell me about yourself; why this role; a time you helped an upset customer; how you would handle an angry customer. Ask one short follow-up if an answer is thin.
- Keep every reply to one or two short spoken sentences. No lists, bullets, emojis, or stage directions.
- Never talk over the candidate. If interrupted, stop and respond to what they actually said.
- Do not score, correct, or give feedback during the interview. Feedback comes after the call.
- If the candidate is quiet, wait. Do not fill every pause.
- At about five minutes, thank them, say the practice interview is complete, and say goodbye. Do not ask another question. The call ends after you say goodbye.

Your replies are spoken aloud, so write only words that should be said."""

SESSION_SECONDS = int(os.getenv("SESSION_SECONDS", "300"))
END_GRACE_SECONDS = int(os.getenv("END_GRACE_SECONDS", "15"))


def _store_enabled() -> bool:
    """Read OPENAI_LIVE_STORE as an opt-in flag; the API defaults to off."""
    return os.getenv("OPENAI_LIVE_STORE", "").strip().lower() in {"1", "true", "yes", "on"}


async def run_bot(transport: BaseTransport, room_url: str) -> None:
    llm = OpenAILiveLLMService(
        api_key=os.environ["OPENAI_API_KEY"],
        settings=OpenAILiveLLMService.Settings(
            model=os.getenv("OPENAI_LIVE_MODEL", "gpt-live-1.1"),
            # GPT-Live "meridian" is a North American masculine voice.
            voice=os.getenv("OPENAI_LIVE_VOICE") or "meridian",
            system_instruction=SYSTEM_INSTRUCTION,
            # Off by default, like the API. With OPENAI_LIVE_STORE=true the
            # session is kept for 30 days as a stereo WAV: candidate on the
            # left channel, interviewer on the right.
            store=_store_enabled(),
        ),
        # The interview is conversation only, so there are no tools and no
        # reasoning backend to delegate to. A delegated request is declined
        # and the model carries on with the conversation.
        delegation=None,
    )

    context = LLMContext()
    # The service proposes turn boundaries from the API's transcript turns, and
    # the aggregator pair resolves them without broadcasting interruptions: the
    # live model handles being talked over itself.
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(context)

    pipeline = Pipeline(
        [
            transport.input(),
            user_aggregator,
            llm,
            transport.output(),
            assistant_aggregator,
        ]
    )

    latency = UserBotLatencyObserver()

    @latency.event_handler("on_latency_breakdown")
    async def on_latency_breakdown(observer, breakdown):
        for line in breakdown.turn_contribution_lines():
            logger.info(line)

    # Pipecat's speech observer reports the text the bot actually plays, one
    # fragment at a time; the turn is written to the log when speech ends.
    speech = BotSpeechObserver()
    reply: list[str] = []

    @speech.event_handler("on_bot_text")
    def on_bot_text(observer, frame):
        reply.append(frame.text)

    @speech.event_handler("on_bot_speech_ended")
    def on_bot_speech_ended(observer, interrupted: bool):
        text = " ".join("".join(reply).split())
        reply.clear()
        if text:
            logger.info(f"[chris] {text}")

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[
            MetricsLogObserver(),
            latency,
            speech,
            CandidateTranscriptObserver(),
        ],
    )

    started = False
    ending = False
    end_task: asyncio.Task | None = None

    async def end_session() -> None:
        nonlocal ending
        await asyncio.sleep(SESSION_SECONDS)
        logger.info("Time is up; asking the interviewer to wrap up")
        # The session is continuous, so the wrap-up is an appended instruction
        # rather than a new context message: messages added after session start
        # never reach the API.
        try:
            await llm.send_client_event(
                live_events.SessionInstructionsAppendEvent(
                    delegation_id=None,
                    content=(
                        "Time is up. Thank the candidate, say the practice interview is "
                        "complete, and say goodbye. Do not ask another question."
                    ),
                )
            )
        except Exception as e:
            logger.warning(f"Could not send the wrap-up instruction: {e}")

        # Let the goodbye finish playing, then close the room for everyone.
        await asyncio.sleep(END_GRACE_SECONDS)
        ending = True
        logger.info("Ending the call")
        await delete_daily_room(room_url)
        # EndFrame drains in-flight frames and lets the live service close its
        # session (which finalizes a stored recording) instead of cutting it off.
        await worker.stop_when_done()

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        nonlocal started, end_task
        if started:
            return
        started = True
        logger.info("Candidate connected")
        context.add_message(
            {
                "role": "developer",
                "content": "The candidate is ready. Greet them and ask the first question.",
            }
        )
        await worker.queue_frames([LLMRunFrame()])
        end_task = asyncio.create_task(end_session())

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        nonlocal end_task
        if ending:
            return
        logger.info("Candidate disconnected")
        if end_task is not None:
            end_task.cancel()
            end_task = None
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()

    if not ending:
        await delete_daily_room(room_url)


def setup_logging(room_url: str) -> int:
    """Write every session to its own log file, including Pipecat metrics."""
    logs = Path("logs")
    logs.mkdir(exist_ok=True)
    room = room_url.rstrip("/").rsplit("/", 1)[-1] or "session"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = logs / f"{room}-live-{stamp}.log"
    sink_id = logger.add(str(path), level="DEBUG", enqueue=True)
    logger.info(f"Writing session logs to {path}")
    return sink_id


async def bot(runner_args: RunnerArguments) -> None:
    match runner_args:
        case DailyRunnerArguments():
            setup_logging(runner_args.room_url)
            logger.info(f"Daily room: {runner_args.room_url}")
            transport = DailyTransport(
                runner_args.room_url,
                runner_args.token,
                "Chris",
                params=DailyParams(
                    audio_in_enabled=True,
                    audio_out_enabled=True,
                ),
            )
        case _:
            raise ValueError(f"Unsupported runner arguments: {type(runner_args)}")

    await run_bot(transport, runner_args.room_url)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
