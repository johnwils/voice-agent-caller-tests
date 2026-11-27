# Results: latency, barge-in, and bot crash (2026-11-10 to 2026-11-17)

All scripted calls were placed with `scripts/voice-verify` between 2026-11-10 and 2026-11-17. Raw run folders stay in `verify-evidence/`, which git ignores. This file keeps the measured figures.

## Setup

- Bot: `bot.py` on Pipecat 1.15.0, Python 3.13, running on a Mac and joined to a Daily room.
- Speech to text: Deepgram. Text to speech: Cartesia. End of turn: Pipecat smart-turn v3 (local) or a fixed speech timeout.
- Caller: a headless `daily-python` client in a separate Daily room for each call. It plays lines in the macOS `say` voice and records the bot.
- Script for each call: five reservation lines, "Hi, I'd like to book a table.", "Four.", "Tuesday.", "Seven thirty.", "Yes."

| Config | LLM | End-of-turn rule |
|---|---|---|
| A | OpenAI `gpt-4.1` (dated baseline, retires 2027-01-14) | smart-turn, `stop_secs` 3.0 |
| B | Claude Haiku 5.5, thinking off | smart-turn, `stop_secs` 3.0 |
| C | Claude Haiku 5.5, thinking off | smart-turn, `stop_secs` 1.0 |
| D | Claude Haiku 5.5, thinking off | speech timeout 0.6 s |

## Latency: 8 calls per config, 40 turns each

The order of configs rotated from round to round. One config C call failed: the synthetic voice did not finish its last line, so that call is left out and was run again.

- **Caller-side gap:** from the end of the caller's line to the first bot audio the caller receives. It includes network delay in both directions, but not a browser's audio delay.
- **Bot-side latency:** Pipecat's `UserBotLatencyObserver`, as written to `turns.jsonl`.

| Config | Caller gap median | Caller gap p95 | Caller gap max | Bot-side median | Bot-side p95 |
|---|---|---|---|---|---|
| A | 1.17 s | 1.60 s | 1.78 s | 1.00 s | 1.32 s |
| B | 1.33 s | 1.52 s | 1.56 s | 1.19 s | 1.30 s |
| C | 1.35 s | 1.54 s | 1.56 s | 1.18 s | 1.32 s |
| D | 1.85 s | 2.03 s | 2.16 s | 1.64 s | 1.75 s |

The p95 values use linear interpolation over 40 samples. Rebuild a table with `uv run summarize.py <run dirs>`.

## Barge-in: config C, 5 calls

In each call the caller asks for a long reply, then speaks over it 1.0 s after the bot starts. Pass means bot audio stops within 1.5 s and stays silent for at least 0.5 s. Speech means louder than -40 dBFS.

| Run | Bot stopped after | Silent for | Result |
|---|---|---|---|
| 1 | 0.51 s | 4.08 s | pass |
| 2 | 0.57 s | 4.02 s | pass |
| 3 | 0.50 s | 4.08 s | pass |
| 4 | 0.56 s | 4.03 s | pass |
| 5 | 0.57 s | 4.01 s | pass |

## What this shows, and what it does not

- Config A has the lowest median gap. Its tail is wider than B and C.
- B and C differ by 0.02 s. With this voice, a smart-turn `stop_secs` of 3.0 or 1.0 made no measurable difference. Inference: smart-turn ends these short turns well before either timeout.
- D, the fixed 0.6 s speech timeout, is about 0.5 s slower than C at the median.
- Every call used a synthetic `say` voice on one Mac and one network. A human voice can change the end-of-turn judgement. These runs do not show whether any rule cuts a real caller off.
- Each config has 40 turns. That is enough to rank A to D on this setup, not to promise a p99.

## Human voice: one call per config, 2026-11-12

I placed one call per config from Chrome with a headset, through the Daily room page. Each call: the five reservation lines, my name when the bot asked, one sentence with a pause in the middle ("Actually, can you make that for ... six people"), and one barge-in on a menu question.

These are bot-side numbers only, from `turns.jsonl`. A browser call records no caller-side gap.

