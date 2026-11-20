import json
from pathlib import Path

import pytest

from summarize import (
    P95_MIN_N,
    Samples,
    Stats,
    collect,
    format_table,
    render,
    summarize,
)


def test_summarize_reports_n_median_min_and_max():
    stats = summarize([1.5, 1.0, 2.0])
    assert stats == Stats(n=3, median=1.5, minimum=1.0, maximum=2.0, p95=None)


def test_median_of_an_even_count_is_the_midpoint():
    assert summarize([1.0, 2.0, 3.0, 4.0]).median == 2.5


def test_empty_input_has_no_statistics():
    assert summarize([]) == Stats(
        n=0, median=None, minimum=None, maximum=None, p95=None
    )


def test_p95_is_withheld_below_the_minimum_sample_size():
    assert summarize([float(i) for i in range(P95_MIN_N - 1)]).p95 is None


def test_p95_is_interpolated_from_the_minimum_sample_size():
    stats = summarize([float(i) for i in range(1, P95_MIN_N + 1)])
    assert stats.p95 == pytest.approx(19.05)


def test_input_order_does_not_change_the_result():
    values = [float(i) for i in range(1, 31)]
    assert summarize(values) == summarize(list(reversed(values)))


def test_table_shows_a_dash_where_a_statistic_is_missing():
    table = format_table("C", Samples(caller_gaps_s=[1.0, 2.0], bot_latencies_s=[]))
    assert table.splitlines() == [
        "### Config C",
        "",
        "| Measure | n | median (s) | min (s) | max (s) | p95 (s) |",
        "| --- | --- | --- | --- | --- | --- |",
        "| Caller-side gap | 2 | 1.500 | 1.000 | 2.000 | - |",
        "| Bot-side user_bot_latency_s | 0 | - | - | - | - |",
    ]


def make_run(
    root: Path, name: str, config: str, gaps: list, latencies: list[float]
) -> Path:
    run = root / name
    (run / "turns").mkdir(parents=True)
    (run / "bot-logs").mkdir()
    turns = [{"gap_s": gap} for gap in gaps]
    (run / "turns" / "result.json").write_text(
        json.dumps({"measurements": {"turns": turns}})
    )
    lines = [
        {"turn": i, "config": config, "user_bot_latency_s": value}
        for i, value in enumerate(latencies, 1)
    ]
    (run / "bot-logs" / "turns.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in lines)
    )
    return run


def test_runs_of_one_config_are_pooled_and_unanswered_lines_are_skipped(tmp_path: Path):
    first = make_run(tmp_path, "r1", "C", [1.0, None, 3.0], [0.9, 2.9])
    second = make_run(tmp_path, "r2", "C", [2.0], [1.9])
    pooled = collect([first, second])
    assert pooled["C"].caller_gaps_s == [1.0, 3.0, 2.0]
    assert pooled["C"].bot_latencies_s == [0.9, 2.9, 1.9]


def test_each_config_gets_its_own_table_in_label_order(tmp_path: Path):
    runs = [
        make_run(tmp_path, "r1", "C", [1.0], [0.9]),
        make_run(tmp_path, "r2", "A", [2.0], [1.9]),
    ]
    headings = [
        line for line in render(collect(runs)).splitlines() if line.startswith("###")
    ]
    assert headings == ["### Config A", "### Config C"]


def test_a_run_without_bot_logs_is_an_error(tmp_path: Path):
    run = make_run(tmp_path, "r1", "C", [1.0], [0.9])
    (run / "bot-logs" / "turns.jsonl").unlink()
    with pytest.raises(SystemExit, match="missing bot-logs/turns.jsonl"):
        collect([run])
