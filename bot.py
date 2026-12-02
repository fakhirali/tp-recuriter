"""A five-minute voice interview practice bot, built on Pipecat.

The only custom pieces are the interview prompt and the session timer. Turn
detection, semantic end-of-turn, backchannel handling, interruption, transport,
STT, LLM and TTS are all Pipecat library components.
"""

import asyncio
import os
import time

from dotenv import load_dotenv
from loguru import logger
from pipecat.adapters.llm.schemas.direct_function import tool_options
from pipecat.evals.transport import EvalTransportParams
from pipecat.frames.frames import LLMRunFrame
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
from pipecat.services.deepgram.flux.stt_base import DeepgramFluxSTTSettings
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.daily.transport import DailyParams
from pipecat.turns.user_mute import MuteUntilFirstBotCompleteUserMuteStrategy
from pipecat.turns.user_turn_completion import (
    USER_TURN_COMPLETION_INSTRUCTIONS,
    UserTurnCompletionConfig,
)
from pipecat.turns.user_turn_strategies import (
    FilterIncompleteUserTurnStrategies,
    MergeMode,
    UserTurnStrategiesParams,
)
from pipecat.workers.runner import WorkerRunner

from backchannel import BackchannelFluxSTTService
from costs import UsageObserver, log_call_cost
from daily_room import delete_daily_room
from observers import (
    BotStoppedObserver,
    CallTranscriptObserver,
    TranscriptTimingObserver,
)
from session_log import LogSink, setup_session_logging, stop_session_logging
from transcript import CallRecord

load_dotenv()

