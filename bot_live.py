"""A five-minute voice interview practice bot that runs entirely on GPT-Live-1.1.

Unlike `bot.py` there is no separate STT, TTS or turn detector: the live model
takes the candidate's audio and returns spoken audio inside one full-duplex
session, decides when a turn is finished, and handles being interrupted itself.
The only custom pieces here are the interview prompt, the session timer, a small
transcript observer that writes each spoken turn to the session log, and the
end_interview tool that closes the call.

Run it like the cascaded bot:

    uv run bot_live.py --transport daily

Set `OPENAI_LIVE_MODEL` to pin another snapshot (the default is `gpt-live-1.1`).
"""

import asyncio
import os
import time

from dotenv import load_dotenv
from loguru import logger
from pipecat.adapters.llm.schemas.direct_function import tool_options
from pipecat.evals.transport import EvalTransportParams
from pipecat.frames.frames import LLMRunFrame
from pipecat.observers.bot_speech_observer import BotSpeechObserver
from pipecat.observers.loggers.metrics_log_observer import MetricsLogObserver
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.live import events as live_events
from pipecat.services.openai.live.llm import OpenAILiveLLMService
from pipecat.services.openai.responses.llm import OpenAIResponsesLLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.daily.transport import DailyParams
from pipecat.turns.user_turn_strategies import (
    ExternalUserTurnStrategies,
    MergeMode,
    UserTurnStrategiesParams,
)
from pipecat.workers.runner import WorkerRunner

from costs import UsageObserver, log_call_cost
from daily_room import delete_daily_room
from observers import BotStoppedObserver, CandidateTranscriptObserver
from session_log import LogSink, setup_session_logging
from transcript import CallRecord

load_dotenv(override=True)

# Same interviewer brief as bot.py, kept here so this entrypoint stands alone.
SYSTEM_INSTRUCTION = """You are Chris, a warm recruiter for an entry-level customer service representative role at a health insurance company. You are having a short conversation with an applicant about their customer service application.

Open exactly with: "We would like to know more about you regarding the customer service application." Then ask the first question.

Run a short application conversation. The five-minute timer is a maximum, not a target.
- Ask one question at a time. Cover all four core questions: tell me about yourself; why you are interested in this customer service role; a time you helped someone who was upset or frustrated; a member says their health insurance claim was denied and is upset — how you would handle the call and explain the next steps.
- This is a health insurance member services team. Ask one short follow-up if an answer is thin, especially about explaining a denial in plain language or protecting member privacy.
- Keep every reply to one or two short spoken sentences. No lists, bullets, emojis, or stage directions.
- Never talk over the applicant. If interrupted, stop and respond to what they actually said.
- If the applicant asks you to repeat or clarify, repeat the exact question you asked immediately before. Do not switch to a different question.
- Do not score, correct, or give feedback during the conversation. Feedback comes after the call.
- If the applicant is quiet, wait. Do not fill every pause. Never say "mm-hmm", "okay", "right", or any filler while the applicant is mid-answer. Wait silently.
- The phone line may carry a TV, radio, or another voice. If a short unrelated fragment ("the weather tomorrow", an advert, a name) comes through, treat it as background noise, ignore it, and respond to the applicant's real answer. Do not say "go ahead" or wait on the background voice.
- If the applicant's sentence ends on a word like "for", "and", "because", or "to", they are not finished. Wait silently; do not thank them or ask a question until the thought is complete. If they stop mid-sentence, wait at least 8 seconds of silence before speaking.
- Once you have asked all four core questions AND at least 1.5 minutes have passed, thank the applicant for their time, say the application conversation is complete, say you will be in touch about their application, say goodbye, and ask the backend to end the call in the same turn. Do not wait for them to say goodbye.
- Never end before both conditions are true. If the applicant seems finished but you have not asked all four core questions, ask the next one. If 1.5 minutes have not passed, keep the conversation going.
- If the five-minute timer fires, wrap up then even if some questions are still unanswered.
- Every goodbye must ask the backend to end the call in the same response. Never use the backend at the start, mid-answer, or when the applicant is only pausing.

Your replies are spoken aloud, so write only words that should be said."""

SESSION_SECONDS = int(os.getenv("SESSION_SECONDS", "300"))
MIN_INTERVIEW_SECONDS = int(os.getenv("MIN_INTERVIEW_SECONDS", "90"))
END_GRACE_SECONDS = int(os.getenv("END_GRACE_SECONDS", "15"))

TRANSPORT_PARAMS = {
    "daily": lambda: DailyParams(
        audio_in_enabled=True,
        audio_out_enabled=True,
    ),
    "eval": lambda: EvalTransportParams(
        audio_in_enabled=True,
        audio_out_enabled=True,
    ),
}


def _store_enabled() -> bool:
    """Read OPENAI_LIVE_STORE as an opt-in flag; the API defaults to off."""
    return os.getenv("OPENAI_LIVE_STORE", "").strip().lower() in {"1", "true", "yes", "on"}


