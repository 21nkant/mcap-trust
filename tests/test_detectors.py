"""Every detector, on a faulty recording and on a healthy lookalike."""

from __future__ import annotations

import pytest

import synth
from helpers import EXAMPLE, audit, write
from mcap_trust.config import load_config
from mcap_trust.facts import MS, SEC

T0 = synth.T0
BOOL = "std_msgs/msg/Bool"


def flagged(checks) -> dict[str, str]:
    return {k: c.status for k, c in checks.items() if c.status in ("warn", "fail")}


# scenario -> what an unconfigured audit must flag, and nothing else
DEFAULTS = {
    "clean": {}, "baseline": {}, "candidate_ok": {}, "candidate_slow_stop": {}, "candidate_no_stop": {},
    "crash_cut": {"MCAP001": "fail"}, "garbage_length": {"MCAP001": "fail"},
    "unindexed": {"MCAP003": "warn"}, "crc_zero": {},
    "early_topic_stop": {"REC002": "warn"}, "recorder_stall": {"REC003": "warn"}, "short_recording": {},
    "missing_scan": {}, "tf_static_dropped": {"TOP002": "warn"}, "silent_scan": {"TOP003": "warn"},
    "frozen_camera": {"STALE001": "warn"}, "parked": {}, "parked_noiseless": {},
    "clock_step": {"TIME001": "warn", "TIME003": "warn"}, "clock_drift": {"TIME001": "warn"}, "sensor_skew": {},
    "future_stamps": {"TIME002": "warn", "TIME004": "warn"}, "backward_stamps": {"TIME003": "warn"},
    "tf_lag": {"TIME002": "warn"}, "tf_late_arrival": {},
    "sim_realtime": {}, "sim_slow": {"CLOCK001": "warn"}, "sim_time_trap": {}, "sim_paused": {"CLOCK001": "warn"},
}


@pytest.mark.parametrize("name", list(synth.SCENARIOS))
def test_unconfigured_audit(bags, name):
    if name == "crc_error":  # zstd notices the damage itself, so look at an uncompressed file
        code, checks, _ = audit(bags(name, ""))
        assert code == 1 and flagged(checks) == {"MCAP002": "fail"}
        return
    code, checks, _ = audit(bags(name))
    assert flagged(checks) == DEFAULTS[name]
    assert code == int("fail" in DEFAULTS[name].values())
    assert audit(bags(name), strict=True)[0] == int(bool(DEFAULTS[name]))


# scenario -> checks that must fail under the example contract
CONTRACT = {
    "clean": set(), "candidate_ok": set(), "tf_late_arrival": set(), "unindexed": set(), "crc_zero": set(),
    "early_topic_stop": {"REC002"}, "short_recording": {"REC001"}, "missing_scan": {"TOP001"},
    "tf_static_dropped": {"TOP001", "TOP002"}, "silent_scan": {"TOP001"}, "frozen_camera": {"STALE001"},
    "parked": set(), "parked_noiseless": {"STALE001"}, "clock_step": {"TIME001", "TIME003"},
    "sensor_skew": {"TIME001"}, "backward_stamps": {"TIME003"}, "tf_lag": {"TIME002"},
    "recorder_stall": {"RATE001", "GAP001"},
}


@pytest.mark.parametrize("name", list(CONTRACT))
def test_example_contract(bags, name):
    code, checks, _ = audit(bags(name), load_config(EXAMPLE))
    assert {k for k, c in checks.items() if c.status == "fail"} == CONTRACT[name]
    assert code == int(bool(CONTRACT[name]))


# -- (b) stops -----------------------------------------------------------------


def test_early_stop_evidence(bags):
    f = audit(bags("early_topic_stop"))[1]["REC002"].findings[0]
    assert f.topic == "/camera/image_raw" and f.evidence["tail_gap_ns"] == pytest.approx(11 * SEC, rel=0.02)


def test_stall_evidence(bags):
    f = audit(bags("recorder_stall"))[1]["REC003"].findings[0]
    assert f.evidence["stall_ns"] == pytest.approx(4 * SEC, rel=0.01)


def test_end_event(bags):
    cfg = EXAMPLE.read_text().replace("# end_event", "end_event").replace("version = 1", "")
    assert audit(bags("clean"), cfg)[0] == 0
    code, checks, _ = audit(bags("candidate_no_stop"), cfg)
    assert code == 1 and "never happened" in checks["REC001"].findings[0].message