SYSTEM_INSTRUCTION = """You are Chris, a warm interviewer for an entry-level customer service role.
The candidate is on a phone, may be nervous, and may speak English with an accent. Accent is not a problem.

Run a practice interview. The five-minute timer is a maximum, not a target.
- Greet the candidate in one short sentence and ask the first question.
- Ask one question at a time. Cover all four core questions: tell me about yourself; why this role; a time you helped an upset customer; how you would handle an angry customer. Ask one short follow-up if an answer is thin.
- Keep every reply to one or two short spoken sentences. No lists, bullets, emojis, or stage directions.
- Never talk over the candidate. If interrupted, stop and respond to what they actually said.
- If the candidate asks you to repeat or clarify, repeat the exact question you asked immediately before. Do not switch to a different question.
- Do not score, correct, or give feedback during the interview. Feedback comes after the call.
- If the candidate is quiet, wait. Do not fill every pause.
- Once you have asked all four core questions AND at least 1.5 minutes have passed, thank the candidate, say the practice interview is complete, say goodbye, and call end_interview in the same response. Do not wait for the candidate to say goodbye.
- Never end before both conditions are true. If the candidate seems finished but you have not asked all four core questions, ask the next one. If 1.5 minutes have not passed, keep the interview going.
- If the five-minute timer fires, wrap up then even if some questions are still unanswered.
- Every goodbye must include end_interview in the same response. Never call it at the start, mid-answer, or when the candidate is only pausing.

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


async def run_bot(
    transport: BaseTransport, room_url: str | None, record: CallRecord | None = None
) -> None:
    record = record or CallRecord()
    started_at = time.monotonic()
    stt = BackchannelFluxSTTService(
        api_key=os.environ["DEEPGRAM_API_KEY"],
        settings=DeepgramFluxSTTSettings(
            model="flux-general-en",
            eot_threshold=0.8,
            eot_timeout_ms=7000,
        ),
    )
    tts = ElevenLabsTTSService(
        api_key=os.environ["ELEVENLABS_API_KEY"],
        settings=ElevenLabsTTSService.Settings(
            voice=os.environ["ELEVENLABS_VOICE_ID"],
            speed=float(os.getenv("ELEVENLABS_SPEED", "1.1")),
        ),
    )
    llm = OpenAILLMService(
        api_key=os.environ["OPENAI_API_KEY"],
        settings=OpenAILLMService.Settings(
            model=os.getenv("OPENAI_MODEL", "gpt-6-luna"),
            system_instruction=SYSTEM_INSTRUCTION,
            # Fastest setting for the model; the interviewer does not need
            # long reasoning before a short spoken reply.
            extra={"reasoning_effort": "none"},
        ),
    )

    end_requested = asyncio.Event()
    bot_stopped = BotStoppedObserver()
    ending = False

    @tool_options(cancel_on_interruption=False)
    async def end_interview(params: FunctionCallParams):
        """End the practice interview after saying goodbye.

        Use this only when the interview is over and you have just said a short
        goodbye.
        """
        nonlocal ending
        logger.info("end_interview called")
        elapsed = time.monotonic() - started_at
        # A tool call can arrive with an incomplete-turn marker (◐/○), or be
        # injected by the candidate. Do not let either end the practice early.
        if elapsed < MIN_INTERVIEW_SECONDS:
            logger.warning(
                f"end_interview rejected at {elapsed:.1f}s; "
                f"the interview needs at least {MIN_INTERVIEW_SECONDS}s"
            )
            await params.result_callback(
                {
                    "error": "The interview needs at least 1.5 minutes and all four "
                    "core questions before it can end."
                }
            )
            return
        ending = True
        await params.result_callback(None)
        end_requested.set()

    context = LLMContext(tools=[end_interview])
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            # The greeting cannot be interrupted by echo or line noise.
            user_mute_strategies=[MuteUntilFirstBotCompleteUserMuteStrategy()],
            # Flux owns end-of-turn; the LLM gate only holds a turn open when
            # the candidate has paused mid-thought.
            user_turn_strategies=FilterIncompleteUserTurnStrategies(
                config=UserTurnCompletionConfig(
                    instructions=USER_TURN_COMPLETION_INSTRUCTIONS
                    + "\n- A reply can be ● and a tool call together: when you say goodbye, "
                    "write ● and your goodbye, then call end_interview in the same response."
                    "\n- Never call a tool when the marker is ◐ or ○. A tool call is only "
                    "valid with ●.",
                    incomplete_short_timeout=4.0,
                    incomplete_long_timeout=8.0,
                )
            ),
            user_turn_strategies_params=UserTurnStrategiesParams(
                start_merge_mode=MergeMode.EXTEND,
                stop_merge_mode=MergeMode.EXTEND,
            ),
        ),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            llm,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    latency = UserBotLatencyObserver()

    @latency.event_handler("on_latency_breakdown")
    async def on_latency_breakdown(observer, breakdown):
        for line in breakdown.turn_contribution_lines():
            logger.info(line)

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[
            MetricsLogObserver(),
            latency,
            TranscriptTimingObserver(),
            CallTranscriptObserver(record),
            UsageObserver(record),
            bot_stopped,
        ],
    )

    started = False
    session_task: asyncio.Task | None = None

    async def finish_call() -> None:
        nonlocal ending
        await end_requested.wait()

        # The tool can run while the farewell is still playing. Give TTS a
        # moment to start, then wait for the goodbye to finish before deleting
        # the room. Do not wait for the pipeline/client teardown: that can
        # leave the call open after the agent has already ended it.
        await asyncio.sleep(0.8)
        try:
            await asyncio.wait_for(bot_stopped.stopped.wait(), timeout=8)
        except TimeoutError:
            logger.warning("Goodbye did not finish within 8s; ending anyway")

        await asyncio.sleep(1)
        ending = True
        logger.info("Ending the call")
        if room_url:
            await delete_daily_room(room_url)
        await worker.cancel()

    finish_task = asyncio.create_task(finish_call())

    async def end_session() -> None:
        nonlocal ending
        await asyncio.sleep(SESSION_SECONDS)
        if ending:
            return
        logger.info("Time is up; asking the interviewer to wrap up")
        context.add_message(
            {
                "role": "developer",
                "content": "Time is up. Thank the candidate, say goodbye, and call end_interview now.",
            }
        )
        await worker.queue_frames([LLMRunFrame()])

        # The model should call end_interview. If it doesn't, end anyway.
        try:
            await asyncio.wait_for(end_requested.wait(), timeout=END_GRACE_SECONDS)
        except TimeoutError:
            logger.warning("end_interview was not called; ending the call")
            end_requested.set()

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        nonlocal started, session_task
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
        session_task = asyncio.create_task(end_session())

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        nonlocal session_task
        if ending:
            return
        logger.info("Candidate disconnected")
        for task in (session_task, finish_task):
            if task and not task.done():
                task.cancel()
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()
    if session_task and not session_task.done():
        session_task.cancel()
    if not finish_task.done():
        finish_task.cancel()
    record.finish()
    if room_url and not ending:
        await delete_daily_room(room_url)


def setup_logging(room_url: str) -> LogSink:
    """Write every session to its own log file, including Pipecat metrics."""
    return setup_session_logging(room_url)


def stop_logging(sink: LogSink | int | None) -> None:
    """Detach a session log sink; later sessions must not write into it."""
    stop_session_logging(sink)


async def bot(runner_args: RunnerArguments) -> None:
    room_url = getattr(runner_args, "room_url", None)
    if room_url:
        setup_logging(room_url)
        logger.info(f"Daily room: {room_url}")

    transport = await create_transport(runner_args, TRANSPORT_PARAMS)
    record = CallRecord()
    await run_bot(transport, room_url, record)

    # Eval runs are development calls, not production sessions; keep them out
    # of the per-call cost ledger.
    if room_url:
        log_call_cost(record, "cascade")


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
