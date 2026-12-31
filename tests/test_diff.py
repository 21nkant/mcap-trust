"""Events, windows, tolerances, profiles."""

from __future__ import annotations

import json

import pytest

import synth
from helpers import EXAMPLE, audit, config, write
from mcap_trust.config import Tolerance, load_config
from mcap_trust.diff import _judge, compare, summarize
from mcap_trust.facts import MS, SEC, Event, MetricValue
from mcap_trust.scan import scan

T0 = synth.T0


def signal(tmp_path, values, dt=100 * MS, topic="/v", order=None):
    msgs = [(topic, "std_msgs/msg/Float32", T0 + i * dt, synth.Cdr().put("f", v).done()) for i, v in enumerate(values)]
    return str(write(tmp_path / f"s{len(values)}.mcap", [msgs[i] for i in order] if order else msgs))


def events(path, body, extra=""):
    text = f'[events.e]\ntopic = "/v"\n{body}\n{extra}'
    return [(e.name, round((e.t_ns - T0) / SEC, 3)) for e in scan(path, config(text)).events.events]


@pytest.mark.parametrize(("body", "values", "want"), [
    ('field = "data"\ntrigger = "above"\nthreshold = 1', [0, 0, 2, 2, 0, 2], [0.2, 0.5]),
    ('field = "data"\ntrigger = "above"\nthreshold = 1\nsustain = "200ms"', [0, 2, 0, 2, 2, 2, 2], [0.3]),
    ('field = "data"\ntrigger = "below"\nthreshold = 1', [2, 2, 0], [0.2]),
    ('field = "data"\ntrigger = "abs_below"\nthreshold = 1', [-3, -0.5, 3], [0.1]),
    ('field = "data"\ntrigger = "rising_edge"', [1, 1, 0, 1, 1, 0, 1], [0.3, 0.6]),
    ('field = "data"\ntrigger = "falling_edge"', [0, 1, 0, 0, 1, 0], [0.2, 0.5]),
    ('field = "data"\ntrigger = "above"\nthreshold = 1\nhysteresis = 0.5', [0, 2, 0.8, 2, 0.4, 2], [0.1, 0.5]),
    ('field = "data"\ntrigger = "above"\nthreshold = 1', [0, float("nan"), 2, float("nan"), 2], [0.2]),
    ('trigger = "first_message"', [5, 5, 5], [0.0]),
])
def test_triggers(tmp_path, body, values, want):
    assert [t for _, t in events(signal(tmp_path, values), body)] == want


def test_after_waits_for_a_fresh_transition(tmp_path):
    path = signal(tmp_path, [0, 0, 0, 5, 5, 0, 0, 5, 0, 0])
    stopped = '[events.stopped]\ntopic = "/v"\nfield = "data"\ntrigger = "abs_below"\nthreshold = 0.1\n'
    body = 'field = "data"\ntrigger = "above"\nthreshold = 1'
    assert events(path, body, stopped)[0] == ("stopped", 0.0)  # the trap: "stopped" before ever moving
    assert events(path, body, stopped + 'after = "e"') == [("e", 0.3), ("stopped", 0.5), ("e", 0.7), ("stopped", 0.8)]


def test_out_of_order_messages_are_reordered(tmp_path):
    body = 'field = "data"\ntrigger = "above"\nthreshold = 1'
    path = signal(tmp_path, [0, 0, 0, 2, 2, 2], order=[0, 3, 1, 2, 5, 4])
    assert events(path, body) == [("e", 0.3)]


def test_samples_later_than_the_buffer_make_the_diff_inconclusive(tmp_path):
    path = signal(tmp_path, [0.0] * 50, order=[*range(1, 50), 0])
    facts = scan(path, config('[events.e]\ntopic = "/v"\nfield = "data"\ntrigger = "above"\nthreshold = 1'))
    assert "1 sample" in facts.events.unavailable["/v.data"] and "reorder_window" in facts.events.unavailable["/v.data"]