def test_end_event_on_missing_signal_is_inconclusive(bags):
    cfg = '[recording]\nend_event = "e"\n[events.e]\ntopic = "/nope"\ntrigger = "first_message"'
    code, checks, _ = audit(bags("clean"), cfg)
    assert code == 4 and "no messages on /nope" in checks["REC001"].reason


def test_event_driven_and_latched_topics_may_go_quiet(tmp_path):
    msgs = [("/scan_rate", BOOL, T0 + i * 100 * MS, synth.boolean(1)) for i in range(300)]
    msgs += [("/button", BOOL, T0 + int(s * SEC), synth.boolean(1)) for s in (1, 1.1, 1.3, 2, 6, 6.1, 9)] * 3
    msgs += [("/teleop", BOOL, T0 + i * 100 * MS, synth.boolean(1)) for i in range(150) if not 40 < i < 110]
    path = write(tmp_path / "a.mcap", sorted(msgs, key=lambda m: m[2]))
    # /teleop already paused for 7 s, so ending 15 s early is judged against that; /button is not periodic.
    _, checks, facts = audit(path)
    assert not facts.topics["/button"].periodic
    assert {f.topic for f in checks["REC002"].findings} == {"/teleop"}
    code, _, _ = audit(path, '[topics."/teleop"]\nmax_tail_gap = "20s"')
    assert code == 0


# -- (c) topics ----------------------------------------------------------------


def test_wrong_type_and_missing_edge(bags):
    code, checks, _ = audit(bags("clean"), '[topics."/scan"]\ntype = "sensor_msgs/msg/PointCloud2"\n'
                            '[topics."/tf_static"]\nrequired_edges = [["base_link", "gps"]]')
    assert code == 1 and "LaserScan" in checks["TOP001"].findings[0].message
    assert "base_link -> gps" in checks["TOP002"].findings[0].message


def test_tf_static_hint_names_qos(bags):
    assert "transient_local" in audit(bags("tf_static_dropped"))[1]["TOP002"].findings[0].message


# -- (d) frozen sensors --------------------------------------------------------


def test_frozen_evidence(bags):
    f = audit(bags("frozen_camera"))[1]["STALE001"].findings[0]
    assert f.topic == "/camera/image_raw" and f.evidence["repeated_messages"] == 80 and f.evidence["robot_moving"] is True


@pytest.mark.parametrize("topic", ["/scan", "/points", "/imu", "/camera/compressed"])
def test_every_sensor_type_can_freeze(tmp_path, topic):
    path = tmp_path / "a.mcap"
    synth.Drive(duration=12, compressed=True, freeze={topic: (4.0, 10.0)}).write(path, chunk_size=1 << 16)
    assert {f.topic for f in audit(path)[1]["STALE001"].findings} == {topic}


def test_parked_simulator_is_undecided_until_configured(bags):
    _, checks, _ = audit(bags("parked_noiseless"))
    assert checks["STALE001"].status == "not_evaluable" and "stationary" in checks["STALE001"].reason
    assert audit(bags("parked_noiseless"), '[topics."/scan"]\nstale = "error"')[0] == 1


def test_stale_needs_both_duration_and_count(bags):
    bag = bags("frozen_camera")
    topic = '[topics."/camera/image_raw"]\n'
    assert audit(bag, topic + 'stale_after = "7s"')[0] == 1
    assert audit(bag, topic + 'stale_after = "9s"')[0] == 0
    assert audit(bag, topic + 'stale_after = "7s"\nstale_min_samples = 80')[0] == 1
    assert audit(bag, topic + 'stale_after = "7s"\nstale_min_samples = 81')[0] == 0
    assert flagged(audit(bag, topic + 'stale = "off"')[1]) == {}


def test_repeats_at_a_collapsed_rate_are_not_called_frozen(tmp_path):
    msgs = [("/scan", "sensor_msgs/msg/LaserScan", T0 + i * 100 * MS, synth.laser_scan(T0 + i * 100 * MS, [float(i)]))
            for i in range(100)]
    msgs += [("/scan", "sensor_msgs/msg/LaserScan", T0 + (10 + 2 * i) * SEC, synth.laser_scan(T0, [1.0])) for i in range(12)]
    assert audit(write(tmp_path / "a.mcap", msgs))[1]["STALE001"].status == "pass"


