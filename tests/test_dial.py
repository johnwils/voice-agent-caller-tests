"""Unit tests for PSTN dial-out in scripts/voice-verify."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import wave
from array import array
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from summarize import collect, render

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "voice-verify"
_LOADER = SourceFileLoader("voice_verify", str(_PATH))
_module = ModuleType("voice_verify")
_module.__file__ = str(_PATH)
_module.__loader__ = _LOADER
sys.modules["voice_verify"] = _module
_LOADER.exec_module(_module)
voice_verify: Any = _module

NUMBER = "+14155552671"
TODAY = "2026-11-24"

# Bot speech from a PSTN barge-in test run, as
# (bot_speech_start t, bot_speech_stop t). The disclosure played from 11.7073 to
# 21.0273. The three short spans are noise blips of 0.02, 0.04 and 0.04 s.
SAMPLE_DISCLOSURE_START = 11.7073
SAMPLE_BARGE_IN_SPEECH = [
    (6.3753, 9.5153),
    (11.3759, 12.3948),
    (18.2556, 18.2756),
    (21.8953, 21.9353),
    (22.9956, 23.0359),
]
# Longest blip and shortest real reply observed in PSTN dial runs
# (67.2069 to 67.3869 s, 15 dB above threshold).
LONGEST_BLIP_S = 0.0403
SHORTEST_REAL_REPLY_S = 0.18


def tone(amplitude: int, count: int | None = None) -> bytes:
    samples = voice_verify.CHUNK if count is None else count
    return array("h", [amplitude] * samples).tobytes()


@pytest.fixture
def session(tmp_path: Path) -> Any:
    folder = tmp_path / "scenario"
    folder.mkdir()
    value = voice_verify.Session(
        folder, None, voice_verify.MAX_CALL_S, audio_gate_open=False
    )
    try:
        yield value
    finally:
        if not value.events_fh.closed:
            value.events_fh.close()


@pytest.fixture
def make_session(tmp_path: Path) -> Any:
    opened: list[Any] = []

    def make(**kwargs: Any) -> Any:
        folder = tmp_path / f"scenario-{len(opened)}"
        folder.mkdir()
        value = voice_verify.Session(
            folder, None, voice_verify.MAX_CALL_S, audio_gate_open=True, **kwargs
        )
        opened.append(value)
        return value

    yield make
    for value in opened:
        if not value.events_fh.closed:
            value.events_fh.close()


def replay(session: Any, spans: list[tuple[float, float]], until: float) -> None:
    """Feed 20 ms chunks from t=0. A chunk is loud when its middle is inside a span."""
    step = voice_verify.CHUNK / voice_verify.RATE
    for index in range(round(until / step)):
        end = (index + 1) * step
        middle = end - step / 2
        loud = any(begin <= middle < stop for begin, stop in spans)
        session._ingest(tone(3000 if loud else 0), end)


@pytest.mark.parametrize(
    "number",
    [
        "+14155552671",
        "+12025550123",
        "+14165550100",
        "+16045550100",
        "+12095550199",
    ],
)
def test_nanp_e164_accepts_us_and_ca_numbers(number: str) -> None:
    assert voice_verify.require_nanp(number) == number


@pytest.mark.parametrize(
    "number",
    [
        "+442071838750",
        "+1415555267",
        "+141555526711",
        "14155552671",
        "+1",
        "+10155552671",
        "+11155552671",
        "+1abc5552671",
        "+1415555267a",
        "",
        "+1 415 555 2671",
        "+14155552671 ",
    ],
)
def test_nanp_e164_rejects_bad_numbers(number: str) -> None:
    with pytest.raises(voice_verify.UsageError):
        voice_verify.require_nanp(number)


def test_dial_limit_allows_three_and_blocks_the_fourth(tmp_path: Path) -> None:
    path = tmp_path / "dial-counts.json"
    counts = [voice_verify.increment_dial_count(path, NUMBER, TODAY) for _ in range(3)]
    assert counts == [1, 2, 3]
    with pytest.raises(voice_verify.UsageError):
        voice_verify.increment_dial_count(path, NUMBER, TODAY)
    assert voice_verify.dial_count(path, NUMBER, TODAY) == 3
    with pytest.raises(voice_verify.UsageError):
        voice_verify.ensure_dial_allowed(path, NUMBER, TODAY)


def test_dial_limit_resets_on_the_next_local_date(tmp_path: Path) -> None:
    path = tmp_path / "dial-counts.json"
    for _ in range(3):
        voice_verify.increment_dial_count(path, NUMBER, TODAY)
    assert voice_verify.increment_dial_count(path, NUMBER, "2026-11-25") == 1
    assert voice_verify.dial_count(path, NUMBER, TODAY) == 3
    assert voice_verify.dial_count(path, NUMBER, "2026-11-25") == 1
    voice_verify.ensure_dial_allowed(path, NUMBER, "2026-11-25")


def test_dial_counts_store_the_sha256_and_not_the_number(tmp_path: Path) -> None:
    path = tmp_path / "state" / "dial-counts.json"
    voice_verify.increment_dial_count(path, NUMBER, TODAY)
    other = "+16045550100"
    voice_verify.increment_dial_count(path, other, TODAY)
    raw = path.read_text(encoding="utf-8")
    assert NUMBER not in raw
    assert other not in raw
    digest = hashlib.sha256(NUMBER.encode()).hexdigest()
    assert voice_verify.destination_hash(NUMBER) == digest
    stored = json.loads(raw)
    assert set(stored) == {digest, hashlib.sha256(other.encode()).hexdigest()}
    assert stored[digest] == {TODAY: 1}
    assert voice_verify.dial_count(path, "+12025550123", TODAY) == 0


def test_missing_dial_count_file_is_zero(tmp_path: Path) -> None:
    path = tmp_path / "missing.json"
    assert voice_verify.dial_count(path, NUMBER, TODAY) == 0
    voice_verify.ensure_dial_allowed(path, NUMBER, TODAY)


@pytest.mark.parametrize(
    ("noise_floor", "threshold"),
    [
        (-96.0, -40.0),
        (-60.0, -40.0),
        (-50.0, -40.0),
        (-35.0, -25.0),
        (-30.0, -20.0),
        (-28.0, -18.0),
        (-10.0, -18.0),
        (0.0, -18.0),
    ],
)
def test_speech_threshold_follows_the_noise_floor(
    noise_floor: float, threshold: float
) -> None:
    assert voice_verify.speech_threshold_dbfs(noise_floor) == threshold


def test_noise_floor_uses_quiet_audio_after_the_greeting() -> None:
    quiet = 32768 * 10 ** (-55 / 20)
    loud = 32768 * 10 ** (-10 / 20)
    floor = voice_verify.noise_floor_from_chunks(
        [
            (0.0, 1.0, loud, 16000),
            (1.0, 2.0, quiet, 8000),
            (2.0, 3.0, quiet, 8000),
        ],
        1.0,
        2.0,
    )
    assert floor == pytest.approx(-55.0, abs=0.05)
    assert voice_verify.speech_threshold_dbfs(floor) == -40.0
    assert voice_verify.noise_floor_from_chunks([(0.0, 0.5, quiet, 8000)], 1.0) is None


def test_ingest_uses_the_updated_threshold(session: Any) -> None:
    session.audio_gate_open = True
    session.set_speech_threshold(-18.0)
    session._ingest(tone(1000), 1.0)
    assert session.segments == []
    assert session.threshold_dbfs == -18.0
    session.set_speech_threshold(-40.0)
    session._ingest(tone(1000), 2.0)
    assert session.segments
    assert session.threshold_dbfs == -40.0


def test_call_wav_is_stereo_and_pads_the_shorter_leg(tmp_path: Path) -> None:
    caller = array("h", [1, 2, 3]).tobytes()
    callee = array("h", [4, 5]).tobytes()
    path = tmp_path / "call.wav"
    voice_verify.write_call_wav(path, caller, callee)
    with wave.open(str(path)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (
            2,
            2,
            16000,
        )
        frames = wav.readframes(wav.getnframes())
    samples = array("h")
    samples.frombytes(frames)
    assert list(samples[0::2]) == [1, 2, 3]
    assert list(samples[1::2]) == [4, 5, 0]

    swapped = tmp_path / "swapped.wav"
    voice_verify.write_call_wav(swapped, callee, caller)
    with wave.open(str(swapped)) as wav:
        frames = wav.readframes(wav.getnframes())
    samples = array("h")
    samples.frombytes(frames)
    assert list(samples[0::2]) == [4, 5, 0]
    assert list(samples[1::2]) == [1, 2, 3]


def test_recordings_keep_mono_bot_wav_and_aligned_stereo(
    session: Any, tmp_path: Path
) -> None:
    caller = array("h", [7, 8]).tobytes()
    callee = array("h", [9]).tobytes()
    session.caller_pcm.extend(caller)
    session.pcm.extend(callee)
    voice_verify.write_recordings(tmp_path, session)
    with wave.open(str(tmp_path / "bot.wav")) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (
            1,
            2,
            16000,
        )
        assert wav.readframes(wav.getnframes()) == callee
    with wave.open(str(tmp_path / "call.wav")) as wav:
        assert wav.getnchannels() == 2
        mixed = array("h")
        mixed.frombytes(wav.readframes(wav.getnframes()))
    assert list(mixed[0::2]) == [7, 8]
    assert list(mixed[1::2]) == [9, 0]


def test_ringback_is_ignored_until_answer_and_greeting_uses_answered_t(
    session: Any,
) -> None:
    session.joined_t = 0.0
    session._ingest(tone(20000), 5.0)
    assert session.pcm == bytearray()
    assert session.segments == []
    assert session.loud_chunks == []

    session.answered_t = 10.0
    session.record_origin = 10.0
    session.audio_gate_open = True
    session._ingest(tone(1000), 11.0)
    heard = array("h")
    heard.frombytes(bytes(session.pcm))
    assert 20000 not in heard
    assert 1000 in heard
    assert session.segments

    result = voice_verify.Result()
    voice_verify.evaluate_greeting(session, result)
    chunk_s = voice_verify.CHUNK / voice_verify.RATE
    assert result.measurements["join_to_first_bot_audio_s"] == pytest.approx(
        1.0 - chunk_s, abs=0.001
    )
    assert result.checks[0]["pass"] is True
    assert "dialout_answered" in result.checks[0]["detail"]


def test_answer_opens_the_gate_and_redacts_phone_numbers(session: Any) -> None:
    phone = "+14155552671"
    origin = "+12095550199"
    session.on_dialout_answered(
        {
            "destination": phone,
            "origin": origin,
            "provider": "signalwire",
            "sessionId": "6f1c1d9a-2b5e-4c3a-9d0e-111111111111",
        }
    )
    assert session.audio_gate_open is True
    assert session.answered_t is not None
    assert session.record_origin == session.answered_t
    session._ingest(tone(8000), session.answered_t + 0.4)
    assert session.segments
    result = voice_verify.Result()
    voice_verify.evaluate_greeting(session, result)
    delay = result.measurements["join_to_first_bot_audio_s"]
    assert delay == pytest.approx(
        0.4 - voice_verify.CHUNK / voice_verify.RATE, abs=0.02
    )
    assert delay < 1.0

    raw = Path(session.events_fh.name).read_text(encoding="utf-8")
    assert phone not in raw
    assert origin not in raw
    assert "***2671" in raw
    assert "***0199" in raw
    assert "6f1c1d9a-2b5e-4c3a-9d0e-111111111111" in raw
    assert "dialout_answered" in raw


def test_caller_audio_is_recorded_only_while_the_gate_is_open(session: Any) -> None:
    class FakeMic:
        def __init__(self) -> None:
            self.written: list[bytes] = []

        def write_frames(self, chunk: bytes) -> None:
            self.written.append(chunk)

    mic = FakeMic()
    session.mic = mic
    silence = b"\x00\x00" * 4
    speech = tone(50, 4)
    session._write_mic(silence)
    assert session.caller_pcm == bytearray()
    assert mic.written == [silence]
    session.audio_gate_open = True
    session._write_mic(speech)
    assert bytes(session.caller_pcm) == speech


def test_pre_answer_stop_aborts_without_logging_the_number(session: Any) -> None:
    session.on_dialout_stopped({"destination": NUMBER, "sessionId": "abc"})
    assert session.answered_t is None
    assert session.fatal == "dial-out stopped before the call was answered"
    raw = Path(session.events_fh.name).read_text(encoding="utf-8")
    assert NUMBER not in raw
    assert "***2671" in raw
    stopped = json.loads(raw.splitlines()[0])
    assert stopped["event"] == "dialout_stopped"
    ended = json.loads(raw.splitlines()[1])
    assert ended["event"] == "call_state"
    assert ended["state"] == "left"
    assert ended["self_initiated"] is False


def test_warmup_disclosure_is_excluded_from_turn_gaps(session: Any) -> None:
    session.plays.append(
        {
            "text": voice_verify.DISCLOSURE,
            "start": 1.0,
            "stop": 2.0,
            "warmup": True,
        }
    )
    for index, text in enumerate(voice_verify.TURN_LINES):
        session.plays.append(
            {
                "text": text,
                "start": 3.0 + index,
                "stop": 3.5 + index,
                "warmup": False,
            }
        )
    result = voice_verify.Result()
    voice_verify.evaluate_turns(session, result)
    lines = [turn["line"] for turn in result.measurements["turns"]]
    assert lines == list(voice_verify.TURN_LINES)


def test_echo_ignores_the_barge_in_line(session: Any) -> None:
    session.plays = [
        {"text": voice_verify.DISCLOSURE, "start": 1.0, "stop": 2.0, "warmup": True},
        {"text": voice_verify.BARGE_LINE_2, "start": 5.0, "stop": 6.0, "warmup": False},
    ]
    session.loud_chunks = [(1.2, 1.3), (5.2, 5.4), (7.0, 7.1)]
    assert voice_verify.measure_echo(session) == (1, True)
    session.loud_chunks = [(5.2, 5.4)]
    assert voice_verify.measure_echo(session) == (0, False)


@pytest.mark.parametrize(
    "transcript",
    [
        "record",
        "This call is recorded.",
        "RECORDING in progress",
        "we Record calls",
    ],
)
def test_recording_disclosed_matches_the_greeting_words(transcript: str) -> None:
    assert voice_verify.recording_disclosed(transcript) is True


@pytest.mark.parametrize("transcript", ["", "hello there", "please hold"])
def test_recording_disclosed_is_false_without_those_words(transcript: str) -> None:
    assert voice_verify.recording_disclosed(transcript) is False


def test_greeting_pcm_stops_at_the_disclosure(session: Any) -> None:
    session.answered_t = 5.0
    session.disclosure_t = 7.0
    session.pcm.extend(b"\x01\x00" * (voice_verify.RATE * 4))
    assert len(voice_verify.greeting_pcm(session)) == voice_verify.RATE * 2 * 2
    session.disclosure_t = None
    assert len(voice_verify.greeting_pcm(session)) == voice_verify.RATE * 4 * 2


def _run(root: Path, name: str, config: str, leg: str | None) -> Path:
    run = root / name
    (run / "turns").mkdir(parents=True)
    (run / "bot-logs").mkdir()
    payload: dict[str, Any] = {"measurements": {"turns": [{"gap_s": 1.0}]}}
    if leg is not None:
        payload["leg"] = leg
    (run / "turns" / "result.json").write_text(json.dumps(payload), encoding="utf-8")
    line = {"turn": 1, "config": config, "user_bot_latency_s": 0.5}
    (run / "bot-logs" / "turns.jsonl").write_text(
        json.dumps(line) + "\n", encoding="utf-8"
    )
    return run


def test_summary_prints_pstn_webrtc_and_legacy_legs(tmp_path: Path) -> None:
    pstn = render(collect([_run(tmp_path, "pstn", "C", "pstn")]))
    webrtc = render(collect([_run(tmp_path, "webrtc", "A", "webrtc")]))
    legacy = render(collect([_run(tmp_path, "legacy", "B", None)]))
    assert "leg: pstn" in pstn.splitlines()
    assert "leg: webrtc" in webrtc.splitlines()
    assert "leg: webrtc" in legacy.splitlines()
    for text in (pstn, webrtc, legacy):
        assert "| Caller-side gap |" in text
        assert text.splitlines()[0].startswith("### Config ")


def test_summary_allows_external_pstn_run_without_bot_logs(tmp_path: Path) -> None:
    run = tmp_path / "external-agent"
    (run / "turns").mkdir(parents=True)
    payload = {"leg": "pstn", "measurements": {"turns": [{"gap_s": 1.25}]}}
    (run / "turns" / "result.json").write_text(json.dumps(payload), encoding="utf-8")
    out = render(collect([run]))
    assert "### Config external-agent" in out
    assert "leg: pstn" in out.splitlines()
    assert "| Caller-side gap | 1 | 1.250 |" in out
    assert "| Bot-side user_bot_latency_s | 0 | - | - | - | - |" in out


LINES_FILE = {
    "turns": ["Hi, a table for two.", "Friday.", "Eight o'clock."],
    "barge": ["Tell me about every dessert on the menu.", "Sorry, stop a moment."],
}


def write_lines_file(path: Path, payload: object) -> Path:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    path.write_bytes(raw)
    return path


INVALID_LINES_FILES = [
    pytest.param(b"{not json", "not valid UTF-8 JSON", id="bad-json"),
    pytest.param(b"", "not valid UTF-8 JSON", id="empty-file"),
    pytest.param(b"\xff\xfe{}", "not valid UTF-8 JSON", id="not-utf8"),
    pytest.param([], "exactly the keys", id="top-level-list"),
    pytest.param({"turns": ["a"]}, "exactly the keys", id="missing-barge"),
    pytest.param({"barge": ["a", "b"]}, "exactly the keys", id="missing-turns"),
    pytest.param({**LINES_FILE, "disclosure": "x"}, "exactly the keys", id="extra-key"),
    pytest.param({**LINES_FILE, "turns": "Hi"}, '"turns" must be', id="turns-string"),
    pytest.param({**LINES_FILE, "turns": []}, '"turns" must be', id="turns-empty"),
    pytest.param({**LINES_FILE, "turns": ["a", 3]}, '"turns"[1]', id="turns-number"),
    pytest.param({**LINES_FILE, "turns": [None]}, '"turns"[0]', id="turns-null"),
    pytest.param(
        {**LINES_FILE, "turns": ["a", ""]}, '"turns"[1]', id="turns-empty-str"
    ),
    pytest.param({**LINES_FILE, "turns": [" \t"]}, '"turns"[0]', id="turns-blank-str"),
    pytest.param({**LINES_FILE, "barge": "ab"}, "exactly two", id="barge-string"),
    pytest.param({**LINES_FILE, "barge": ["a"]}, "exactly two", id="barge-one"),
    pytest.param({**LINES_FILE, "barge": list("abc")}, "exactly two", id="barge-three"),
    pytest.param(
        {**LINES_FILE, "barge": ["a", ""]}, '"barge"[1]', id="barge-empty-str"
    ),
    pytest.param({**LINES_FILE, "barge": [1, "b"]}, '"barge"[0]', id="barge-number"),
    pytest.param({**LINES_FILE, "barge": ["a", "a"]}, "must differ", id="barge-same"),
]


def test_load_script_parses_a_valid_file(tmp_path: Path) -> None:
    path = write_lines_file(tmp_path / "lines.json", LINES_FILE)
    script = voice_verify.load_script(str(path))
    assert list(script.turns) == LINES_FILE["turns"]
    assert script.barge == tuple(LINES_FILE["barge"])
    assert script.source == str(path.resolve())


@pytest.mark.parametrize(("payload", "fragment"), INVALID_LINES_FILES)
def test_load_script_rejects_an_invalid_file(
    tmp_path: Path, payload: object, fragment: str
) -> None:
    path = write_lines_file(tmp_path / "lines.json", payload)
    with pytest.raises(voice_verify.UsageError, match=re.escape(fragment)):
        voice_verify.load_script(str(path))


@pytest.mark.parametrize("name", ["missing.json", "", "."])
def test_load_script_rejects_a_missing_file_or_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(voice_verify.UsageError, match="cannot be read"):
        voice_verify.load_script(name)


class DialStubs:
    """The environment cmd_dial gets. It records every step that leaves the process."""

    def __init__(self) -> None:
        self.env_checks: list[list[str]] = []
        self.rooms: list[str] = []
        self.prepared: list[str] = []
        self.played: list[str] = []

    def require(self, names: list[str]) -> None:
        self.env_checks.append(names)

    def get(self, name: str) -> str | None:
        return None

    @property
    def untouched(self) -> bool:
        return not (self.env_checks or self.rooms or self.prepared or self.played)


@pytest.fixture
def dial_stubs(monkeypatch: pytest.MonkeyPatch) -> DialStubs:
    stubs = DialStubs()

    class QuietSession(voice_verify.Session):
        def join(self, room_url: str, token: str) -> None:
            pass

        def start_dialout(self, phone: str, caller_id: str | None) -> None:
            pass

        def wait_for_answer(self, timeout: float) -> None:
            pass

        def wait_until(self, predicate: Any, timeout: float) -> bool:
            return True

        def play(self, text: str, pcm: bytes, *, warmup: bool = False) -> dict:
            stubs.played.append(text)
            start = 10.0 + 2 * len(self.plays)
            item = {
                "text": text,
                "pcm": pcm,
                "index": len(self.plays),
                "warmup": warmup,
                "start": start,
                "stop": start + 0.5,
            }
            self.plays.append(item)
            self.segments.append([start + 0.6, start + 0.9])
            return item

    def prepare_line(run_dir: Path, text: str) -> bytes:
        stubs.prepared.append(text)
        return b"\x00\x00"

    def create_dial_room(env: Any) -> dict:
        stubs.rooms.append("room")
        return {"name": "room-1", "url": "https://example.invalid/room-1"}

    def no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the test must not reach the Daily API")

    monkeypatch.setattr(voice_verify, "Session", QuietSession)
    monkeypatch.setattr(
        voice_verify, "Daily", type("Daily", (), {"init": lambda: None})
    )
    monkeypatch.setattr(voice_verify, "prepare_line", prepare_line)
    monkeypatch.setattr(voice_verify, "create_dial_room", create_dial_room)
    monkeypatch.setattr(voice_verify, "mint_owner_token", lambda env, name: "token")
    monkeypatch.setattr(voice_verify, "delete_dial_room", lambda env, name: None)
    monkeypatch.setattr(voice_verify, "daily_rest", no_network)
    monkeypatch.setattr(voice_verify, "http", no_network)
    monkeypatch.setattr(voice_verify, "local_today", lambda: TODAY)
    return stubs


def dial_args(tmp_path: Path, scenario: str, *extra: str) -> Any:
    return voice_verify.build_parser().parse_args(
        [
            *("dial", "--to", NUMBER, "--scenario", scenario),
            *("--run-dir", str(tmp_path / "run")),
            *("--rate-limit-file", str(tmp_path / "counts.json")),
            "--no-transcribe",
            *extra,
        ]
    )


def dial_result(tmp_path: Path, scenario: str) -> dict:
    return json.loads(
        (tmp_path / "run" / scenario / "result.json").read_text(encoding="utf-8")
    )


def named_check(result: dict, name: str) -> dict:
    return next(check for check in result["checks"] if check["name"] == name)


def test_lines_file_flag_belongs_to_the_dial_subcommand_only(tmp_path: Path) -> None:
    assert dial_args(tmp_path, "turns").lines_file is None
    assert dial_args(tmp_path, "turns", "--lines-file", "x.json").lines_file == "x.json"
    parser = voice_verify.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["call", "--run-dir", "r", "--scenario", "turns", "--lines-file", "x"]
        )


@pytest.mark.parametrize(
    ("payload", "name"),
    [
        (b"{not json", "lines.json"),
        ({**LINES_FILE, "barge": ["only one"]}, "lines.json"),
        ({**LINES_FILE, "turns": []}, "lines.json"),
        (None, "missing.json"),
        (None, ""),
    ],
    ids=["bad-json", "wrong-shape", "empty-turns", "missing-file", "empty-path"],
)
def test_dial_rejects_a_bad_lines_file_before_any_count_or_call(
    tmp_path: Path,
    dial_stubs: DialStubs,
    monkeypatch: pytest.MonkeyPatch,
    payload: object,
    name: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    if payload is not None:
        write_lines_file(tmp_path / name, payload)
    counts = tmp_path / "counts.json"
    for _ in range(2):
        voice_verify.increment_dial_count(counts, NUMBER, TODAY)
    before = counts.read_bytes()
    args = dial_args(tmp_path, "turns", "--lines-file", name)
    with pytest.raises(voice_verify.UsageError, match="--lines-file"):
        voice_verify.cmd_dial(args, dial_stubs)
    assert counts.read_bytes() == before
    assert voice_verify.dial_count(counts, NUMBER, TODAY) == 2
    assert dial_stubs.untouched
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("greeting", [voice_verify.DISCLOSURE]),
        ("turns", [voice_verify.DISCLOSURE, *voice_verify.TURN_LINES]),
        (
            "barge-in",
            [
                voice_verify.DISCLOSURE,
                voice_verify.BARGE_LINE_1,
                voice_verify.BARGE_LINE_2,
            ],
        ),
    ],
)
def test_dial_without_a_lines_file_plays_the_default_lines(
    tmp_path: Path, dial_stubs: DialStubs, scenario: str, expected: list[str]
) -> None:
    voice_verify.cmd_dial(dial_args(tmp_path, scenario), dial_stubs)
    assert dial_stubs.played == expected
    assert dial_stubs.prepared == expected
    result = dial_result(tmp_path, scenario)
    assert "lines" not in result
    counts = tmp_path / "counts.json"
    assert voice_verify.dial_count(counts, NUMBER, TODAY) == 1
    if scenario == "turns":
        check = named_check(result, "every_line_gets_a_bot_reply")
        assert (check["value"], check["threshold"]) == (5, 5)


def test_dial_turns_use_the_lines_file_and_record_it(
    tmp_path: Path, dial_stubs: DialStubs
) -> None:
    constants = (
        list(voice_verify.TURN_LINES),
        voice_verify.BARGE_LINE_1,
        voice_verify.BARGE_LINE_2,
        voice_verify.DISCLOSURE,
    )
    path = write_lines_file(tmp_path / "lines.json", LINES_FILE)
    voice_verify.cmd_dial(
        dial_args(tmp_path, "turns", "--lines-file", str(path)), dial_stubs
    )
    expected = [voice_verify.DISCLOSURE, *LINES_FILE["turns"]]
    assert dial_stubs.played == expected
    assert dial_stubs.prepared == expected
    result = dial_result(tmp_path, "turns")
    assert result["lines"] == {"source": str(path.resolve()), **LINES_FILE}
    check = named_check(result, "every_line_gets_a_bot_reply")
    assert (check["value"], check["threshold"], check["pass"]) == (3, 3, True)
    assert [turn["line"] for turn in result["measurements"]["turns"]] == (
        LINES_FILE["turns"]
    )
    assert constants == (
        list(voice_verify.TURN_LINES),
        voice_verify.BARGE_LINE_1,
        voice_verify.BARGE_LINE_2,
        voice_verify.DISCLOSURE,
    )
    assert voice_verify.dial_count(tmp_path / "counts.json", NUMBER, TODAY) == 1


def test_dial_barge_in_uses_the_lines_file_and_records_it(
    tmp_path: Path, dial_stubs: DialStubs
) -> None:
    path = write_lines_file(tmp_path / "lines.json", LINES_FILE)
    voice_verify.cmd_dial(
        dial_args(tmp_path, "barge-in", "--lines-file", str(path)), dial_stubs
    )
    expected = [voice_verify.DISCLOSURE, *LINES_FILE["barge"]]
    assert dial_stubs.played == expected
    assert dial_stubs.prepared == expected
    result = dial_result(tmp_path, "barge-in")
    assert result["lines"] == {"source": str(path.resolve()), **LINES_FILE}
    assert result["measurements"]["barge_in_caller_play_start_t"] == 14.0
    assert named_check(result, "first_line_gets_a_reply")["pass"] is True


def test_echo_skips_the_scripts_interrupting_line_and_not_the_default(
    session: Any,
) -> None:
    script = voice_verify.Script(["a"], ("long line", "stop"))
    session.plays = [
        {"text": "stop", "start": 5.0, "stop": 6.0, "warmup": False},
        {"text": voice_verify.BARGE_LINE_2, "start": 8.0, "stop": 9.0, "warmup": False},
    ]
    session.loud_chunks = [(5.2, 5.4)]
    assert voice_verify.measure_echo(session, script) == (0, False)
    session.loud_chunks = [(8.2, 8.4)]
    assert voice_verify.measure_echo(session, script) == (1, True)


def test_turn_log_check_expects_the_turns_the_dial_played(tmp_path: Path) -> None:
    (tmp_path / "bot-logs").mkdir()
    rows = [{"turn": n, "config": "C", "user_bot_latency_s": 0.5} for n in (1, 2, 3)]
    (tmp_path / "bot-logs" / "turns.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    default = {"measurements": {"turns": [{"gap_s": 1.0}] * 3}}
    custom = {**default, "lines": {"source": "x", **LINES_FILE}}
    by_default, by_file = voice_verify.Result(), voice_verify.Result()
    voice_verify.check_turn_log(tmp_path, default, by_default)
    voice_verify.check_turn_log(tmp_path, custom, by_file)
    assert by_default.checks[0]["name"] == "turn_log_line"
    assert by_default.checks[0]["threshold"] == len(voice_verify.TURN_LINES)
    assert by_default.checks[0]["pass"] is False
    assert by_file.checks[0]["threshold"] == 3
    assert by_file.checks[0]["pass"] is True


def test_min_reply_speech_sits_between_the_blips_and_the_real_replies() -> None:
    assert LONGEST_BLIP_S < voice_verify.MIN_REPLY_SPEECH_S <= SHORTEST_REAL_REPLY_S


def test_session_counts_every_segment_by_default(make_session: Any) -> None:
    session = make_session()
    assert session.min_speech_s == 0.0
    replay(session, SAMPLE_BARGE_IN_SPEECH, 25.0)
    assert session.first_start_since(SAMPLE_DISCLOSURE_START) == pytest.approx(
        18.26, abs=0.001
    )


def test_blips_after_the_disclosure_are_not_a_reply(make_session: Any) -> None:
    session = make_session(min_speech_s=voice_verify.MIN_REPLY_SPEECH_S)
    replay(session, SAMPLE_BARGE_IN_SPEECH, 25.0)
    assert len(session.segments) == len(SAMPLE_BARGE_IN_SPEECH)
    assert session.first_start_since(SAMPLE_DISCLOSURE_START) is None
    assert session.wait_reply_start(SAMPLE_DISCLOSURE_START, 0.0) is None


def test_a_real_reply_after_the_blips_is_the_reply_start(make_session: Any) -> None:
    session = make_session(min_speech_s=voice_verify.MIN_REPLY_SPEECH_S)
    reply = (25.9, 27.9)
    replay(session, [*SAMPLE_BARGE_IN_SPEECH, reply], 30.0)
    start = session.wait_reply_start(SAMPLE_DISCLOSURE_START, 0.0)
    assert start == pytest.approx(reply[0], abs=0.02)


@pytest.mark.parametrize(
    ("length_s", "counts"),
    [
        (0.02, False),
        (LONGEST_BLIP_S, False),
        (0.10, False),
        (0.14, False),
        (0.16, True),
        (SHORTEST_REAL_REPLY_S, True),
        (2.0, True),
    ],
)
def test_reply_needs_the_minimum_speech_length(
    make_session: Any, length_s: float, counts: bool
) -> None:
    session = make_session(min_speech_s=voice_verify.MIN_REPLY_SPEECH_S)
    replay(session, [(10.0, 10.0 + length_s)], 13.0)
    assert (session.first_start_since(0.0) is not None) is counts


def test_a_segment_still_open_counts_once_it_is_long_enough(make_session: Any) -> None:
    session = make_session(min_speech_s=voice_verify.MIN_REPLY_SPEECH_S)
    step = voice_verify.CHUNK / voice_verify.RATE
    for index in range(1, 9):
        session._ingest(tone(3000), index * step)
        assert session.speaking is True
        expected = index * step >= voice_verify.MIN_REPLY_SPEECH_S
        assert (session.wait_reply_start(0.0, 0.0) is not None) is expected
    assert session.wait_reply_start(0.0, 0.0) == pytest.approx(0.0, abs=0.001)


def test_blips_do_not_pass_the_first_line_check_in_the_barge_in_run(
    make_session: Any,
) -> None:
    plays = [
        {"text": "long", "start": 21.0476, "stop": 25.3272, "warmup": False},
        {"text": "stop", "start": 25.3464, "stop": 29.9273, "warmup": False},
    ]
    script = voice_verify.Script(["a"], ("long", "stop"))
    outcomes = {}
    for name, kwargs in (
        ("default", {}),
        ("dial", {"min_speech_s": voice_verify.MIN_REPLY_SPEECH_S}),
    ):
        session = make_session(**kwargs)
        replay(session, SAMPLE_BARGE_IN_SPEECH, 30.0)
        session.plays = plays
        result = voice_verify.Result()
        voice_verify.evaluate_barge_in(session, result, script)
        outcomes[name] = named_check(
            {"checks": result.checks}, "first_line_gets_a_reply"
        )
    assert outcomes["default"]["value"] == pytest.approx(-3.432, abs=0.02)
    assert outcomes["dial"]["value"] is None
    assert outcomes["dial"]["pass"] is False


def test_dial_records_the_minimum_reply_speech_in_the_result(
    tmp_path: Path, dial_stubs: DialStubs
) -> None:
    voice_verify.cmd_dial(dial_args(tmp_path, "turns"), dial_stubs)
    parameters = dial_result(tmp_path, "turns")["parameters"]
    assert parameters["min_reply_speech_s"] == voice_verify.MIN_REPLY_SPEECH_S
