"""JSON-lines logs of one call, written to the folder in VOICE_AGENT_LOG_DIR.

turns.jsonl has one line per caller turn that got a reply. stages_s splits the
wait by Pipecat's latency contribution keys (endpointing_wait, transcription,
turn_detection, llm_inference, sentence_aggregation, speech_synthesis,
output_transport, pipeline). user_turn_s is the time from the caller's last
speech to the end of the turn. When the final transcript arrives before the VAD
stop, Pipecat cannot name transcription and turn_detection, so they are missing
and their time is in pipeline. user_turn_s still covers them.

assistant_turns.jsonl has one line per bot reply, the greeting included.
generated_text is what the LLM (or the greeting) produced. committed_text is
what the assistant context kept, which for an interrupted reply is only the
words the caller heard. stop_latency_s is the server time from the VAD event for
the caller's speech to the bot audio stop. It is null when the bot was silent.
It leaves out the VAD confirmation window (0.2 s by default) and the network. A
response cancelled before its first word gets no line.
"""

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.observers.user_bot_latency_observer import (
    LatencyBreakdown,
    UserBotLatencyObserver,
)
from pipecat.processors.aggregators.llm_response_universal import (
    AssistantTurnStoppedMessage,
    LLMAssistantAggregator,
)
from pipecat.processors.frame_processor import FrameDirection


@dataclass(frozen=True)
class TurnRecord:
    turn: int
    config: str
    user_bot_latency_s: float
    user_turn_s: float | None
    stages_s: dict[str, float]


@dataclass(frozen=True)
class AssistantRecord:
    reply: int
    greeting: bool
    interrupted: bool
    generated_text: str
    committed_text: str
    stop_latency_s: float | None


def append_line(path: Path, record: TurnRecord | AssistantRecord) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(asdict(record)) + "\n")


class CallLog(BaseObserver):
    def __init__(self, log_dir: Path, config: str):
        super().__init__(observe_every_push=False)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._turns_path = log_dir / "turns.jsonl"
        self._assistant_path = log_dir / "assistant_turns.jsonl"
        self._config = config
        self._turn = 0
        self._reply = 0
        self._latency_s: float | None = None
        self._generated: list[str] = []
        self._greeting = False
        self._bot_speaking = False
        self._interrupt_ns: int | None = None
        self._stop_latency_s: float | None = None
        self._held: AssistantRecord | None = None

    def attach(
        self, latency: UserBotLatencyObserver, assistant: LLMAssistantAggregator
    ) -> None:
        latency.add_event_handler("on_latency_measured", self._on_latency_measured)
        latency.add_event_handler("on_latency_breakdown", self._on_latency_breakdown)
        assistant.add_event_handler(
            "on_assistant_turn_stopped", self._on_assistant_turn_stopped
        )

    async def on_push_frame(self, data: FramePushed) -> None:
        if data.direction is not FrameDirection.DOWNSTREAM:
            return
        frame = data.frame
        match frame:
            case LLMFullResponseStartFrame():
                self._generated, self._greeting = [], False
            case LLMTextFrame():
                self._generated.append(frame.text)
            case TTSSpeakFrame():
                self._generated, self._greeting = [frame.text], True
            case VADUserStartedSpeakingFrame() if self._bot_speaking:
                self._interrupt_ns = data.timestamp
            case BotStartedSpeakingFrame():
                self._bot_speaking = True
                self._interrupt_ns = self._stop_latency_s = None
            case BotStoppedSpeakingFrame():
                self._bot_speaking = False
                self._on_bot_stopped(data.timestamp)

    def _on_bot_stopped(self, now_ns: int) -> None:
        if self._interrupt_ns is None:
            return
        stop_latency_s = round((now_ns - self._interrupt_ns) / 1e9, 3)
        self._interrupt_ns = None
        if self._held:
            append_line(
                self._assistant_path, replace(self._held, stop_latency_s=stop_latency_s)
            )
            self._held = None
        else:
            self._stop_latency_s = stop_latency_s

    async def cleanup(self) -> None:
        await super().cleanup()
        if self._held:
            append_line(self._assistant_path, self._held)
            self._held = None

    # Pipecat runs these handlers as tasks in the order it raises the events, so
    # the latency event always arrives before the breakdown event for the same turn.
    async def _on_latency_measured(self, _source: object, latency_s: float) -> None:
        self._latency_s = latency_s

    async def _on_latency_breakdown(
        self, _source: object, breakdown: LatencyBreakdown
    ) -> None:
        if self._latency_s is None:
            return
        stages_s: dict[str, float] = {}
        for part in breakdown.contributions:
            stages_s[part.key] = stages_s.get(part.key, 0.0) + part.duration_secs
        self._turn += 1
        user_turn_s = breakdown.user_turn_secs
        record = TurnRecord(
            turn=self._turn,
            config=self._config,
            user_bot_latency_s=round(self._latency_s, 3),
            user_turn_s=None if user_turn_s is None else round(user_turn_s, 3),
            stages_s={key: round(secs, 3) for key, secs in stages_s.items()},
        )
        append_line(self._turns_path, record)
        self._latency_s = None

    async def _on_assistant_turn_stopped(
        self, _source: object, message: AssistantTurnStoppedMessage
    ) -> None:
        generated_text = "".join(self._generated)
        if not (generated_text or message.content):
            return
        self._reply += 1
        record = AssistantRecord(
            reply=self._reply,
            greeting=self._greeting,
            interrupted=message.interrupted,
            generated_text=generated_text,
            committed_text=message.content,
            stop_latency_s=None,
        )
        if message.interrupted and self._stop_latency_s is not None:
            record = replace(record, stop_latency_s=self._stop_latency_s)
        elif message.interrupted and self._bot_speaking:
            self._held = record
            return
        self._stop_latency_s = None
        append_line(self._assistant_path, record)