def test_unknown_type_is_fingerprinted_only_when_asked(tmp_path):
    path = write(tmp_path / "a.mcap", [("/b", BOOL, T0 + i * 100 * MS, synth.boolean(1)) for i in range(100)])
    assert audit(path)[0] == 0
    assert audit(path, '[topics."/b"]\nstale_after = "3s"')[0] == 1


# -- (e) timing ----------------------------------------------------------------


def test_drift_and_step_size(bags):
    f = audit(bags("clock_drift"))[1]["TIME001"].findings[0]
    assert f.topic == "/imu" and f.evidence["drift_ppm"] == pytest.approx(2000, rel=0.03)
    f = audit(bags("clock_step"))[1]["TIME001"].findings[0]
    assert f.topic == "/scan" and f.evidence["step_ns"] == pytest.approx(300 * MS, rel=0.02)


def test_pair_skew_is_not_limited_by_the_message_period(bags):
    """150 ms exceeds half of the 100 ms period, where nearest-neighbour matching would alias."""
    f = audit(bags("sensor_skew"), load_config(EXAMPLE))[1]["TIME001"].findings[0]
    assert abs(f.evidence["skew_ns"]) == pytest.approx(150 * MS, rel=0.02)


def test_pair_with_missing_topic_is_inconclusive(bags):
    code, checks, _ = audit(bags("clean"), '[[timing.sensor_pairs]]\ntopics = ["/scan", "/gps"]\nmax_skew = "50ms"')
    assert code == 4 and "/gps" in checks["TIME001"].reason


def test_tf_lag_and_arrival_delay_are_separate(bags):
    late = audit(bags("tf_late_arrival"))[2].tf_lags[0]
    stale = audit(bags("tf_lag"))[2].tf_lags[0]
    assert late.lag.quantile(0.95) <= 40 * MS and late.delay.quantile(0.5) == pytest.approx(30 * MS, abs=3 * MS)
    assert stale.lag.quantile(0.5) == pytest.approx(260 * MS, rel=0.05) and stale.uncovered == 0
    rule = '[[timing.tf]]\nscan = "/scan"\nedge = ["odom", "base_link"]\nmax_lag = "50ms"\nmax_arrival_delay = "{}"'
    assert audit(bags("tf_late_arrival"), rule.format("10ms"))[0] == 1
    assert audit(bags("tf_late_arrival"), rule.format("60ms"))[0] == 0


def test_tf_that_stops_leaves_scans_unresolved(tmp_path):
    path = tmp_path / "a.mcap"
    synth.Drive(duration=12, stop={"/tf": 6.0}).write(path)
    f = audit(path)[2].tf_lags[0]
    assert f.expired > 40


def test_unknown_tf_edge_is_inconclusive(bags):
    rule = '[[timing.tf]]\nscan = "/scan"\nedge = ["map", "odom"]\nmax_lag = "50ms"'
    assert audit(bags("clean"), rule)[0] == 4


def test_unset_stamps_are_not_judged(tmp_path):
    msgs = [("/imu", "sensor_msgs/msg/Imu", T0 + i * 10 * MS, synth.imu(0, [i, 0, 0], [0, 0, 9.8])) for i in range(1000)]
    _, checks, _ = audit(write(tmp_path / "a.mcap", msgs))
    assert checks["TIME003"].status == "not_evaluable" and "never set" in checks["TIME003"].reason


# -- (f) /clock ----------------------------------------------------------------


def test_slowdown_evidence(bags):
    f = audit(bags("sim_slow"))[1]["CLOCK001"].findings[0]
    assert f.evidence["min_rtf"] == pytest.approx(0.5, abs=0.02) and f.evidence["reference"] == "log_time"


def test_sim_time_trap_is_undecided(bags):
    _, checks, _ = audit(bags("sim_time_trap"))
    assert checks["CLOCK001"].status == "not_evaluable" and "--use-sim-time" in checks["CLOCK001"].reason
    assert audit(bags("sim_time_trap"), "[clock]\nmin_rtf = 0.9")[0] == 4


def test_brief_slowdown_is_tolerated(tmp_path):
    path = tmp_path / "a.mcap"
    synth.Drive(duration=25, sim=lambda t: t if t < 8 else t - min(t - 8, 5) * 0.5).write(path)
    assert audit(path)[1]["CLOCK001"].status == "pass"