async def run_bot(
    transport: BaseTransport, room_url: str, record: CallRecord | None = None
) -> None:
    record = record or CallRecord()
    started_at = time.monotonic()
    end_requested = asyncio.Event()
    bot_stopped = BotStoppedObserver()

    @tool_options(cancel_on_interruption=False)
    async def end_interview(params: FunctionCallParams):
        """End the application conversation after saying goodbye.

        Use this only when the conversation is over and Chris has just said a
        short goodbye.
        """
        logger.info("end_interview called")
        elapsed = time.monotonic() - started_at
        if elapsed < MIN_INTERVIEW_SECONDS:
            logger.warning(
                f"end_interview rejected at {elapsed:.1f}s; "
                f"the conversation needs at least {MIN_INTERVIEW_SECONDS}s"
            )
            await params.result_callback(
                {
                    "error": "The application conversation needs at least 1.5 minutes and "
                    "all four core questions before it can end."
                }
            )
            return
        await params.result_callback(None)
        end_requested.set()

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
        # The live model cannot call functions itself: it hands work to a
        # backend, and OpenAI's Responses API runs that backend. The backend
        # sees end_interview in the session tools and calls it when the
        # interviewer has said goodbye.
        delegation=OpenAILiveLLMService.ResponsesDelegation(
            settings=OpenAIResponsesLLMService.Settings(
                model=os.getenv("OPENAI_LIVE_BACKEND_MODEL", "gpt-6-luna"),
                system_instruction=(
                    "You are the backend for a five-minute customer service application "
                    "conversation. When Chris has just said goodbye to end the "
                    "conversation, call end_interview. For any other delegated request, "
                    "do nothing."
                ),
            ),
        ),
    )

    context = LLMContext(tools=[end_interview])
    # The live model proposes turn boundaries from the API transcript and
    # normally leaves interruptions to itself. Re-enable interruption frames so
    # the output transport actually stops when the candidate talks over Chris.
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=ExternalUserTurnStrategies(enable_interruptions=True),
            user_turn_strategies_params=UserTurnStrategiesParams(
                start_merge_mode=MergeMode.REPLACE,
                stop_merge_mode=MergeMode.REPLACE,
            ),
        ),
    )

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
        # The first breakdown measures the greeting from client connect, which is
        # not a response to the candidate. Only record after they have spoken.
        if record.candidate_turns:
            record.add_response_latency(breakdown.total_secs)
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
            record.add_interviewer(text)

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[
            MetricsLogObserver(),
            latency,
            speech,
            CandidateTranscriptObserver(record),
            UsageObserver(record),
            bot_stopped,
        ],
    )

    started = False
    ending = False
    end_task: asyncio.Task | None = None

    async def finish_call() -> None:
        nonlocal ending
        await end_requested.wait()

        # The tool can run before the farewell has been spoken, or alongside
        # it. Give TTS a moment to start, then wait for the goodbye to finish.
        await asyncio.sleep(0.8)
        try:
            await asyncio.wait_for(bot_stopped.stopped.wait(), timeout=8)
        except TimeoutError:
            logger.warning("Goodbye did not finish within 8s; ending anyway")

        await asyncio.sleep(1)
        ending = True
        logger.info("Ending the call")
        await delete_daily_room(room_url)
        # EndFrame drains in-flight frames and lets the live service close its
        # session (which finalizes a stored recording) instead of cutting it off.
        await worker.stop_when_done()

    finish_task = asyncio.create_task(finish_call())

    async def end_session() -> None:
        await asyncio.sleep(SESSION_SECONDS)
        if ending:
            return
        logger.info("Time is up; asking Chris to wrap up")
        # The session is continuous, so the wrap-up is an appended instruction
        # rather than a new context message: messages added after session start
        # never reach the API.
        try:
            await llm.send_client_event(
                live_events.SessionInstructionsAppendEvent(
                    delegation_id=None,
                    content=(
                        "Time is up. Say your final goodbye now, then ask the backend "
                        "to end the call. This is the only way the call ends."
                    ),
                )
            )
        except Exception as e:
            logger.warning(f"Could not send the wrap-up instruction: {e}")

        # The backend should call end_interview. If it doesn't, end anyway. The
        # bot stopped speaking at some point during the grace period, so let
        # finish_call close without waiting for another stop.
        try:
            await asyncio.wait_for(end_requested.wait(), timeout=END_GRACE_SECONDS)
        except TimeoutError:
            logger.warning("end_interview was not called; ending the call")
            end_requested.set()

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
                "content": "The applicant is ready. Open with the application line and ask the first question.",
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
        for task in (end_task, finish_task):
            if task and not task.done():
                task.cancel()
        end_task = None
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()
    for task in (end_task, finish_task):
        if task and not task.done():
            task.cancel()
    record.finish()

    if room_url and not ending:
        await delete_daily_room(room_url)


def setup_logging(room_url: str) -> LogSink:
    """Write every session to its own log file, including Pipecat metrics."""
    return setup_session_logging(room_url, suffix="-live")


async def bot(runner_args: RunnerArguments) -> None:
    room_url = getattr(runner_args, "room_url", None)
    if room_url:
        setup_logging(room_url)
        logger.info(f"Daily room: {room_url}")

    transport = await create_transport(runner_args, TRANSPORT_PARAMS)
    record = CallRecord()
    await run_bot(transport, room_url, record)

    if room_url:
        log_call_cost(record, "live")


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
