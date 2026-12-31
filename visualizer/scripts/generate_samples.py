"""Regenerate the bundled sample reports by running the real mcap-trust CLI.

Nothing here is hand-written JSON: synthetic recordings go to a temporary directory,
`mcap-trust` audits or diffs them, and only its reports are kept.

    python scripts/generate_samples.py        (from visualizer/, with mcap-trust's dependencies installed)
"""

from __future__ import annotations

import contextlib
import heapq
import io
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True  # leave the parent project untouched
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

import synth  # noqa: E402
from mcap_trust.cli import main  # noqa: E402

OUT = HERE.parent / "src" / "samples"
SHOWN_DIR = "C:\\bags"  # stands in for the temporary directory in viewer commands
BIG = {"pixels": (1280, 720), "points": 20_000}
WRITER = {"chunk_size": 4 * 1024 * 1024, "compression": "zstd"}

CONTRACT = """
version = 1
[recording]
min_duration = "15s"
[topics."/scan"]
required = true
type = "sensor_msgs/msg/LaserScan"
min_hz = 9
max_gap = "300ms"
stale_after = "2s"
[topics."/camera/image_raw"]
required = true
min_hz = 9
stale_after = "2s"
[topics."/tf_static"]
required = true
required_edges = [["base_link", "laser"], ["base_link", "camera"]]
[timing]
max_step = "100ms"
max_backward = "50ms"
max_drift_ppm = 200
[[timing.sensor_pairs]]
topics = ["/scan", "/camera/image_raw"]
max_skew = "50ms"
[[timing.tf]]
scan = "/scan"
edge = ["odom", "base_link"]
max_lag = "40ms"
"""

CLOCK = """
[clock]
min_rtf = 0.90
sustain = "5s"
"""

EVENTS = """
[events.motion_start]
topic = "/odom"
field = "twist.twist.linear.x"
trigger = "above"
threshold = 0.1
sustain = "200ms"
[events.brake_cmd]
topic = "/emergency_brake"
field = "data"
trigger = "rising_edge"
[events.stopped]
topic = "/odom"
field = "twist.twist.linear.x"
trigger = "abs_below"
threshold = 0.02
sustain = "500ms"
after = "brake_cmd"
[[durations]]
name = "time_to_stop"
from = "brake_cmd"
to = "stopped"
tolerance = { abs = "150ms", rel = 0.10, direction = "increase" }
[[metrics]]
name = "peak_speed"
topic = "/odom"
field = "twist.twist.linear.x"
reduce = "max_abs"
window = { event = "motion_start", from = "-1s", to = "5s" }
tolerance = { abs = 0.05, rel = 0.05 }
[[metrics]]
name = "peak_yaw_rate"
topic = "/odom"
field = "twist.twist.angular.z"
reduce = "max_abs"
window = { event = "motion_start", from = "0s", to = "5s" }
tolerance = { abs = 0.05, rel = 0.10, direction = "increase" }
"""


class HardwareInTheLoop(synth.Drive):
    """Real sensors on wall time next to a simulator that publishes /clock and falls behind."""

    def messages(self):
        sim = synth.Drive(duration=self.duration, start=self.start, seed=self.seed, sim=lambda t: t if t < 20 else 20 + (t - 20) * 0.6)
        clock = sim._stream("/clock", "rosgraph_msgs/msg/Clock", 50, lambda t, ns, r: synth.clock(sim.sim_ns(t)))
        yield from heapq.merge(super().messages(), clock)


class ScanDropout(synth.Drive):
    """The lidar goes silent for 1.4 s."""

    def _recorded(self, stream):
        for m in super()._recorded(stream):
            if not (m[2] == "/scan" and 9.0 <= (m[0] - self.start) / synth.SEC < 10.4):
                yield m


def run(name: str, argv: list[str], expect: int, tmp: Path) -> None:
    out = tmp / f"{name}.json"
    with contextlib.redirect_stdout(io.StringIO()) as text:
        code = main([*argv, "--json", str(out)])
    print(text.getvalue())
    if code != expect:
        raise SystemExit(f"{name}: exit {code}, expected {expect}")
    report = json.loads(out.read_text("utf-8"))
    for rec in report["recordings"].values():
        rec["path"] = Path(rec["path"]).name
    cmds = report["viewer"]["local_commands"]
    for k in cmds:
        cmds[k] = cmds[k].replace(str(tmp), SHOWN_DIR)
    text = json.dumps(report, indent=2) + "\n"
    if str(tmp) in text or str(Path.home()).replace("\\", "\\\\") in text:
        raise SystemExit(f"{name}: a local path leaked into the report")
    (OUT / f"{name}.json").write_text(text, "utf-8", newline="\n")


def build() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d).resolve()
        audit_toml, clock_toml, diff_toml = tmp / "trust.toml", tmp / "clock.toml", tmp / "diff.toml"
        audit_toml.write_text(CONTRACT)
        clock_toml.write_text(CONTRACT + CLOCK)
        diff_toml.write_text(CONTRACT + EVENTS)

        def bag(name: str, drive: synth.Drive) -> str:
            path = tmp / f"{name}.mcap"
            drive.write(str(path), **WRITER)
            return str(path)

        day = 86_400 * synth.SEC
        p = bag("warehouse_loop_0412", synth.Drive(duration=60, brake=52, compressed=True, **BIG))
        run("healthy", ["audit", p, "--config", str(audit_toml)], 0, tmp)

        p = bag("dock_approach_0413", ScanDropout(duration=60, brake=55, seed=5, start=synth.T0 + day, drop=("/tf_static",),
                                                  freeze={"/camera/image_raw": (18.0, 38.0)}, **BIG))
        synth.truncate(p, 0.78)
        run("crash_frozen", ["audit", p, "--config", str(audit_toml)], 1, tmp)

        p = bag("hil_bench_0414", HardwareInTheLoop(
            duration=60, brake=52, seed=6, start=synth.T0 + 2 * day, tf_stamp_lag=0.25,
            offset={"/scan": lambda t: -0.3 if t > 30 else 0.0, "/imu": lambda t: -0.002 * t}, **BIG))
        run("clock_tf_sim", ["audit", p, "--config", str(clock_toml)], 1, tmp)

        a = bag("nav_main", synth.Drive(overshoot=0.40, **BIG))
        b = bag("nav_pr_1182", synth.Drive(seed=3, start=synth.T0 + 90_000 * synth.SEC, go=5.0, brake=14.0, decel=0.5, duration=24.0,
                                           overshoot=0.42, **BIG))
        run("regression_diff", ["diff", a, b, "--config", str(diff_toml)], 3, tmp)


if __name__ == "__main__":
    build()