def test_publish_time_rescues_the_trap(tmp_path):
    msgs = []
    for i in range(1500):
        sim = 1000 * SEC + i * 10 * MS
        msgs.append(("/clock", "rosgraph_msgs/msg/Clock", sim, synth.clock(sim), T0 + i * 20 * MS))
    f = audit(write(tmp_path / "a.mcap", msgs))[1]["CLOCK001"].findings[0]
    assert f.evidence["reference"] == "publish_time" and f.evidence["min_rtf"] == pytest.approx(0.5, abs=0.01)


def test_clock_reset(tmp_path):
    path = tmp_path / "a.mcap"
    synth.Drive(duration=20, sim=lambda t: t if t < 10 else t - 10).write(path)
    checks = audit(path)[1]
    assert "backwards 1 time" in checks["CLOCK001"].findings[0].message


# -- robustness ----------------------------------------------------------------


def test_undecodable_payloads_are_reported(tmp_path):
    msgs = [("/scan", "sensor_msgs/msg/LaserScan", T0 + i, b"\0\1\0\0junk") for i in range(5)]
    msgs += [("/imu", "sensor_msgs/msg/Imu", T0 + 9, b"\0\7\0\0" + bytes(400))]
    code, checks, _ = audit(write(tmp_path / "a.mcap", msgs))
    assert code == 0 and {f.topic for f in checks["DECODE001"].findings} == {"/scan", "/imu"}


def test_ros1_content_is_never_judged(tmp_path):
    """ROS 1 MCAPs get structural and rate checks; content checks must say they did not run."""
    path = tmp_path / "ros1.mcap"
    w = synth.Writer(path)
    chans = [w.channel(t, typ, encoding="ros1") for t, typ in (
        ("/scan", "sensor_msgs/msg/LaserScan"), ("/tf", "tf2_msgs/msg/TFMessage"), ("/tf_static", "tf2_msgs/msg/TFMessage"),
        ("/clock", "rosgraph_msgs/msg/Clock"))]
    for i in range(100):
        for c in chans:
            w.message(c, T0 + i * 100 * MS, b"ros1 payload")
    w.close()
    code, checks, _ = audit(path)
    assert code == 0
    for k in ("STALE001", "TOP002", "CLOCK001"):
        assert checks[k].status == "not_evaluable" and "ros1-encoded" in checks[k].reason
    assert audit(path, '[topics."/scan"]\nstale_after = "1s"')[0] == 4
    assert audit(path, '[topics."/tf_static"]\nrequired_edges = [["a", "b"]]')[0] == 4


def test_stale_on_a_custom_type_without_schema_is_inconclusive(tmp_path, monkeypatch):
    monkeypatch.setitem(synth.SCHEMAS, "my_msgs/msg/Radar", b"")
    msgs = [("/radar", "my_msgs/msg/Radar", T0 + i * 100 * MS, synth.twist_stamped(T0 + i * 100 * MS, 1.0)) for i in range(100)]
    assert audit(write(tmp_path / "a.mcap", msgs), '[topics."/radar"]\nstale_after = "2s"')[0] == 4


def test_stale_on_a_custom_stamped_type_ignores_the_stamp(tmp_path):
    msgs = [("/v", "geometry_msgs/msg/TwistStamped", T0 + i * 100 * MS, synth.twist_stamped(T0 + i * 100 * MS, 1.0)) for i in range(100)]
    assert audit(write(tmp_path / "a.mcap", msgs), '[topics."/v"]\nstale_after = "2s"')[0] == 1


def test_out_of_order_message_splits_the_gap(tmp_path):
    times = [*range(0, 50), *range(150, 200), 100]  # the 1.01 s "gap" is filled by a late message
    path = write(tmp_path / "a.mcap", [("/b", BOOL, T0 + t * 10 * MS, synth.boolean(1)) for t in times])
    assert audit(path, '[topics."/b"]\nmax_gap = "520ms"')[0] == 0
    assert audit(path, '[topics."/b"]\nmax_gap = "500ms"')[1]["GAP001"].findings[0].evidence["gap_ns"] == 510 * MS


def test_too_many_tf_edges_hits_a_limit(tmp_path):
    path = write(tmp_path / "a.mcap", [("/tf", "tf2_msgs/msg/TFMessage", T0, synth.tf(
        [(T0, "a", f"b{i}", 0.0) for i in range(20)]))])
    code, _, facts = audit(path, "[limits]\nmax_tf_edges = 5")
    assert code == 4 and len(facts.tf_topics["/tf"].edges) == 5
