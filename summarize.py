"""Print a markdown latency table per config from voice-verify run dirs.

Usage: uv run summarize.py RUN_DIR [RUN_DIR ...]

Each run dir needs turns/result.json (the caller-side gaps) and
bot-logs/turns.jsonl (the bot-side latency and the config label). Each table
names the call leg. An older result.json with no leg counts as webrtc. P95 uses
linear interpolation and needs at least P95_MIN_N values.
"""

import argparse
import json
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

P95_MIN_N = 20


@dataclass(frozen=True)
class Stats:
    n: int
    median: float | None
    minimum: float | None
    maximum: float | None
    p95: float | None


@dataclass
class Samples:
    caller_gaps_s: list[float] = field(default_factory=list)
    bot_latencies_s: list[float] = field(default_factory=list)
    leg: str = "webrtc"


def summarize(values: Sequence[float]) -> Stats:
    if not values:
        return Stats(0, None, None, None, None)
    p95 = None
    if len(values) >= P95_MIN_N:
        p95 = statistics.quantiles(values, n=100, method="inclusive")[94]
    return Stats(len(values), statistics.median(values), min(values), max(values), p95)


def _cell(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def _row(measure: str, stats: Stats) -> str:
    cells = [_cell(v) for v in (stats.median, stats.minimum, stats.maximum, stats.p95)]
    return f"| {measure} | {stats.n} | " + " | ".join(cells) + " |"


def format_table(config: str, samples: Samples) -> str:
    return "\n".join(
        [
            f"### Config {config}",
            "",
            "| Measure | n | median (s) | min (s) | max (s) | p95 (s) |",
            "| --- | --- | --- | --- | --- | --- |",
            _row("Caller-side gap", summarize(samples.caller_gaps_s)),
            _row("Bot-side user_bot_latency_s", summarize(samples.bot_latencies_s)),
        ]
    )


def read_run(run_dir: Path) -> tuple[str, Samples]:
    result_path = run_dir / "turns" / "result.json"
    turns_path = run_dir / "bot-logs" / "turns.jsonl"
    if not result_path.is_file():
        raise SystemExit(f"{run_dir}: missing {result_path.relative_to(run_dir)}")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    leg = result.get("leg") or "webrtc"
    if not isinstance(leg, str):
        leg = "webrtc"
    gaps = [
        t["gap_s"] for t in result["measurements"]["turns"] if t["gap_s"] is not None
    ]
    if not turns_path.is_file():
        if leg == "pstn":
            return run_dir.name, Samples(gaps, [], leg)
        raise SystemExit(f"{run_dir}: missing {turns_path.relative_to(run_dir)}")
    lines = [
        json.loads(line) for line in turns_path.read_text(encoding="utf-8").splitlines()
    ]
    if not lines:
        raise SystemExit(
            f"{run_dir}: bot-logs/turns.jsonl is empty, so the config is unknown"
        )
    return lines[0]["config"], Samples(
        gaps, [line["user_bot_latency_s"] for line in lines], leg
    )


def collect(run_dirs: Sequence[Path]) -> dict[str, Samples]:
    by_config: dict[str, Samples] = {}
    for run_dir in run_dirs:
        config, samples = read_run(run_dir)
        bucket = by_config.get(config)
        if bucket is None:
            by_config[config] = samples
            continue
        bucket.caller_gaps_s += samples.caller_gaps_s
        bucket.bot_latencies_s += samples.bot_latencies_s
    return by_config


def render(by_config: dict[str, Samples]) -> str:
    blocks: list[str] = []
    for config in sorted(by_config):
        samples = by_config[config]
        lines = format_table(config, samples).splitlines()
        lines.insert(2, f"leg: {samples.leg}")
        lines.insert(3, "")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument("run_dirs", nargs="+", type=Path, metavar="RUN_DIR")
    print(render(collect(parser.parse_args().run_dirs)))


if __name__ == "__main__":
    main()