def metric(path, reduce, lo, hi):
    text = (f'[events.e]\ntopic = "/v"\nfield = "data"\ntrigger = "above"\nthreshold = 100\nsustain = "200ms"\n'
            f'[[metrics]]\nname = "m"\ntopic = "/v"\nfield = "data"\nreduce = "{reduce}"\n'
            f'window = {{ event = "e", from = "{lo}", to = "{hi}" }}\ntolerance = {{ abs = 0, rel = 0 }}')
    return scan(path, config(text)).events.metrics[0]


@pytest.mark.parametrize(("reduce", "want"), [
    ("min", -200), ("max", 106), ("max_abs", 200), ("mean", 22), ("rms", (71486 / 5) ** 0.5), ("first", 3), ("last", 106),
    ("count", 4), ("rate_hz", 10)])
def test_window_covers_samples_before_the_event(tmp_path, reduce, want):
    # The event is at 0.5 s and confirmed at 0.7 s; the window spans 0.2 s to 0.6 s.
    path = signal(tmp_path, [1, 2, 3, -200, 96, 105, 106, 107, 108, 109])
    m = metric(path, reduce, "-300ms", "100ms")
    assert m.complete and m.value == pytest.approx(want)


def test_window_past_either_end_is_incomplete(tmp_path):
    path = signal(tmp_path, [0, 0, 0, 200, 200, 200, 200, 200])
    assert "ends" in metric(path, "max", "0s", "2s").reason
    assert "starts" in metric(path, "max", "-2s", "0s").reason


@pytest.mark.parametrize(("base", "cand", "tol", "bad"), [
    (0.0, 0.0001, (0.001, 0.1), False),  # +infinity percent, but within the absolute floor
    (0.0, 0.01, (0.001, 0.1), True),
    (100, 109, (0.001, 0.1), False), (100, 111, (0.001, 0.1), True),
    (100, 50, (0.001, 0.1, "increase"), False), (100, 50, (0.001, 0.1, "decrease"), True),
    (100, 150, (0.001, 0.1, "decrease"), False), (-10, -12, (0, 0.1), True), (0.3, 0.1 + 0.2, (0, 0), False),
])
def test_tolerances(base, cand, tol, bad):
    assert _judge(base, cand, Tolerance(*tol, *([] if len(tol) == 3 else ["both"])))[1] is bad


def run_diff(bags, a, b, cfg=None):
    cfg = cfg or load_config(EXAMPLE)
    x, y = (summarize(scan(bags(n), cfg), n, cfg) for n in (a, b))
    checks, rows = compare(x, y, cfg)
    return {c.id: c for c in checks}, {r.metric: r for r in rows}


def test_shifted_start_is_not_a_regression(bags):
    checks, rows = run_diff(bags, "baseline", "candidate_ok")
    assert [c.status for c in checks.values()] == ["pass", "pass"]
    assert rows["time_to_stop"].candidate == pytest.approx(rows["time_to_stop"].baseline, abs=0.03)


def test_longer_braking_is_a_regression(bags):
    checks, rows = run_diff(bags, "baseline", "candidate_slow_stop")
    assert checks["DIFF001"].status == "pass" and checks["DIFF002"].status == "fail"
    assert rows["time_to_stop"].candidate == pytest.approx(2 * rows["time_to_stop"].baseline, rel=0.03)
    assert run_diff(bags, "candidate_slow_stop", "baseline")[0]["DIFF002"].status == "pass"  # an improvement


def test_missing_and_extra_events(bags):
    checks, _ = run_diff(bags, "baseline", "candidate_no_stop")
    assert [f.evidence["kind"] for f in checks["DIFF001"].findings] == ["missing"]
    checks, _ = run_diff(bags, "candidate_no_stop", "baseline")
    assert [f.evidence["kind"] for f in checks["DIFF001"].findings] == ["extra"]


def _run(*evs, metrics=()):
    from mcap_trust.diff import RunSummary
    return RunSummary("x", [Event(n, o, t * MS, t * MS) for n, o, t in evs], list(metrics), [])


