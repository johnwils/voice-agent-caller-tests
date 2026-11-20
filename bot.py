"""Restaurant reservation voice agent on Pipecat and Daily.

Run it with a Daily room:  DAILY_ROOM_URL=<room> uv run supervise.py -d
Pick a configuration with VOICE_AGENT_CONFIG=A|B|C|D|E (default C).
"""

import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import TTSSpeakFrame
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
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.openai.responses.llm import OpenAIResponsesLLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.daily.transport import DailyParams
from pipecat.turns.user_stop import (
    BaseUserTurnStopStrategy,
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from turn_logs import CallLog

load_dotenv()

GREETING = "Thanks for calling The Corner Table. How can I help?"
# Daily delivers the bot's audio only once the caller's receive transport is up.
# Speaking at the join event dropped the first word of the greeting in a measured call.
GREETING_DELAY_S = 1.0
SYSTEM_PROMPT = (
    "You are the phone host at The Corner Table, a restaurant. "
    "You take table reservations. "
    "Collect the party size, the date, the time and the caller's name. "
    "Ask for one thing at a time, in that order, "
    "and skip anything the caller already told you. "
    "When you have all four, read the booking back in one sentence "
    "and ask the caller to confirm. "
    "Your words are spoken aloud. "
    "Reply in one or two short sentences of plain speech. "
    "Use no markdown, no lists and no emojis."
)


@dataclass(frozen=True)
class LlmChoice:
    provider: Literal["openai", "anthropic"]
    model: str
    reasoning_effort: Literal["low", "medium", "high"] | None = None


@dataclass(frozen=True)
class SmartTurn:
    stop_secs: float


@dataclass(frozen=True)
class SpeechTimeout:
    secs: float


TurnRule = SmartTurn | SpeechTimeout


@dataclass(frozen=True)
class Config:
    label: str
    llm: LlmChoice
    turn: TurnRule


GPT = LlmChoice("openai", "gpt-4.1")
LUNA = LlmChoice("openai", "gpt-6-luna", reasoning_effort="low")
HAIKU = LlmChoice("anthropic", "claude-haiku-5-5")

CONFIGS: dict[str, Config] = {
    config.label: config
    for config in (
        Config("A", GPT, SmartTurn(3.0)),
        Config("B", HAIKU, SmartTurn(3.0)),
        Config("C", HAIKU, SmartTurn(1.0)),
        Config("D", HAIKU, SpeechTimeout(0.6)),
        Config("E", LUNA, SmartTurn(3.0)),
    )
}


def select_config(label: str) -> Config:
    if label not in CONFIGS:
        choices = ", ".join(CONFIGS)
        raise ValueError(
            f"Unknown VOICE_AGENT_CONFIG {label!r}. Choose one of: {choices}."
        )
    return CONFIGS[label]


def build_llm(choice: LlmChoice) -> OpenAIResponsesLLMService | AnthropicLLMService:
    match choice.provider:
        case "openai":
            settings = OpenAIResponsesLLMService.Settings(
                model=choice.model, system_instruction=SYSTEM_PROMPT
            )
            if choice.reasoning_effort:
                settings.reasoning = OpenAIResponsesLLMService.ReasoningConfig(
                    effort=choice.reasoning_effort
                )
            return OpenAIResponsesLLMService(
                api_key=os.environ["OPENAI_API_KEY"], settings=settings
            )
        case "anthropic":
            return AnthropicLLMService(
                api_key=os.environ["ANTHROPIC_API_KEY"],
                settings=AnthropicLLMService.Settings(
                    model=choice.model,
                    system_instruction=SYSTEM_PROMPT,
                    thinking=AnthropicLLMService.ThinkingConfig(type="disabled"),
                ),
            )


def build_stop_strategy(rule: TurnRule) -> BaseUserTurnStopStrategy:
    match rule:
        case SmartTurn(stop_secs=stop_secs):
            return TurnAnalyzerUserTurnStopStrategy(
                turn_analyzer=LocalSmartTurnAnalyzerV3(
                    params=SmartTurnParams(stop_secs=stop_secs)
                )
            )
        case SpeechTimeout(secs=secs):
            return SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=secs)


async def run_bot(
    transport: BaseTransport, runner_args: RunnerArguments, config: Config
) -> None:
    logger.info(f"Starting bot with config {config.label}: {config.llm}, {config.turn}")

    stt = DeepgramSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
    tts = CartesiaTTSService(
        api_key=os.environ["CARTESIA_API_KEY"],
        settings=CartesiaTTSService.Settings(
            voice=os.getenv(
                "CARTESIA_VOICE_ID", "86e30c1d-714b-4074-a1f2-1cb6b552fb49"
            ),
        ),
    )
    llm = build_llm(config.llm)

    aggregators = LLMContextAggregatorPair(
        LLMContext(),
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_strategies=UserTurnStrategies(
                stop=[build_stop_strategy(config.turn)]
            ),
        ),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            aggregators.user(),
            llm,
            tts,
            transport.output(),
            aggregators.assistant(),
        ]
    )

    latency = UserBotLatencyObserver()
    call_log = CallLog(Path(os.getenv("VOICE_AGENT_LOG_DIR", "logs")), config.label)
    call_log.attach(latency, aggregators.assistant())
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True),
        observers=[latency, call_log],
    )

    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_first_participant_joined")
    async def on_first_participant_joined(transport, participant):
        logger.info("Caller joined, greeting")
        await asyncio.sleep(GREETING_DELAY_S)
        await worker.queue_frame(TTSSpeakFrame(GREETING))

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Caller left")
        await runner.cancel()

    await runner.run()


async def bot(runner_args: RunnerArguments) -> None:
    config = select_config(os.getenv("VOICE_AGENT_CONFIG", "C"))
    transport_params: dict[str, Callable[[], DailyParams]] = {
        "daily": lambda: DailyParams(audio_in_enabled=True, audio_out_enabled=True),
    }
    transport = await create_transport(runner_args, transport_params)
    await run_bot(transport, runner_args, config)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
