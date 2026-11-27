# voice-agent-demo

A restaurant reservation voice agent on Pipecat 1.15 and Daily (Deepgram STT, Cartesia TTS), built to measure what a caller actually hears rather than only server-side logs.

Write-up: [What callers actually hear on a voice AI agent](https://jdwilson.ca/voice-agent).

## Caller-side measurement

`scripts/voice-verify` joins a fresh Daily room as a headless `daily-python` caller, plays five recorded reservation lines, records `bot.wav`, and measures the gap from the end of each line to the first bot audio back. `turn_logs.py` logs Pipecat's own latency breakdown next to it so both views can be compared with `summarize.py`.

## Lead config and key findings

Default config is **C** (Claude Haiku 5.5 with thinking off, local smart-turn v3 with `stop_secs` at 1.0 s). Full tables and notes are in [RESULTS.md](./RESULTS.md).

| Config | LLM | End-of-turn rule | Caller gap median (8 calls) |
| --- | --- | --- | --- |
| A | OpenAI `gpt-4.1` (dated baseline, retires 2027-01-14) | smart-turn, `stop_secs` 3.0 s | 1.17 s (1.21 s on 2026-11-17 control) |
| B | Claude Haiku 5.5, thinking off | smart-turn, `stop_secs` 3.0 s | 1.33 s |
| **C** | **Claude Haiku 5.5, thinking off** | **smart-turn, `stop_secs` 1.0 s** | **1.35 s** (p95 1.54 s, max 1.56 s) |
| D | Claude Haiku 5.5, thinking off | speech timeout 0.6 s | 1.85 s |
| E | OpenAI `gpt-6-luna`, reasoning effort `low` | smart-turn, `stop_secs` 3.0 s | 1.65 s (p95 2.25 s, max 2.71 s) |

- **Why config C over B.** On synthetic speech, `stop_secs` at 3.0 s and 1.0 s looked almost identical (1.33 s vs. 1.35 s). On a human browser call, smart-turn held a couple of short turns until the full timeout. At 3.0 s those replies took 4 to 5 s, while at 1.0 s the slowest reply was 2.4 s.
- **Barge-in on config C.** Across 5 scripted calls, bot audio stopped 0.50 to 0.57 s after the caller spoke over a reply and stayed silent for over 4 s.
- **`gpt-4.1` vs. `gpt-6-luna` (config E).** Across 8 alternating rounds on 2026-11-17, config E was 0.43 s slower at the median (1.647 s vs. 1.214 s unrounded) and slower in all 8 rounds (by 0.31 to 0.64 s). Almost all of that difference sat in LLM time (0.92 s vs. 0.50 s median). One of 9 config E calls missed the 15 s reply limit (LLM time to first output hit 7.22 s and 9.38 s). With that failed call included (45 turns), config E p95 is 2.64 s and max is 17.46 s.
- **Bot crash mid-call ([pipecat #6440](https://github.com/pipecat-ai/pipecat/issues/6440)).** Related to `pipecat #6440`, where a dropped WebSocket transport skips hang-up, sending `SIGKILL` to `bot.py` 1.0 s into a reply left the caller on a silent line for the full 120 s watched (4 of 4 runs). Running under `supervise.py`, which watches for child exit and calls Daily's REST API to eject the room, ended the call in 0.25 to 0.48 s (median 0.28 s, 5 of 5 runs).

## Limits

- Main latency, barge-in, and crash runs used a synthetic macOS `say` voice on one Mac and one network.
- Caller-side gaps include network delay in both directions and exclude browser audio delay.
- Barge-in was tested on config C only (5 calls).
- Human-voice testing was one call per config for A to D (7 to 9 turns each, bot-side logs only) and none on config E.
- 40 turns per config compares these setups on one machine and is not enough to claim a p99.
- Config E was tested only at reasoning effort `low` on the default tier, and asked for a calendar date after "Tuesday" in 8 of 8 calls while config A didn't.
- None of the results above include a phone leg (PSTN or SIP). `voice-verify dial` adds one, see [Dial-out to a phone line](#dial-out-to-a-phone-line).
- `supervise.py` only catches a process exit. A bot that freezes while staying alive gets past it and would need a heartbeat.

## Running locally

Requires Python 3.13, `uv`, macOS `say` and `ffmpeg` (for `scripts/voice-verify`), plus API keys in `.env` (see `.env.example`).

```sh
uv sync
cp .env.example .env

# Run the supervised bot against an existing Daily room (default config C)
DAILY_ROOM_URL=https://<domain>.daily.co/<room> VOICE_AGENT_CONFIG=C uv run supervise.py -d

# Run a scripted caller-side check (greeting | turns | barge-in | bot-death)
R=verify-evidence/$(date -u +%Y%m%dT%H%M%SZ)-turns
VOICE_AGENT_LOG_DIR=$PWD/$R/bot-logs scripts/voice-verify launch --bot-dir . --run-dir $R
scripts/voice-verify doctor --run-dir $R
scripts/voice-verify call --run-dir $R --scenario turns
scripts/voice-verify check-logs --run-dir $R --scenario turns
scripts/voice-verify cleanup --run-dir $R

# Print a latency table from run dirs and run unit tests
uv run summarize.py verify-evidence/<run-dir>
uv run pytest
```

## Dial-out to a phone line

`scripts/voice-verify dial` calls a real phone number from a private Daily room and measures the call like a local one. Each call runs one scenario: `greeting`, `turns` or `barge-in`. It needs `DAILY_API_KEY` in `.env`. To transcribe the greeting, set `DEEPGRAM_API_KEY`. To skip it, pass `--no-transcribe`.

```sh
R=verify-evidence/$(date -u +%Y%m%dT%H%M%SZ)-dial
scripts/voice-verify dial --to +1XXXXXXXXXX --scenario turns --run-dir $R
scripts/voice-verify dial --to +1XXXXXXXXXX --scenario barge-in --run-dir $R --lines-file lines.json
```

- `--lines-file` reads JSON like `{"turns": ["Hi, I'd like to book."], "barge": ["a long question", "Wait, stop."]}`. It replaces the default caller lines. `turns` needs at least one line. `barge` needs two different lines.
- `--caller-id` takes a Daily callerId UUID. Without it, Daily uses the domain's purchased number.
- `--rate-limit-file` sets the call count file. The default is `~/.local/state/voice-verify/dial-counts.json`.
- Evidence goes to `<run-dir>/<scenario>/`: `events.jsonl`, `result.json`, mono `bot.wav` and stereo `call.wav` (caller left, callee right). Phone numbers are masked as `***1234`.
- Exit code 0 means every check passed. Code 1 means a check failed. Code 2 means a usage error.

Safety rails:

- **Disclosure first.** Before any scenario line, the caller plays a spoken notice that this is an automated, recorded test call. The same text prints to the terminal. Its reply is not counted as a turn.
- **3 calls a day per number.** The count is per local day and is stored under the SHA-256 of the number, never the number. The command refuses a fourth call before it creates a room. A call that nobody answers still counts.
- **`+1` only.** `--to` must be `+1` followed by ten digits, the first digit 2 to 9. Any other number fails before any room or call.
- **Short calls.** The room is private and deleted after the call. The command waits 35 s for an answer and ends a call after 110 s.

Phone lines add 20 to 60 ms noise blips. A bot speech segment counts as a reply only when it lasts at least 0.15 s (`MIN_REPLY_SPEECH_S`). `result.json` records the value as `parameters.min_reply_speech_s`. Local calls use no minimum.