def test_reordered_events_with_tolerance():
    cfg = config("\n".join(f'[events.{n}]\ntopic = "/{n}"\ntrigger = "first_message"' for n in "ab"))
    base = _run(("a", 1, 0), ("b", 1, 1000))
    kinds = lambda c: [f.evidence["kind"] for f in compare(base, c, cfg)[0][0].findings]  # noqa: E731
    assert kinds(_run(("b", 1, 0), ("a", 1, 500))) == ["reordered"]
    near = _run(("a", 1, 0), ("b", 1, 20))
    assert compare(near, _run(("b", 1, 0), ("a", 1, 20)), cfg)[0][0].status == "pass"


def test_incomplete_metric_is_inconclusive():
    cfg = config('[events.a]\ntopic = "/a"\ntrigger = "first_message"\n[[metrics]]\nname = "m"\ntopic = "/a"\n'
                 'reduce = "count"\nwindow = { event = "a", from = "0s", to = "1s" }\ntolerance = { abs = 1, rel = 0 }')
    ok, cut = MetricValue("m", 1, 5.0, 5, True), MetricValue("m", 1, 2.0, 2, False, "recording ends early")
    checks, rows = compare(_run(("a", 1, 0), metrics=[ok]), _run(("a", 1, 0), metrics=[cut]), cfg)
    assert checks[1].blocked and rows[0].status == "not_evaluable"


def test_event_on_an_absent_topic_is_inconclusive_not_missing(bags):
    cfg = config('[events.a]\ntopic = "/scan"\ntrigger = "first_message"\n[events.b]\ntopic = "/imu"\ntrigger = "first_message"')
    checks, _ = run_diff(bags, "baseline", "missing_scan", cfg)
    assert checks["DIFF001"].status == "not_evaluable" and checks["DIFF001"].blocked


def test_sim_time_base_ignores_slowdown(bags):
    text = EXAMPLE.read_text().replace("version = 1", "")
    log = run_diff(bags, "sim_realtime", "sim_slow", config(text))[1]["time_to_stop"]
    sim_cfg = config(text.replace('time_base = "log"', 'time_base = "sim"'))
    a, b = (summarize(scan(bags(n), sim_cfg), n, sim_cfg) for n in ("sim_realtime", "sim_slow"))
    da, db = ({e.name: e.t_ns for e in r.events} for r in (a, b))
    assert log.status == "pass"  # the generator moves the robot on wall time
    assert (db["stopped"] - db["brake"]) / (da["stopped"] - da["brake"]) == pytest.approx(0.5, abs=0.03)


def test_sim_time_base_without_clock_is_inconclusive(bags):
    text = EXAMPLE.read_text().replace('time_base = "log"', 'time_base = "sim"').replace("version = 1", "")
    assert run_diff(bags, "baseline", "candidate_ok", config(text))[0]["DIFF001"].blocked


def test_event_cap_is_reported(tmp_path):
    path = signal(tmp_path, [0, 1] * 20)
    facts = scan(path, config('[limits]\nmax_events = 3\n[events.e]\ntopic = "/v"\nfield = "data"\ntrigger = "rising_edge"'))
    assert len(facts.events.events) == 3 and "max_events" in facts.events.problems[0]


def test_audit_accepts_event_config(bags):
    assert audit(bags("clean"), load_config(EXAMPLE))[0] == 0


def test_profile_round_trip(bags, tmp_path):
    from mcap_trust.diff import dump_profile, load_profile
    cfg = load_config(EXAMPLE)
    facts = scan(bags("baseline"), cfg)
    run = summarize(facts, "baseline.mcap", cfg)
    path = tmp_path / "p.json"
    path.write_text(dump_profile(run, cfg, facts))
    back, embedded = load_profile(str(path))
    assert (back.events, back.metrics) == (run.events, run.metrics)
    assert embedded.definition_fingerprint == cfg.definition_fingerprint
    assert path.stat().st_size < 10_000 and isinstance(json.loads(path.read_text())["events"][0]["t_ns"], str)
