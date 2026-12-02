"""A five-minute voice interview practice bot, built on Pipecat.

The only custom pieces are the interview prompt and the session timer. Turn
detection, semantic end-of-turn, backchannel handling, interruption, transport,
STT, LLM and TTS are all Pipecat library components.
"""

import asyncio
import os

from dotenv import load_dotenv
from loguru import logger
from pipecat.frames.frames import LLMRunFrame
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

load_dotenv(override=True)

SYSTEM_INSTRUCTION = """You are Maya, a warm interviewer for an entry-level customer service role.
The candidate is on a phone, may be nervous, and may speak English with an accent. Accent is not a problem.

Run a five-minute practice interview:
- Greet the candidate in one short sentence and ask the first question.
- Ask one question at a time. Cover: tell me about yourself; why this role; a time you helped an upset customer; how you would handle an angry customer. Ask one short follow-up if an answer is thin.
- Keep every reply to one or two short spoken sentences. No lists, bullets, emojis, or stage directions.
- Never talk over the candidate. If interrupted, stop and respond to what they actually said.
- Do not score, correct, or give feedback during the interview. Feedback comes after the call.
- If the candidate is quiet, wait. Do not fill every pause.
- At about five minutes, thank them and say the practice interview is complete.

Your replies are spoken aloud, so write only words that should be said."""

SESSION_SECONDS = int(os.getenv("SESSION_SECONDS", "300"))


async def run_bot(transport: BaseTransport) -> None:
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

    context = LLMContext()
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            # The greeting cannot be interrupted by echo or line noise.
            user_mute_strategies=[MuteUntilFirstBotCompleteUserMuteStrategy()],
            # Flux owns end-of-turn; the LLM gate only holds a turn open when
            # the candidate has paused mid-thought.
            user_turn_strategies=FilterIncompleteUserTurnStrategies(
                config=UserTurnCompletionConfig(
                    instructions=USER_TURN_COMPLETION_INSTRUCTIONS,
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

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
    )

    started = False

    async def end_session() -> None:
        await asyncio.sleep(SESSION_SECONDS)
        context.add_message(
            {
                "role": "developer",
                "content": "Time is up. Thank the candidate and end the practice interview now.",
            }
        )
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        nonlocal started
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
        asyncio.create_task(end_session())

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Candidate disconnected")
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()


async def bot(runner_args: RunnerArguments) -> None:
    match runner_args:
        case DailyRunnerArguments():
            transport = DailyTransport(
                runner_args.room_url,
                runner_args.token,
                "Maya",
                params=DailyParams(
                    audio_in_enabled=True,
                    audio_out_enabled=True,
                ),
            )
        case _:
            raise ValueError(f"Unsupported runner arguments: {type(runner_args)}")

    await run_bot(transport)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
