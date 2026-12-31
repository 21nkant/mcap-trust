"""One test per defect found in review. M1 to M11 are the review's must-fix items."""

from __future__ import annotations

import json
import os
import re
import struct
import zlib

import lz4.frame
import pytest
import zstandard

import synth
from helpers import EXAMPLE, ROOT, audit, config, find, patch, record, write
from mcap_trust import cli
from mcap_trust.cdr import PathError, compile_path, parse_ros2msg
from mcap_trust.config import ConfigError, parse_duration
from mcap_trust.diff import compare, load_profile, summarize
from mcap_trust.facts import MS, SEC, Envelope, Gaps, LogHist
from mcap_trust.reader.stream import _decompress, _Window
from mcap_trust.results import MAX_NOTE_CHARS, MAX_NOTES, Check
from mcap_trust.scan import scan
from mcap_trust.scope import nearest, nearest_one

T0 = synth.T0
BOOL, F32, SCAN, TF = "std_msgs/msg/Bool", "std_msgs/msg/Float32", "sensor_msgs/msg/LaserScan", "tf2_msgs/msg/TFMessage"
CLOCK = "rosgraph_msgs/msg/Clock"


def run(*args) -> int:
    return cli.main([str(a) for a in args])


# -- raw MCAP building blocks --------------------------------------------------

HEADER = record(1, synth._str("ros2") + synth._str("t"))


def schema(sid=1, name=BOOL, data=b"bool data\n") -> bytes:
    return record(3, struct.pack("<H", sid) + synth._str(name) + synth._str("ros2msg") + synth._str(data))


def channel(cid=0, sid=1, topic="/b", meta=None) -> bytes:
    return record(4, struct.pack("<HH", cid, sid) + synth._str(topic) + synth._str("cdr") + synth._map(meta or {}))


def message(cid=0, log=T0, data=b"\0\1\0\0\1") -> bytes:
    return record(5, struct.pack("<HIQQ", cid, 0, log, log) + data)


def chunk(raw: bytes, comp="", data=None, extra=b"", usize=None) -> bytes:
    data = raw if data is None else data
    return record(6, struct.pack("<QQQI", T0, T0, len(raw) if usize is None else usize, zlib.crc32(raw)) + synth._str(comp)
                  + struct.pack("<Q", len(data)) + data + extra)


def mcap(tmp_path, *records: bytes, header=HEADER, end=None):
    path = tmp_path / "x.mcap"
    path.write_bytes(synth.MAGIC + header + b"".join(records) + (end or record(15, bytes(4))) + record(2, bytes(20)) + synth.MAGIC)
    return path


# -- M1: framing never decides how much is buffered ----------------------------


@pytest.mark.parametrize("length", [0, 3, 5, 30_000_000])
def test_m1_data_end_must_be_exactly_four_bytes(tmp_path, monkeypatch, length):
    asked = []
    fill = _Window.fill
    monkeypatch.setattr(_Window, "fill", lambda w, n: (asked.append(n), fill(w, n))[1])
    code, checks, _ = audit(mcap(tmp_path, end=record(15, bytes(length))))
    assert code == 1 and f"DataEnd record is {length} bytes" in checks["MCAP001"].findings[0].message
    assert max(asked) <= 4 * 1024 * 1024


def test_m1_chunk_extension_bytes_are_streamed(tmp_path, monkeypatch):
    asked = []
    fill = _Window.fill
    monkeypatch.setattr(_Window, "fill", lambda w, n: (asked.append(n), fill(w, n))[1])
    code, _, facts = audit(mcap(tmp_path, chunk(schema() + channel() + message(), extra=bytes(30_000_000)), schema(), message()))
    assert code == 0 and facts.messages == 2
    assert max(asked) <= 4 * 1024 * 1024


