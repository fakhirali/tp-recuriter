"""A five-minute voice interview practice bot, built on Pipecat.

The only custom pieces are the interview prompt and the session timer. Turn
detection, semantic end-of-turn, backchannel handling, interruption, transport,
STT, LLM and TTS are all Pipecat library components.
"""

import asyncio
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger
from pipecat.adapters.llm.schemas.direct_function import tool_options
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
from pipecat.runner.types import DailyRunnerArguments, RunnerArguments
from pipecat.services.deepgram.flux.stt_base import DeepgramFluxSTTSettings
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.daily.transport import DailyParams, DailyTransport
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
from daily_room import delete_daily_room
from observers import BotStoppedObserver, CallTranscriptObserver, TranscriptTimingObserver
from transcript import CallRecord

load_dotenv()

SYSTEM_INSTRUCTION = """You are Chris, a warm interviewer for an entry-level customer service role.
The candidate is on a phone, may be nervous, and may speak English with an accent. Accent is not a problem.

Run a five-minute practice interview:
- Greet the candidate in one short sentence and ask the first question.
- Ask one question at a time. Cover: tell me about yourself; why this role; a time you helped an upset customer; how you would handle an angry customer. Ask one short follow-up if an answer is thin.
- Keep every reply to one or two short spoken sentences. No lists, bullets, emojis, or stage directions.
- Never talk over the candidate. If interrupted, stop and respond to what they actually said.
- Do not score, correct, or give feedback during the interview. Feedback comes after the call.
- If the candidate is quiet, wait. Do not fill every pause.
- At about five minutes, thank them, say the practice interview is complete, and say goodbye. Do not ask another question.
- When the interview is over, say a short goodbye and call end_interview in the same turn. Do not call it before you have said goodbye. The call stays up until your goodbye has played.

Your replies are spoken aloud, so write only words that should be said."""

SESSION_SECONDS = int(os.getenv("SESSION_SECONDS", "300"))
END_GRACE_SECONDS = int(os.getenv("END_GRACE_SECONDS", "15"))


async def run_bot(
    transport: BaseTransport, room_url: str, record: CallRecord | None = None
) -> None:
    record = record or CallRecord()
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

    @tool_options(cancel_on_interruption=False)
    async def end_interview(params: FunctionCallParams):
        """End the practice interview after saying goodbye.

        Use this only when the interview is over and you have just said a short
        goodbye.
        """
        logger.info("end_interview called")
        bot_stopped.stopped.clear()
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
                    "write ● and your goodbye, then call end_interview in the same response.",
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
            bot_stopped,
        ],
    )

    started = False
    ending = False
    session_task: asyncio.Task | None = None

    async def finish_call() -> None:
        nonlocal ending
        await end_requested.wait()

        # The tool can run before the farewell has been spoken, or alongside
        # it. Wait for the bot to finish the sentence before closing the room.
        try:
            await asyncio.wait_for(bot_stopped.stopped.wait(), timeout=10)
        except TimeoutError:
            logger.warning("Goodbye did not finish within 10s; ending anyway")

        await asyncio.sleep(1)
        ending = True
        logger.info("Ending the call")
        await delete_daily_room(room_url)
        await worker.cancel()

    finish_task = asyncio.create_task(finish_call())

    async def end_session() -> None:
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
            bot_stopped.stopped.clear()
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
    record.finish()

    # The tool path deletes the room before shutting down. If the candidate
    # left first, clean up the room here.
    if not ending:
        await delete_daily_room(room_url)


def setup_logging(room_url: str) -> int:
    """Write every session to its own log file, including Pipecat metrics.

    Returns the sink id so the caller can detach it when the session ends.
    """
    logs = Path("logs")
    logs.mkdir(exist_ok=True)
    room = room_url.rstrip("/").rsplit("/", 1)[-1] or "session"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = logs / f"{room}-{stamp}.log"
    sink_id = logger.add(str(path), level="DEBUG", enqueue=True)
    logger.info(f"Writing session logs to {path}")
    return sink_id


def stop_logging(sink_id: int) -> None:
    """Detach a session log sink; later sessions must not write into it."""
    try:
        logger.remove(sink_id)
    except ValueError:
        pass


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