| Config | Turns | Bot-side median | Min | Max | Turns held by the end-of-turn rule |
|---|---|---|---|---|---|
| A | 8 | 1.52 s | 0.99 s | 4.19 s | 3, each a 3.2 s wait |
| B | 7 | 1.38 s | 1.20 s | 5.04 s | 2, each a 3.2 s wait |
| C | 9 | 1.27 s | 1.16 s | 2.37 s | 2, each a 1.2 s wait |
| D | 8 | 1.81 s | 1.68 s | 2.08 s | none, every turn waits 0.8 s |

- With a human voice, smart-turn judged some turns incomplete and waited for the full `stop_secs`. The synthetic voice never triggered this. On A and B that wait is 3 s, so the reply came 4 to 5 s after I stopped. On C it is 1 s, and the slowest reply was 2.4 s.
- Which turns were held: the log holds no caller text, so this is matched by order. On B and C the held turns were my name and the paused sentence. On A they were "Four.", the name and the paused sentence.
- Subjective notes: A felt a little slower. On B one reply felt slow, after "Seven thirty" or my name. C and D had no reply that felt slow.
- Pause test. On B, C and D the bot began to answer the unfinished sentence ("Of course,") and my next words cut it. It then gave the right answer for six. My pause was longer than 2 s on C and longer than 1.5 s on D. On A the bot waited and answered the whole sentence once.
- Barge-in. The bot stopped on B, C and D, by what I heard and by the `interrupted` flag. On A the log shows the menu reply as not interrupted, and I did not note that call's barge-in.
- Median LLM time (`llm_inference`): A 0.56 s, B 0.65 s, C 0.59 s, D 0.63 s.

Limits: one call per config, 7 to 9 turns each, one speaker, one Mac, one network. The pause length was not measured. This ranks nothing. It shows one thing the synthetic runs could not: `stop_secs` 3.0 costs a human caller 3 s on short answers, and 1.0 removes most of that cost.

## Bot death: the caller after a bot crash, 2026-11-16

