"""Print a markdown latency table per config from voice-verify run dirs.

Usage: uv run summarize.py RUN_DIR [RUN_DIR ...]

Each run dir needs turns/result.json (the caller-side gaps) and
bot-logs/turns.jsonl (the bot-side latency and the config label). P95 uses linear
interpolation and needs at least P95_MIN_N values.
"""

import argparse
import json
import statistics
from collections import defaultdict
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
    for path in (result_path, turns_path):
        if not path.is_file():
            raise SystemExit(f"{run_dir}: missing {path.relative_to(run_dir)}")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    lines = [
        json.loads(line) for line in turns_path.read_text(encoding="utf-8").splitlines()
    ]
    if not lines:
        raise SystemExit(
            f"{run_dir}: bot-logs/turns.jsonl is empty, so the config is unknown"
        )
    gaps = [
        t["gap_s"] for t in result["measurements"]["turns"] if t["gap_s"] is not None
    ]
    return lines[0]["config"], Samples(
        gaps, [line["user_bot_latency_s"] for line in lines]
    )


def collect(run_dirs: Sequence[Path]) -> dict[str, Samples]:
    by_config: dict[str, Samples] = defaultdict(Samples)
    for run_dir in run_dirs:
        config, samples = read_run(run_dir)
        by_config[config].caller_gaps_s += samples.caller_gaps_s
        by_config[config].bot_latencies_s += samples.bot_latencies_s
    return by_config


def render(by_config: dict[str, Samples]) -> str:
    return "\n\n".join(
        format_table(config, by_config[config]) for config in sorted(by_config)
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument("run_dirs", nargs="+", type=Path, metavar="RUN_DIR")
    print(render(collect(parser.parse_args().run_dirs)))


if __name__ == "__main__":
    main()