def test_m1_window_refuses_to_grow_past_its_ceiling(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(bytes(10_000))
    with open(path, "rb") as f:
        w = _Window(f, 10_000, 5_000)
        assert w.fill(5_000)
        with pytest.raises(RuntimeError, match="ceiling"):
            w.fill(5_001 + 5_000)


# -- M2: an incomplete compressed frame is damage, even if all output came out -


def _scratch(n):
    return memoryview(bytearray(n))


@pytest.mark.parametrize("checksum", [True, False])
@pytest.mark.parametrize("size", [0, 1, 1000, 300_000])
def test_m2_cut_zstd_frames_are_rejected(checksum, size):
    raw = os.urandom(size // 2) + bytes(size - size // 2)
    whole = zstandard.ZstdCompressor(write_checksum=checksum).compress(raw)
    assert bytes(_decompress("zstd", memoryview(whole), size, _scratch)) == raw
    assert bytes(_decompress("zstd", memoryview(whole + whole), 2 * size, _scratch)) == raw * 2
    for cut in {1, 2, 3, 4, 5, len(whole) // 2, len(whole) - 1} & set(range(1, len(whole))):
        with pytest.raises((ValueError, zstandard.ZstdError)):
            _decompress("zstd", memoryview(whole[:-cut]), size, _scratch)


def test_m2_corrupt_zstd_checksum_is_rejected():
    whole = bytearray(zstandard.ZstdCompressor(write_checksum=True).compress(b"abc" * 1000))
    whole[-1] ^= 1
    with pytest.raises((ValueError, zstandard.ZstdError)):
        _decompress("zstd", memoryview(whole), 3000, _scratch)


def test_m2_streamed_frame_without_a_content_size():
    c = zstandard.ZstdCompressor(write_checksum=True).compressobj()
    whole = c.compress(b"hello" * 50_000) + c.flush()
    assert len(_decompress("zstd", memoryview(whole), 250_000, _scratch)) == 250_000
    with pytest.raises((ValueError, zstandard.ZstdError)):
        _decompress("zstd", memoryview(whole[:-4]), 250_000, _scratch)


@pytest.mark.parametrize("checksum", [True, False])
@pytest.mark.parametrize("size", [0, 1000])
def test_m2_cut_lz4_frames_are_rejected(checksum, size):
    whole = lz4.frame.compress(b"x" * size, content_checksum=checksum)
    assert bytes(_decompress("lz4", memoryview(whole), size, _scratch)) == b"x" * size
    for cut in (1, 2, 4, 5):
        with pytest.raises((ValueError, RuntimeError, EOFError)):
            _decompress("lz4", memoryview(whole[:-cut]), size, _scratch)


def test_m2_end_to_end(tmp_path):
    raw = schema() + channel() + message()
    data = zstandard.ZstdCompressor(write_checksum=True).compress(raw)
    assert audit(mcap(tmp_path, chunk(raw, "zstd", data)))[0] == 0
    code, checks, _ = audit(mcap(tmp_path, chunk(raw, "zstd", data[:-4])))
    assert code == 1 and "incomplete" in checks["MCAP001"].findings[0].message


# -- M3: definitions are validated ---------------------------------------------


@pytest.mark.parametrize(("records", "why"), [
    ([schema(), schema(data=b"int32 data\n"), channel(), message()], "schema ID 1 is redefined"),
    ([schema(), channel(), channel(topic="/other"), message()], "channel ID 0 is redefined"),
    ([schema(), channel(), channel(meta={"k": "v"}), message()], "channel ID 0 is redefined"),
    ([channel(sid=7), message()], "refers to schema 7"),
    ([channel(), schema(), message()], "refers to schema 1"),
])
@pytest.mark.parametrize("chunked", [True, False])
def test_m3_contradictory_definitions_fail(tmp_path, records, why, chunked):
    code, checks, _ = audit(mcap(tmp_path, *([chunk(b"".join(records))] if chunked else records)))
    assert code == 1 and why in checks["MCAP001"].findings[0].message


def test_m3_schema_id_zero_is_reported_and_ignored(tmp_path):
    code, checks, facts = audit(mcap(tmp_path, schema(0), channel(sid=0), message()))
    assert code == 0 and checks["MCAP001"].status == "warn" and facts.topics["/b"].type == ""


def test_m3_identical_redefinitions_are_normal(tmp_path):
    a, b = channel(meta={"x": "1", "y": "2"}), channel(meta={"y": "2", "x": "1"})
    code, checks, _ = audit(mcap(tmp_path, schema(), a, message(), chunk(schema() + b + message())))
    assert code == 0 and checks["MCAP001"].status == "pass"


@pytest.mark.parametrize("op", [0, 1, 2, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])
def test_m3_misplaced_records_in_a_chunk_are_corrupt(tmp_path, op):
    code, checks, _ = audit(mcap(tmp_path, chunk(schema() + channel() + message() + record(op, bytes(40)))))
    assert code == 1 and "not allowed inside a chunk" in checks["MCAP001"].findings[0].message


@pytest.mark.parametrize("op", [0x10, 0x7F, 0x80, 0xFF])
def test_m3_future_and_private_records_in_a_chunk_are_ignored(tmp_path, op):
    assert audit(mcap(tmp_path, chunk(schema() + channel() + message() + record(op, b"?"))))[0] == 0


@pytest.mark.parametrize("body", [b"", b"\xff\xff\0\0ab", synth._str("ros2"), synth._str("ros2") + b"\x09\0\0\0x"])
def test_m3_malformed_header(tmp_path, body):
    code, checks, _ = audit(mcap(tmp_path, schema(), channel(), message(), header=record(1, body)))
    assert code == 1 and "malformed Header" in checks["MCAP001"].findings[0].message


def test_m3_second_header(tmp_path):
    assert audit(mcap(tmp_path, schema(), HEADER))[0] == 1


# -- M4: every scan is accounted for -------------------------------------------

RULE = '[[timing.tf]]\nscan = "/scan"\nedge = ["odom", "base"]\nmax_lag = "100ms"\n'


def scans_and_tf(path, scans, tfs, scan_topic="/scan", tf_topic="/tf", edge=("odom", "base")):
    """`scans` are seconds; `tfs` are seconds, or (log, stamp) pairs."""
    msgs = [(scan_topic, SCAN, T0 + round(t * SEC), synth.laser_scan(T0 + round(t * SEC), [t])) for t in scans]
    for t in tfs:
        log, stamp = t if isinstance(t, tuple) else (t, t)
        msgs.append((tf_topic, TF, T0 + round(log * SEC), synth.tf([(T0 + round(stamp * SEC), *edge, 0.0)])))
    return write(path, sorted(msgs, key=lambda m: m[2]))


def tenth(a, b):
    return [i / 10 for i in range(a, b)]


def test_m4_one_transform_and_ten_scans_is_not_a_pass(tmp_path):
    path = scans_and_tf(tmp_path / "a.mcap", [x + 0.05 for x in tenth(0, 10)], [0])
    code, checks, facts = audit(path, RULE)
    assert code == 4 and checks["TIME002"].status == "not_evaluable"
    assert facts.tf_lags[0].insufficient == 10


def test_m4_scans_that_ran_out_of_time_fail(tmp_path):
    path = scans_and_tf(tmp_path / "a.mcap", [x + 0.05 for x in tenth(0, 50)], [0])
    f = audit(path, RULE.replace("100ms", "1h"))[2].tf_lags[0]
    assert audit(path, RULE.replace("100ms", "1h"))[0] == 1
    assert (f.scans, f.covered, f.expired + f.insufficient) == (50, 0, 50) and 9 <= f.insufficient <= 11


def test_m4_scans_before_the_first_transform_count(tmp_path):
    path = scans_and_tf(tmp_path / "a.mcap", tenth(0, 60), [i / 50 for i in range(150, 300)])
    code, checks, facts = audit(path, RULE)
    assert code == 1 and facts.tf_lags[0].before_first == 30
    assert "before the first transform" in checks["TIME002"].findings[0].message


def test_m4_a_transform_from_the_far_future_covers_nothing(tmp_path):
    path = scans_and_tf(tmp_path / "a.mcap", [x + 0.05 for x in tenth(0, 50)], [0, (0.01, 3600)])
    code, _, facts = audit(path, RULE)
    assert code == 1 and facts.tf_lags[0].covered == 0 and facts.tf_lags[0].wide == 50


def test_m4_bracketing_uses_neighbours_not_the_newest(tmp_path):
    good = scans_and_tf(tmp_path / "a.mcap", [x + 0.05 for x in tenth(0, 50)], tenth(0, 60))
    f = audit(good, RULE)[2].tf_lags[0]
    assert audit(good, RULE)[0] == 0 and f.covered == f.scans == 50


def test_m4_queue_overflow_is_a_limit_not_a_tf_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("mcap_trust.scan.MAX_PENDING_SCANS", 5)
    path = scans_and_tf(tmp_path / "a.mcap", [x + 0.05 for x in tenth(0, 9)], [0, 1.0])
    code, checks, facts = audit(path, RULE.replace("100ms", "1h"))
    assert code == 4 and facts.tf_lags[0].overflow == 4 and facts.tf_lags[0].uncovered == 0
    assert checks["LIMIT001"].status == "not_evaluable" and checks["TIME002"].status != "fail"


def test_m4_long_histories_stay_bounded_and_exact(tmp_path):
    path = scans_and_tf(tmp_path / "a.mcap", [x + 0.005 for x in tenth(0, 1200)], [i / 100 for i in range(12_010)])
    f = audit(path, RULE)[2].tf_lags[0]
    assert f.covered == f.scans == 1200


# -- M5: `after` follows event time, not confirmation time ----------------------


def two_signals(path, a, b, dt=100 * MS, b_first=False):
    msgs = []
    for i, (x, y) in enumerate(zip(a, b, strict=True)):
        pair = [("/a", F32, T0 + i * dt, synth.Cdr().put("f", x).done()), ("/b", F32, T0 + i * dt, synth.Cdr().put("f", y).done())]
        msgs += pair[::-1] if b_first else pair
    return str(write(path, msgs))


def _events(names="ab", sustain_a="1s", sustain_b=None):
    spec = {"a": '[events.a]\ntopic = "/a"\nfield = "data"\ntrigger = "above"\nthreshold = 0.5\n' + f'sustain = "{sustain_a}"\n',
            "b": '[events.b]\ntopic = "/b"\nfield = "data"\ntrigger = "above"\nthreshold = 0.5\nafter = "a"\n'
                 + (f'sustain = "{sustain_b}"\n' if sustain_b else "")}
    return config("".join(spec[n] for n in names))


def times(path, cfg):
    return [(e.name, round((e.t_ns - T0) / SEC, 3)) for e in scan(path, cfg).events.events]


@pytest.mark.parametrize("names", ["ab", "ba"])
@pytest.mark.parametrize("b_first", [True, False])
@pytest.mark.parametrize("sustain_b", [None, "200ms"])
def test_m5_dependent_event_during_confirmation(tmp_path, names, b_first, sustain_b):
    """A holds from 0.0 s and is confirmed at 2.0 s; B happens at 1.0 s and is over by 1.5 s."""
    a = [1] * 30
    b = [1 if 10 <= i < 15 else 0 for i in range(30)]
    path = two_signals(tmp_path / "x.mcap", a, b, b_first=b_first)
    assert times(path, _events(names, "2s", sustain_b)) == [("a", 0.0), ("b", 1.0)]


@pytest.mark.parametrize("names", ["ab", "ba"])
@pytest.mark.parametrize("b_first", [True, False])
@pytest.mark.parametrize("sustain", ["0s", "500ms"])
def test_m5_equal_timestamps_do_not_depend_on_order(tmp_path, names, b_first, sustain):
    path = two_signals(tmp_path / "x.mcap", [0] * 5 + [1] * 10, [0] * 5 + [1] + [0] * 9, b_first=b_first)
    assert times(path, _events(names, sustain)) == [("a", 0.5), ("b", 0.5)]


@pytest.mark.parametrize("b_first", [True, False])
def test_m5_earlier_dependent_is_still_rejected(tmp_path, b_first):
    path = two_signals(tmp_path / "x.mcap", [0] * 5 + [1] * 20, [0] * 4 + [1] * 21, b_first=b_first)
    assert times(path, _events()) == [("a", 0.5)]


def test_m5_unconfirmed_dependency_releases_nothing(tmp_path):
    path = two_signals(tmp_path / "x.mcap", [1] * 5 + [0] * 25, [0, 1, 0] * 10)
    assert times(path, _events()) == []


def test_m5_chain_and_first_message(tmp_path):
    cfg = config('[events.c]\ntopic = "/b"\ntrigger = "first_message"\nafter = "b"\n'
                 '[events.b]\ntopic = "/b"\nfield = "data"\ntrigger = "rising_edge"\nafter = "a"\n'
                 '[events.a]\ntopic = "/a"\nfield = "data"\ntrigger = "above"\nthreshold = 0.5\nsustain = "1s"\n')
    path = two_signals(tmp_path / "x.mcap", [0, 0] + [1] * 20, [0] * 6 + [1] + [0] * 15)
    assert times(path, cfg) == [("a", 0.2), ("b", 0.6), ("c", 0.6)]


# -- M6 and M7: lost evidence never becomes a regression -----------------------

DIFF = """
[events.a]
topic = "/a"
field = "data"
trigger = "rising_edge"
[events.b]
topic = "/b"
field = "data"
trigger = "rising_edge"
[[metrics]]
name = "peak_a"
topic = "/a"
field = "data"
reduce = "max"
window = { event = "a", from = "0s", to = "300ms" }
tolerance = { abs = 0.1, rel = 0 }
[[metrics]]
name = "peak_b"
topic = "/b"
field = "data"
reduce = "max"
window = { event = "b", from = "0s", to = "300ms" }
tolerance = { abs = 0.1, rel = 0 }
"""
PULSE = [0, 0, 1, 1, 0, 0, 0, 0]


def diff(base, cand, cfg):
    checks, rows = compare(*(summarize(scan(p, cfg), "x", cfg) for p in (base, cand)), cfg)
    return {c.id: c for c in checks}, {r.metric: r.status for r in rows}


def cli_diff(tmp_path, base, cand, text=DIFF, *args):
    c = tmp_path / "c.toml"
    c.write_text("version = 1\n" + text)
    return run("diff", base, cand, "--config", c, *args)


def test_m6_event_cap_blocks_the_comparison(tmp_path, capsys):
    base = two_signals(tmp_path / "b.mcap", PULSE, PULSE)
    many = two_signals(tmp_path / "c.mcap", [0, 1] * 4, [0, 5] * 4)
    assert cli_diff(tmp_path, base, many) == 3
    assert cli_diff(tmp_path, base, many, "[limits]\nmax_events = 2\n" + DIFF) == 4
    checks, _ = diff(base, many, config("[limits]\nmax_events = 2\n" + DIFF))
    assert not checks["DIFF001"].findings and not checks["DIFF002"].findings
    capsys.readouterr()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_m7_non_finite_samples_make_the_signal_inconclusive(tmp_path, capsys, bad):
    base = two_signals(tmp_path / "b.mcap", PULSE, PULSE)
    cand = two_signals(tmp_path / "c.mcap", [0, 0, bad, bad, 0, 0, 0, 0], PULSE)  # the pulse on /a may be hidden
    checks, rows = diff(base, cand, config(DIFF))
    assert not checks["DIFF001"].findings and checks["DIFF001"].blocked
    assert rows == {"peak_a": "not_evaluable", "peak_b": "pass"}
    assert cli_diff(tmp_path, base, cand) == 4
    capsys.readouterr()


def test_m6_independent_regression_still_counts(tmp_path, capsys):
    base = two_signals(tmp_path / "b.mcap", PULSE, PULSE)
    cand = two_signals(tmp_path / "c.mcap", [0, 0, float("nan"), 1, 0, 0, 0, 0], [0, 0, 9, 9, 0, 0, 0, 0])
    assert diff(base, cand, config(DIFF))[1] == {"peak_a": "not_evaluable", "peak_b": "fail"}
    assert cli_diff(tmp_path, base, cand) == 3
    capsys.readouterr()


def test_m7_tolerated_drops_are_explicit(tmp_path):
    nan = [0, float("nan"), 1, 1, 0, 0, 0, 0]
    path = two_signals(tmp_path / "x.mcap", nan, PULSE)
    assert "1 sample" in scan(path, config(DIFF)).events.unavailable["/a.data"]
    assert not scan(path, config("[diff]\nmax_dropped_samples = 1\n" + DIFF)).events.unavailable


def test_m7_a_failing_signal_does_not_hide_its_neighbour(tmp_path):
    text = "".join(f'[events.{n}]\ntopic = "/scan"\nfield = "{f}"\ntrigger = "above"\nthreshold = 0.5\n'
                   for n, f in (("far", "ranges[5]"), ("near", "ranges[0]")))
    path = write(tmp_path / "a.mcap", [("/scan", SCAN, T0 + i * 100 * MS, synth.laser_scan(T0 + i * 100 * MS, [float(i)]))
                                       for i in range(20)])
    ev = scan(str(path), config(text)).events
    assert [e.name for e in ev.events] == ["near"]
    assert "20 sample(s)" in ev.unavailable["/scan.ranges[5]"] and "/scan.ranges[0]" not in ev.unavailable


def test_missing_repeat_makes_the_pairing_ambiguous(tmp_path):
    base = two_signals(tmp_path / "b.mcap", [0, 1, 0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0], [0] * 13)
    cand = two_signals(tmp_path / "c.mcap", [0, 0, 0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0], [0] * 13)
    checks, rows = diff(base, cand, config(DIFF))
    assert "3 times in the baseline but 2" in checks["DIFF001"].findings[0].message
    assert rows["peak_a"] == "not_evaluable" and not checks["DIFF002"].findings


# -- M8: the violating frozen run is the one reported --------------------------


def imu_and_odom(path, content, speed, odom="/odom", imu="/imu"):
    """20 s at 20 Hz. `content(i)` is the IMU reading, `speed(i)` the robot's."""
    msgs = []
    for i in range(400):
        t = T0 + i * 50 * MS
        msgs.append((imu, "sensor_msgs/msg/Imu", t, synth.imu(t, [content(i), 0, 0], [0, 0, 9.8])))
        msgs.append((odom, "nav_msgs/msg/Odometry", t + MS, synth.odometry(t, 0, speed(i))))
    return write(path, msgs)


def test_m8_a_short_run_while_moving_does_not_hide_the_violation(tmp_path):
    # Moving and briefly repeating (1.0 s, allowed) first; then 6 s frozen while parked.
    path = imu_and_odom(tmp_path / "a.mcap", lambda i: -1 if 20 <= i < 40 else -2 if 200 <= i < 320 else i,
                        lambda i: 1.0 if i < 100 else 0.0)
    code, checks, _ = audit(path, '[topics."/imu"]\nstale_after = "5s"')
    f = checks["STALE001"].findings[0]
    assert code == 1 and f.evidence["repeated_messages"] == 120 and f.evidence["robot_moving"] is False


def test_m8_a_long_slow_run_does_not_hide_a_frozen_one(tmp_path):
    slow = [(T0 + 20 * SEC + i * 3 * SEC, 1.0) for i in range(12)]
    fast = [(T0 + i * 100 * MS, 7.0 if 50 <= i < 100 else float(i)) for i in range(200)]
    path = write(tmp_path / "a.mcap", [("/scan", SCAN, t, synth.laser_scan(t, [v])) for t, v in fast + slow])
    assert audit(path)[1]["STALE001"].findings[0].evidence["repeated_messages"] == 50


def test_m8_motion_after_the_last_repeat_is_not_blamed(tmp_path):
    # The IMU repeats until 10 s, stops, and publishes again at 15 s. The robot starts moving at 12 s.
    msgs = []
    for i in range(400):
        t = T0 + i * 50 * MS
        if i < 200 or i >= 300:
            msgs.append(("/imu", "sensor_msgs/msg/Imu", t, synth.imu(t, [max(0, i - 200), 0, 0], [0, 0, 9.8])))
        msgs.append(("/odom", "nav_msgs/msg/Odometry", t + MS, synth.odometry(t, 0, 1.0 if i >= 240 else 0.0)))
    _, checks, facts = audit(write(tmp_path / "a.mcap", msgs))
    assert list(facts.topics["/imu"].frozen) == [False] and checks["STALE001"].status == "not_evaluable"


def test_motion_thresholds_are_configurable(tmp_path):
    path = imu_and_odom(tmp_path / "a.mcap", lambda i: 0, lambda i: 0.03)
    assert audit(path)[1]["STALE001"].status == "not_evaluable"
    assert audit(path, "[motion]\nmin_linear = 0.01")[1]["STALE001"].findings[0].evidence["robot_moving"] is True


# -- M9: clock -----------------------------------------------------------------


def clock_bag(path, sim, n=1000, dt=20 * MS, topic="/clock", log=None, pub=None):
    """`sim`, `log` and `pub` map a sample number to nanoseconds."""
    log = log or (lambda i: T0 + i * dt)
    return write(path, [(topic, CLOCK, log(i), synth.clock(sim(i)), (pub or log)(i)) for i in range(n)])


SIM0 = 1000 * SEC


def test_m9_zero_sustain_needs_a_slow_window(tmp_path):
    exact = clock_bag(tmp_path / "a.mcap", lambda i: SIM0 + i * 20 * MS)
    assert audit(exact, '[clock]\nsustain = "0s"')[0] == 0
    dip = clock_bag(tmp_path / "b.mcap", lambda i: SIM0 + (i if i < 500 else 500 + (i - 500) // 2) * 20 * MS)
    assert audit(dip, '[clock]\nsustain = "0s"')[0] == 1


def test_m9_tick_spacing_is_not_a_pause(tmp_path):
    path = clock_bag(tmp_path / "a.mcap", lambda i: SIM0 + i * 2 * SEC, n=30, dt=2 * SEC)
    code, _, facts = audit(path, '[clock]\nmax_pause = "500ms"')
    assert code == 0 and facts.clocks["/clock"].pause_ns == 0


def test_m9_short_pauses_are_measured_exactly(tmp_path):
    # The clock repeats one value for samples 500 to 520, then catches up, so no 1 s sample shows it.
    path = clock_bag(tmp_path / "a.mcap", lambda i: SIM0 + (500 if 500 <= i <= 520 else i) * 20 * MS)
    code, checks, _ = audit(path, '[clock]\nmax_pause = "300ms"')
    assert code == 1 and checks["CLOCK001"].findings[0].evidence["pause_ns"] == 400 * MS
    assert audit(path, '[clock]\nmax_pause = "500ms"')[0] == 0


def test_m9_one_late_message_does_not_prove_independence(tmp_path):
    late = lambda i: SIM0 + i * 20 * MS + (900 * MS if i == 999 else MS)  # noqa: E731
    path = clock_bag(tmp_path / "a.mcap", lambda i: SIM0 + i * 20 * MS, log=late)
    code, checks, _ = audit(path, "[clock]")
    assert code == 4 and "no independent clock" in checks["CLOCK001"].reason


def test_m9_a_different_publish_time_does_not_prove_independence(tmp_path):
    path = clock_bag(tmp_path / "a.mcap", lambda i: SIM0 + i * 20 * MS, log=lambda i: SIM0 + i * 20 * MS + 3 * MS,
                     pub=lambda i: SIM0 + i * 20 * MS + (700 * MS if i % 2 else 0))
    assert audit(path, "[clock]")[0] == 4
    assert audit(path, '[clock]\nreference = "log_time"')[0] == 0  # the user may vouch for it


# -- M10: file order is not time order -----------------------------------------


def test_m10_reordered_messages_do_not_create_a_stall(tmp_path):
    order = [0, 5, 1, 2, 3, 4]
    path = write(tmp_path / "a.mcap", [("/b", BOOL, T0 + (10 * r + s) * SEC, synth.boolean(1)) for r in range(6) for s in
                                       [*order, 6, 7, 8, 9]])
    _, checks, facts = audit(path, '[recording]\nmax_stall = "1500ms"\n[topics."/b"]\nmax_gap = "1500ms"')
    assert facts.stalls.largest[0] == facts.topics["/b"].max_gap_ns == SEC
    assert checks["REC003"].status == checks["GAP001"].status == "pass"


def test_m10_gaps_match_a_sorted_reference():
    import random
    rng = random.Random(3)
    for _ in range(200):
        ts = [rng.randrange(1000) for _ in range(rng.randrange(2, 60))]
        g, first, last = Gaps(), ts[0], ts[0]
        for t in ts[1:]:
            if t >= last:
                g.add(last, t)
                last = t
            elif t < first:
                g.add(t, first)
                first = t
            else:
                g.fill(t)
        s = sorted(ts)
        assert g.exact and g.largest[0] == max(b - a for a, b in zip(s, s[1:], strict=False))


def test_m10_gaps_admit_when_they_lost_track():
    g = Gaps()
    for i in range(100):
        g.add(i * 100, i * 100 + 50 + i % 7)
    for i in range(100):
        g.fill(i * 100 + 25)
    assert len(g.top) <= Gaps.CAP and (g.exact or g.lost >= g.largest[0])


def test_m10_envelope_files_late_samples_where_they_belong():
    e = Envelope()
    for t, v in ((0, 10), (5, 50), (1, 1), (5, 40), (3, 30), (0, 9)):
        e.add(t * SEC, v)
    assert e.points() == [(0, 9), (1, 1), (3, 30), (5, 40)]


def test_m10_late_messages_are_not_backward_stamps(tmp_path):
    order = [i ^ 1 for i in range(100)]
    msgs = [("/scan", SCAN, T0 + i * 100 * MS, synth.laser_scan(T0 + i * 100 * MS, [float(i)])) for i in order]
    assert audit(write(tmp_path / "a.mcap", msgs))[1]["TIME003"].status == "pass"


# -- M11: profiles -------------------------------------------------------------


@pytest.fixture
def profile(bags, tmp_path, capsys):
    p = tmp_path / "base.json"
    assert run("profile", bags("baseline"), "--config", EXAMPLE, "-o", p) == 0
    capsys.readouterr()
    return p


def test_m11_changed_trust_contract_is_surfaced(bags, tmp_path, profile, capsys):
    stricter, out = tmp_path / "s.toml", tmp_path / "r.json"
    stricter.write_text(EXAMPLE.read_text().replace('max_gap = "300ms"', 'max_gap = "150ms"'))
    assert run("diff", profile, bags("candidate_ok"), "--config", stricter, "--json", out) == 4
    r = json.loads(out.read_text())
    assert next(c for c in r["checks"] if c["id"] == "PROFILE002")["status"] == "not_evaluable"
    assert r["baseline_profile"]["source"].startswith("baseline") and r["baseline_profile"]["contract_fingerprint"]
    looser = tmp_path / "l.toml"
    looser.write_text(EXAMPLE.read_text().replace('abs = "150ms"', 'abs = "1s"'))
    assert run("diff", profile, bags("candidate_ok"), "--config", looser) == 0  # budgets may change freely
    assert run("diff", profile, bags("candidate_ok"), "--strict") == 4
    capsys.readouterr()


def _set(path, value):
    def change(d):
        *head, last = path
        for k in head:
            d = d[k]
        d[last] = value
    return change


@pytest.mark.parametrize("change", [
    _set(["metrics", 0, "complete"], "false"), _set(["metrics", 0, "complete"], 1), _set(["metrics", 0, "complete"], False),
    _set(["metrics", 0, "value"], "1.5"), _set(["metrics", 0, "value"], None), _set(["metrics", 0, "value"], True),
    _set(["metrics", 0, "samples"], 1.5), _set(["metrics", 0, "metric"], "nope"), _set(["metrics", 0, "occurrence"], 9),
    _set(["events", 0, "occurrence"], 2), _set(["events", 0, "occurrence"], True), _set(["events", 0, "occurrence"], 0),
    _set(["events", 0, "name"], "nope"), _set(["events", 0, "t_ns"], 5), _set(["events", 0, "t_ns"], "1e9"),
    _set(["events"], []), _set(["events"], {}), _set(["strict"], "false"), _set(["contract_fingerprint"], "sha256:0"),
    _set(["config", "topics"], {}), _set(["mcap_trust_profile"], True),
    lambda d: d["events"].append(d["events"][-1]), lambda d: d["events"].reverse(), lambda d: d["metrics"].append(d["metrics"][0]),
    lambda d: d["metrics"].pop(), lambda d: d.pop("strict"),
])
def test_m11_tampered_profiles_are_rejected(profile, change):
    d = json.loads(profile.read_text())
    change(d)
    profile.write_text(json.dumps(d))
    with pytest.raises(ConfigError):
        load_profile(str(profile))


def test_m11_oversized_and_non_finite_input(profile, monkeypatch, tmp_path):
    text = profile.read_text()
    profile.write_text(re.sub(r'"value": [\d.]+', '"value": NaN', text, count=1))
    with pytest.raises(ConfigError, match="NaN"):
        load_profile(str(profile))
    profile.write_text("[" * 100_000)
    with pytest.raises(ConfigError):
        load_profile(str(profile))
    monkeypatch.setattr("mcap_trust.diff.MAX_PROFILE_BYTES", 100)
    profile.write_text(text)
    with pytest.raises(ConfigError, match="larger"):
        load_profile(str(profile))


# -- no hardcoded names --------------------------------------------------------


def test_names_no_robot_frame_or_topic_in_the_source():
    """Conventional basenames are defaults in one place each; nothing depends on frame names or root topics."""
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py"))
    code = re.sub(r'""".*?"""|#[^\n]*', "", source, flags=re.S)
    assert not re.findall(r"""b?["']/?(?:odom|map|base_link|base_footprint|/tf|/tf_static|/clock|/odom|/scan)["']""", code)


def test_names_scope_matching():
    assert nearest("/r1/scan", ["/tf", "/r1/tf", "/r2/tf"]) == ["/r1/tf"]
    assert nearest("/r1/lidar/scan", ["/r2/tf"]) == []
    assert nearest("/r1/scan", ["/tf", "/r2/tf"]) == ["/tf"]
    assert nearest("/scan", ["/r1/tf"]) == ["/r1/tf"] and nearest("/scan", ["/r1/tf", "/r2/tf"]) == []
    assert nearest_one("/r1/imu", ["/r1/odom", "/r1/wheel/odom"]) == "/r1/odom"
    assert nearest_one("/r1/imu", ["/r1/a", "/r1/b"]) is None


@pytest.mark.parametrize("parent", ["odom", "world", "camera_init"])
def test_names_default_tf_check_works_for_any_frame(tmp_path, parent):
    def bag(name, lag):
        msgs = [("/tf_static", TF, T0, synth.tf([(T0, "chassis", "lidar_mount", 0.0), (T0, "lidar_mount", "laser", 0.0)]))]
        for i in range(400):
            t = T0 + i * 20 * MS
            msgs.append(("/tf", TF, t, synth.tf([(t - lag, parent, "chassis", 0.0), (t, "chassis", "wheel", 0.0)])))
            if i % 5 == 0:
                msgs.append(("/scan", SCAN, t + MS, synth.laser_scan(t, [float(i)])))
        return write(tmp_path / name, msgs)
    _, checks, facts = audit(bag("a.mcap", 0))
    assert (facts.tf_lags[0].parent, facts.tf_lags[0].child) == (parent, "chassis") and checks["TIME002"].status == "pass"
    assert audit(bag("b.mcap", 300 * MS))[1]["TIME002"].status == "warn"


def two_robots(path, static=("/r1", "/r2"), lag2=0, speed2=1.0, freeze1=False):
    """Both robots use the same frame names."""
    msgs = [(f"{r}/tf_static", TF, T0, synth.tf([(T0, "base", "laser", 0.0)])) for r in static]
    for i in range(400):
        t = T0 + i * 20 * MS
        for r, lag, v in (("/r1", 0, 0.0), ("/r2", lag2, speed2)):
            msgs.append((f"{r}/tf", TF, t, synth.tf([(t - lag, "odom", "base", 0.0)])))
            msgs.append((f"{r}/odom", "nav_msgs/msg/Odometry", t, synth.odometry(t, 0, v)))
            if i % 5 == 0:
                msgs.append((f"{r}/scan", SCAN, t + MS, synth.laser_scan(t, [0.0 if freeze1 and r == "/r1" else float(i)])))
    return write(path, msgs)


def test_multi_robot_tf_is_not_mixed(tmp_path):
    _, checks, facts = audit(two_robots(tmp_path / "a.mcap", lag2=300 * MS))
    assert {(f.scan_topic, f.tf_topic) for f in facts.tf_lags} == {("/r1/scan", "/r1/tf"), ("/r2/scan", "/r2/tf")}
    assert [f.topic for f in checks["TIME002"].findings] == ["/r2/scan"]
    rule = '[[timing.tf]]\nscan = "/r1/scan"\nedge = ["odom", "base"]\nmax_lag = "50ms"\n'
    assert audit(two_robots(tmp_path / "b.mcap", lag2=300 * MS), rule)[0] == 0
    assert audit(two_robots(tmp_path / "c.mcap", lag2=300 * MS), rule + 'tf_topic = "/r2/tf"')[0] == 1


def test_multi_robot_static_transforms_are_not_mixed(tmp_path):
    path = two_robots(tmp_path / "a.mcap", static=("/r1",))
    findings = audit(path)[1]["TOP002"].findings
    assert [f.topic for f in findings] == ["/r2/tf_static"]
    edges = '[topics."{}/tf_static"]\nrequired_edges = [["base", "laser"]]'
    assert audit(path, edges.format("/r1"))[0] == 0
    assert audit(path, edges.format("/r2"))[0] == 1


def test_multi_robot_motion_is_not_mixed(tmp_path):
    path = two_robots(tmp_path / "a.mcap", freeze1=True)  # r1 is parked, r2 drives
    assert audit(path)[1]["STALE001"].status == "not_evaluable"
    checks = audit(path, '[topics."/r1/scan"]\nmotion_source = "/r2/odom"')[1]
    assert checks["STALE001"].findings[0].evidence["robot_moving"] is True
    assert audit(path, '[topics."/r1/scan"]\nmotion_source = "/nope"')[0] == 4


def test_static_role_can_be_configured(tmp_path):
    msgs = [("/fixed_frames", TF, T0, synth.tf([(T0, "base", "laser", 0.0)]))]
    msgs += [("/tf", TF, T0 + i * 20 * MS, synth.tf([(T0 + i * 20 * MS, "odom", "base", 0.0)])) for i in range(100)]
    path = write(tmp_path / "a.mcap", msgs)
    assert audit(path)[1]["TOP002"].status == "warn"
    assert audit(path, '[topics."/fixed_frames"]\nrole = "tf_static"')[1]["TOP002"].status == "pass"
    assert audit(path, '[topics."/fixed_frames"]\nrequired_edges = [["base", "laser"]]')[0] == 0
    assert audit(path, '[topics."/fixed_frames"]\nrequired_edges = [["base", "gps"]]')[0] == 1


def test_clock_topic_is_discovered_or_configured(tmp_path):
    slow = lambda i: SIM0 + i * 10 * MS  # noqa: E731
    one = clock_bag(tmp_path / "a.mcap", slow, topic="/sim/clock")
    assert audit(one)[1]["CLOCK001"].findings[0].topic == "/sim/clock"
    msgs = [(t, CLOCK, T0 + i * 20 * MS, synth.clock(SIM0 + i * ms * MS)) for i in range(1000) for t, ms in (("/a", 20), ("/b", 10))]
    two = write(tmp_path / "b.mcap", msgs)
    assert [f.topic for f in audit(two)[1]["CLOCK001"].findings] == ["/b"]
    assert audit(two, '[clock]\ntopic = "/a"')[0] == 0 and audit(two, '[clock]\ntopic = "/b"')[0] == 1
    assert audit(two, '[clock]\ntopic = "/c"')[0] == 4
    ev = '[events.e]\ntopic = "/a"\ntrigger = "first_message"\n[diff]\ntime_base = "sim"\n'
    assert "several clock topics" in scan(str(two), config(ev)).events.problems[0]
    assert not scan(str(two), config(ev + '[clock]\ntopic = "/b"')).events.problems


def test_custom_header_first_types_get_timing_checks(tmp_path, monkeypatch):
    monkeypatch.setitem(synth.SCHEMAS, "my_msgs/msg/Radar", synth.SCHEMAS["geometry_msgs/msg/TwistStamped"])
    msgs = [("/radar", "my_msgs/msg/Radar", T0 + i * 100 * MS,
             synth.twist_stamped(T0 + i * 100 * MS + (400 * MS if i > 50 else 0), float(i))) for i in range(100)]
    checks = audit(write(tmp_path / "a.mcap", msgs))[1]
    assert checks["TIME001"].findings[0].topic == checks["TIME004"].findings[0].topic == "/radar"


# -- other reader and policy findings ------------------------------------------


def small(tmp_path, **kw):
    return write(tmp_path / "s.mcap", [("/b", BOOL, T0 + i * 10**8, synth.boolean(1)) for i in range(30)], chunk_size=200, **kw)


@pytest.mark.parametrize(("field", "value"), [(0, 8), (0, 0), (8, 99), (8, 1 << 40)])
def test_footer_offsets_must_be_right(tmp_path, field, value):
    path = small(tmp_path, crc=False)
    patch(path, find(path, 2) + 9 + field, struct.pack("<Q", value))
    code, checks, _ = audit(path)
    assert code == 1 and "Footer says the summary" in checks["MCAP001"].findings[0].message


def test_wrong_summary_start_does_not_hide_a_bad_crc(tmp_path):
    path = small(tmp_path)
    patch(path, find(path, 2) + 9, struct.pack("<Q", 8))
    _, checks, facts = audit(path)
    assert checks["MCAP001"].status == "fail" and facts.integrity.crc["summary"].state == "corrupt"


@pytest.mark.parametrize("change", ["duplicate", "offset"])
def test_wrong_chunk_indexes_are_caught(tmp_path, change):
    path = small(tmp_path, crc=False)
    first, second = find(path, 8, 0), find(path, 8, 1)
    data = path.read_bytes()
    size = 9 + struct.unpack_from("<Q", data, first + 1)[0]
    patch(path, second, data[first : first + size]) if change == "duplicate" else patch(path, second + 9 + 16, struct.pack("<Q", 12))
    code, checks, facts = audit(path)
    assert facts.integrity.index_state == "invalid" and code == 1 and checks["MCAP003"].status == "fail"


@pytest.mark.parametrize("bad", [True, False])
def test_large_attachment_headers_are_valid(tmp_path, bad):
    path = tmp_path / "a.mcap"
    w = synth.Writer(path)
    w.message(w.channel("/b", BOOL), T0, synth.boolean(1))
    w.attachment("n" * 200_000, b"x" * 100, bad_crc=bad)
    w.close()
    code, _, facts = audit(path)
    assert code == int(bad) and facts.integrity.structure == "valid"


@pytest.mark.parametrize("length", [0, 19, 20, 28])
def test_damaged_attachments_do_not_derail_the_scan(tmp_path, length):
    code, _, facts = audit(mcap(tmp_path, record(9, b"\xff" * length), schema(), channel(), message()))
    assert code == 1 and facts.messages == 1


def test_nested_fixed_arrays_are_capped_quickly():
    nested = "".join(f"===\nMSG: p/{a}\n{b}[4000] v\nstring s\n" for a, b in ("AB", "BC", "CD"))
    text = f"A[4000] a\nint32 x\n{nested}===\nMSG: p/D\nstring s\n"
    with pytest.raises(PathError, match="too large"):
        compile_path(parse_ros2msg("p/Root", text), "p/Root", "x")


def test_schema_cap_covers_names_and_topics(tmp_path):
    path = mcap(tmp_path, *(channel(i, 0, f"/{i}" + "t" * 1000) for i in range(20)), message(19))
    code, checks, facts = audit(path, '[limits]\nmax_schema_bytes = "5KiB"')
    assert len(facts.topics) < 6
    assert code == 4 and checks["LIMIT001"].blocked and checks["MCAP001"].status != "fail"


def test_oversized_schema_text_is_not_parsed(tmp_path):
    path = mcap(tmp_path, schema(data=b"# x\n" * 300_000 + b"bool data\n"), channel(), message())
    code, _, facts = audit(path)
    assert code == 4 and facts.integrity.limits_hit[0]["limit"] == "schema_text"


@pytest.mark.parametrize("what", ["channel", "schema"])
def test_skipped_definitions_are_inconclusive_not_corrupt(tmp_path, what):
    big = {"channel": (schema(), channel(meta={"k": "v" * 5000})), "schema": (schema(data=b"#" * 5000), channel())}[what]
    path = mcap(tmp_path, *big, message())
    assert audit(path)[0] == 0
    code, checks, facts = audit(path, '[limits]\nmax_record = "1KiB"')
    assert code == 4 and checks["MCAP001"].status == "not_evaluable" and not checks["MCAP001"].findings
    assert facts.orphan_messages == (what == "channel")


def test_channels_that_disagree_on_a_topic(tmp_path):
    path = mcap(tmp_path, schema(), schema(2, F32, b"float32 data\n"), channel(), channel(1, 2),
                *(message(i % 2, T0 + i * 10**8) for i in range(40)))
    code, checks, facts = audit(path)
    assert code == 0 and facts.topics["/b"].count == 40 and "disagree" in facts.topics["/b"].undecodable
    code, checks, _ = audit(path, f'[topics."/b"]\ntype = "{BOOL}"')
    assert code == 1 and "Float32" in checks["TOP001"].findings[0].message
    ev = scan(str(path), config('[events.e]\ntopic = "/b"\nfield = "data"\ntrigger = "rising_edge"')).events
    assert "disagree" in ev.unavailable["/b.data"]


def test_reasons_are_bounded():
    c = Check("X", "x")
    for i in range(10_000):
        c.skip(f"topic {i} " + "y" * 5000)
    assert len(c.reason) < MAX_NOTES * (MAX_NOTE_CHARS + 10) + 50 and "9992 more" in c.reason


def test_coverage_separates_structure_from_content(tmp_path, capsys):
    out = tmp_path / "r.json"
    path = write(tmp_path / "a.mcap", [("/scan", SCAN, T0 + i, b"\0\1\0\0junk") for i in range(5)])
    assert run("audit", path, "--json", out) == 0
    cov = json.loads(out.read_text())["recordings"]["recording"]["coverage"]
    assert (cov["structure_complete"], cov["content_complete"], cov["complete"]) == (True, False, False)
    capsys.readouterr()


def test_outputs_never_follow_a_hard_link_to_an_input(tmp_path, capsys):
    path = small(tmp_path)
    before = path.read_bytes()
    os.link(path, tmp_path / "report.json")
    assert run("audit", path, "--json", tmp_path / "report.json") == 2
    assert path.read_bytes() == before
    capsys.readouterr()


def test_quantiles_use_the_nearest_rank():
    h = LogHist()
    for v in (1, 2, 3, 4, 50):
        h.add(v)
    assert h.quantile(0.95) == 50 and h.quantile(0.5) == 3


def test_a_ten_hz_topic_reads_ten_hz(tmp_path):
    path = two_signals(tmp_path / "x.mcap", [0] * 10 + [1] * 20, [0] * 30)
    cfg = config('[events.e]\ntopic = "/a"\nfield = "data"\ntrigger = "rising_edge"\n[[metrics]]\nname = "hz"\ntopic = "/b"\n'
                 'reduce = "rate_hz"\nwindow = { event = "e", from = "0s", to = "1s" }\ntolerance = { abs = 0, rel = 0 }')
    assert scan(path, cfg).events.metrics[0].value == 10


@pytest.mark.parametrize("text", ["0.1ns", "1.0000000001s", "99999999999h", "9" * 400 + "s", "1.5"])
def test_durations_are_exact_or_rejected(text):
    with pytest.raises(ConfigError):
        parse_duration(text, "t")
    assert parse_duration("0.000000001s", "t") == 1 and parse_duration("9007199.254740993s", "t") == 9007199254740993


def test_contradictory_stale_settings():
    with pytest.raises(ConfigError, match="contradicts"):
        config('[topics."/a"]\nstale = "off"\nstale_after = "1s"')


def test_future_messages_are_counted_against_the_configured_limit(tmp_path):
    msgs = [("/scan", SCAN, T0 + i * 100 * MS, synth.laser_scan(T0 + i * 100 * MS + (3 if i % 2 else 1) * MS, [float(i)]))
            for i in range(20)]
    f = audit(write(tmp_path / "a.mcap", msgs), '[timing]\nmax_future = "2ms"')[1]["TIME004"].findings[0]
    assert f.evidence["messages"] == 10