Related to [pipecat-ai/pipecat#6440](https://github.com/pipecat-ai/pipecat/issues/6440), where a dropped WebSocket transport skips hang-up and leaves a call open, this test checks what happens on Daily when the bot process itself dies mid-call and nothing hangs up the caller. The `bot-death` scenario in `scripts/voice-verify` reproduces it on Daily. The caller asks for a long reply. 1.0 s into the reply, the helper sends SIGKILL to the Python `bot.py` process only. A SIGKILL stands in for an out-of-memory kill or a native crash, which no in-process handler can catch. The caller then waits up to 120 s.

- **Before.** The bot runs directly, as `uv run bot.py -d`.
- **After.** The bot runs under `supervise.py`. The supervisor starts `bot.py` as a child process. When the child exits for any reason, the supervisor reads the room's presence and asks Daily to eject everyone through `POST /rooms/{name}/eject`.

| Run | Bot started as | Caller's call ended after the kill | Bot audio stopped | Daily reported the bot gone |
|---|---|---|---|---|
| prototype | `bot.py` | never, still on at 120 s | 0.22 s | 34.4 s |
| before 1 | `bot.py` | never, still on at 120 s | 0.27 s | 35.6 s |
| before 2 | `bot.py` | never, still on at 120 s | 0.23 s | 33.1 s |
| before 3 | `bot.py` | never, still on at 120 s | 0.25 s | 34.9 s |
| after 1 | `supervise.py` | 0.287 s | not measured | not reached |
| after 2 | `supervise.py` | 0.481 s | not measured | not reached |
| after 3 | `supervise.py` | 0.253 s | not measured | not reached |
| after 4 | `supervise.py` | 0.281 s | not measured | not reached |
| after 5 | `supervise.py` | 0.246 s | not measured | not reached |

In the after runs Daily ended the call before the helper's 0.4 s speech detector could mark a stop, so no audio stop time exists.

- **What sets the after time.** Two Daily REST calls set it, a presence GET and an eject POST. In each run the supervisor's log shows them taking all but 6 ms of the caller-side time. The supervisor sees the death at once, because waiting on a child process returns when the child dies. Whatever hangs up the call has to run outside the bot process.
- **Why the before case never ends.** Daily reports the dead bot as a normal leave (`leftCall`) after about 34 s. A bot leaving does not end the call for anyone else, so the caller stays in an empty room. By inference from `bot.py`, a clean bot exit strands the caller the same way. So the supervisor ends the call on every exit.
- **The upper bound before the fix.** The room's expiry sets it, because the rooms use `eject_at_room_exp`. That is 15 min for the verify helper's rooms and 4 h for rooms that the Pipecat runner creates (`PIPECAT_ROOM_EXP_HOURS = 4.0` in Pipecat 1.15). These are configured values, not measured ones.
- **No change for a caller otherwise.** Through the supervisor, `greeting` passed (bot audio 1.167 s after the join) and `turns` passed (median gap 1.304 s, 5 of 5 replies).

### Not covered

- A bot that hangs but stays alive. Its process keeps the call open, and the supervisor sees no exit. That needs a heartbeat.
- The supervisor itself being killed, for example a SIGKILL of the whole process group. Room expiry is then the only backstop.
- A phone leg. This agent has no phone number, so this fix was not tested over PSTN or SIP. Since 2026-11-24 the test caller can dial +1 phone lines (`voice-verify dial`, see `README.md`), but that measures other agents, not this fix.
- Pipecat's runner in server mode (`/start`, `/daily`) runs every bot as a task inside one server process. If that process dies, all of its callers are stranded, and this fix does not apply.
- Starting the bot directly with `uv run bot.py -d` skips the supervisor and brings the bug back. Nothing in `bot.py` blocks that, so `scripts/voice-verify` can still reproduce the bug.

Limits: 4 kills before and 5 after, one Mac, one network, config C, synthetic caller. The kill always came 1.0 s into a reply.

## Config E: gpt-6-luna at effort low, 2026-11-17

Config E changes one thing from config A. The model is OpenAI `gpt-6-luna` at reasoning effort `low`. The end-of-turn rule stays smart-turn with `stop_secs` 3.0. When no effort is set, Pipecat 1.15 sends effort `none` for this model, so `bot.py` sets `low` explicitly. Effort `none` was never run.

| Config | LLM | End-of-turn rule |
|---|---|---|
| A | OpenAI `gpt-4.1` (dated baseline, retires 2027-01-14) | smart-turn, `stop_secs` 3.0 |
| E | OpenAI `gpt-6-luna`, reasoning effort `low` | smart-turn, `stop_secs` 3.0 |

The setup is the same as on 2026-11-10. The caller is a headless `daily-python` client that plays the five reservation lines in the macOS `say` voice, in a separate Daily room for each call. The bot runs on one Mac and one network. The bot is `bot.py` with config E enabled. The 2026-11-10 A row and the sections above are unchanged.

Effort `low` reaches OpenAI. A request through `build_llm` for config E sent `reasoning: {"effort": "low"}`. OpenAI's response reported `effort: "low"` and 10 reasoning tokens. The same request for config A sent no `reasoning` field. A scripted `turns` call on E passed (5 of 5 replies, median gap 1.88 s, `check-logs` 3 of 3).

### Latency: 8 calls per config, 40 turns each

Each round placed one A call and one E call. The order alternated, A first in odd rounds and E first in even rounds. A was re-run on 2026-11-17 as a control. The columns match the 2026-11-10 table.

| Config | Caller gap median | Caller gap p95 | Caller gap max | Bot-side median | Bot-side p95 |
|---|---|---|---|---|---|
| A, 2026-11-17 | 1.21 s | 1.61 s | 2.08 s | 1.07 s | 1.46 s |
| E, 2026-11-17 | 1.65 s | 2.25 s | 2.71 s | 1.52 s | 2.12 s |

For comparison, the dated 2026-11-10 A row above reads 1.17 s, 1.60 s, 1.78 s, 1.00 s and 1.32 s. The 2026-11-17 A median is 0.04 s higher, which is inside the spread below, so the baseline holds.

The p95 values use linear interpolation over 40 samples. Rebuild the table with `uv run summarize.py <run dirs>`.

- **Spread of per-call medians.** Each call has five turns. A's eight per-call medians run from 1.04 s to 1.31 s, a spread of 0.28 s. E's run from 1.56 s to 1.82 s, a spread of 0.25 s. The two ranges do not overlap.
- **A and E difference.** E's pooled median gap is 0.43 s above A's (1.647 s vs. 1.214 s unrounded, shown as 1.65 s and 1.21 s above). E was above A in all 8 rounds, by 0.31 s to 0.64 s.
- **LLM time.** The median `llm_inference` stage is 0.50 s for A and 0.92 s for E, from `turns.jsonl`. Per call, A runs from 0.41 s to 0.60 s and E from 0.83 s to 1.07 s. The other stages differ by 0.03 s or less at the median. Caller gap minus bot-side latency, which is network delay, is 0.14 s for A and 0.15 s for E at the median.

### Config E tail: one call missed the 15 s reply limit

One of 9 E calls failed. This is an E result, not a synthetic voice failure.

- The first line never got a reply of its own. The request to `gpt-6-luna` waited 7.22 s for its first output. Pipecat logged the first answer token at 10.78 s, with 3.56 s of that as thinking. The first sentence was still unfinished at 15.27 s, when the caller's next line ("Four.") interrupted it and the bot abandoned the response. The 17.46 s gap runs to the bot's next speech, which answered "Four.".
- The fifth line got its reply after 10.14 s. The LLM waited 9.38 s for its first output.
- The other three lines got replies after 1.84 s to 1.92 s. The caller heard 4 replies for 5 lines, so `every_line_gets_a_bot_reply` and two `check-logs` checks failed.
- I ran the call again after round 8. It passed with a median gap of 1.62 s. The table above holds the 8 complete E calls, which include that rerun. The failed call is not in the table.
- With the failed call added, E's caller gap over 45 turns has a median of 1.68 s, a p95 of 2.64 s and a max of 17.46 s.

Scan of every bot log from the 2026-11-17 A and E calls, for the LLM's time to first output (TTFB) and the thinking time that Pipecat logs.

| Calls | LLM TTFB max | Turns with logged thinking of 0.05 s or more | Longest logged thinking |
|---|---|---|---|
| A, 8 calls | 1.29 s | 0 of 40 | 0.006 s |
| E, 8 complete calls | 1.58 s | 37 of 40 (39 of 40 above zero) | 0.53 s |
| E, the failed call | 9.38 s | 4 of 5 | 3.56 s |

Two of the 45 E turns took more than 3 s to get a reply, both in the failed call. None of the 40 A turns did. Two stalls in one call do not give a rate. The cause is not known. Both stalls sit in the LLM's time to first output. In the fifth-line turn, the only one with a bot log line, endpointing, speech to text and text to speech stayed at their usual times.

### What this shows, and what it does not

- E is slower than A on this setup. The 0.43 s median difference is larger than the 0.28 s spread of per-call medians within A and within E.
- Almost all of it is LLM time. The `llm_inference` medians differ by 0.42 s. Inference: at effort `low` the model reasons briefly before its first word. Pipecat logged a median of 0.19 s of thinking on E turns and under 0.01 s on A.
- E also showed a tail that A did not. One call in 9 had a reply over 10 s. With one event, this sets no rate. Any claim that E is level or faster has to include this tail.
- The two bots held different conversations. After "Tuesday", E asked which calendar date it meant in 8 of 8 calls. A did so in 0 of 8. The gap measures the first sentence of each reply, so this does not move the numbers. It does mean the two configs were not doing identical work.
- This is effort `low` only. It says nothing about `gpt-6-luna` at `none` or `minimal`, and it used the default service tier.
- Every call used a synthetic `say` voice on one Mac and one network. The Mac had a load average of 4 to 6 on 10 cores from other apps when the runs began. The rounds alternated A and E so both saw the same noise. A human voice can change the end-of-turn judgement, and E has no human-voice call. Inference from the 2026-11-12 A call: with `stop_secs` 3.0, a human caller can still wait 3 s on a turn that smart-turn holds.
- Each config has 40 turns, plus the failed call for E. That is enough to rank A and E on this setup, not to promise a p99.
