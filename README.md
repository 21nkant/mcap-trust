# mcap-trust

**Can you trust this robot recording? And did the new build drive worse than the old one?**

`mcap-trust` answers both from the command line, with exit codes your CI can act on. It reads ROS 2 `.mcap` files directly: no ROS install, no database, no upload, and about 35 MiB of memory whether the file is 76 MB or 10 GB.

```console
$ mcap-trust audit frozen.mcap
...
WARN  STALE001  Sensor data keeps changing
        /camera/image_raw: measurement content is identical in 80 consecutive messages over 7.9s
        while the robot was moving, although publishing continued @ 5.000s (2025-10-09T08:53:25.002180791Z)
```

That camera published at a healthy 10 Hz with fresh timestamps. Rate checks pass. Every frame was the same picture.

## Install

Needs Python 3.12 or later. Not on PyPI yet, so install from a checkout:

```bash
pip install -e .
```

## Try it in a minute

```bash
python tools/synth.py --list                         # 30 healthy and broken recordings to choose from
python tools/synth.py frozen_camera frozen.mcap
mcap-trust audit frozen.mcap                         # warns, exit 0
mcap-trust audit frozen.mcap --config examples/trust.toml   # declared in the contract: fails, exit 1

python tools/synth.py baseline base.mcap
python tools/synth.py candidate_slow_stop cand.mcap
mcap-trust diff base.mcap cand.mcap --config examples/trust.toml   # exit 3
```

```console
FAIL  DIFF002   Metrics within tolerance [candidate]
        time_to_stop #1: 1.48 s -> 2.96 s (+1.481 s, allowed 0.15 s) @ 16.961s (2025-10-10T09:53:36.962927475Z)
```

## What it checks

| | Question | IDs |
|---|---|---|
| **a** | Was the file cut off or damaged? Do the CRCs match? | `MCAP001` `MCAP002` `MCAP003` |
| **b** | Did the recorder, or one topic, stop early or stall? | `REC001` `REC002` `REC003` |
| **c** | Are required topics and static transforms there? Do rates and gaps hold? | `TOP001` `TOP002` `TOP003` `RATE001` `GAP001` |
| **d** | Is a sensor publishing the same data over and over? | `STALE001` |
| **e** | Do sensor clocks step, drift, disagree or run backwards? Is TF older than the scan? | `TIME001` to `TIME004` |
| **f** | Did the simulator fall behind real time? | `CLOCK001` |

`LIMIT001` reports data skipped by a memory cap, and `DECODE001` reports payloads that don't match their type.

Three rules keep the verdicts honest:

1. **Damage and broken contracts fail. Guesses warn.** With no config, only a damaged file fails. Anything inferred is a warning until you declare the limit in `trust.toml`, or pass `--strict`.
2. **"Could not check" is never "passed".** Each check returns `pass`, `warn`, `fail` or `not_evaluable`, with the reason. If a check you configured can't run, the exit code is 4.
3. **An untrusted recording gets no regression verdict**, and lost samples never turn into one. If a signal has undecodable, non-finite or very late samples, everything measured from it is inconclusive, while the rest of the diff still counts.

### No names are assumed

Topics are recognised by message type and namespace, not by a fixed list, so several robots in one recording are not mixed up:

- **TF.** Each scan is followed from its own `frame_id` up to the first moving transform, using the TF topic closest in namespace (`/robot1/scan` uses `/robot1/tf`, or `/tf` if there is nothing closer). If that is ambiguous, the check says so.
- **Static TF.** A TF topic is static if it was offered as `transient_local` or is named `tf_static`. Anything else: `role = "tf_static"`. `required_edges` works on any topic.
- **Clock.** Any `rosgraph_msgs/Clock` topic. If you record several, choose one with `clock.topic`.
- **Motion.** Whether a frozen sensor was moving comes from the closest odometry topic, or from `motion_source`. Set the thresholds in `[motion]`.

## Exit codes

| Code | Meaning | Typical CI reaction |
|---:|---|---|
| 0 | Pass | continue |
| 1 | Recording not trustworthy | record again |
| 2 | Usage or configuration error | fix the command or config |
| 3 | Behavioral regression | block the merge |
| 4 | Inconclusive: a required check couldn't run, or a resource limit was hit | look at it |
| 5 | I/O or internal error | retry, or report a bug |

## Event-aligned diff

Two runs never start at the same moment, so comparing them by wall clock is noise. You define events in `trust.toml`, and `mcap-trust` compares what happens around them:

```toml
[events.brake]
topic = "/emergency_brake"
field = "data"
trigger = "rising_edge"

[events.stopped]
topic = "/odom"
field = "twist.twist.linear.x"
trigger = "abs_below"
threshold = 0.02
sustain = "500ms"
after = "brake"        # otherwise it fires before the robot ever moves

[[durations]]
name = "time_to_stop"
from = "brake"
to = "stopped"
tolerance = { abs = "150ms", rel = 0.10, direction = "increase" }
```

- Triggers: `rising_edge`, `falling_edge`, `above`, `below`, `abs_below`, `first_message`.
- `[[metrics]]` measure a signal in a window around an event: `min`, `max`, `max_abs`, `mean`, `rms`, `first`, `last`, `count`, `rate_hz`.
- Missing, extra and reordered events are regressions in their own right.
- A change is allowed up to the larger of `abs` and `rel × baseline`, so near-zero baselines don't cause false alarms.
- There is no time-warping. It would hide exactly the slowdowns you are looking for.

**Keep the baseline in git, not the bag.** A profile is a few kilobytes of JSON:

```bash
mcap-trust profile base.mcap --config examples/trust.toml -o baseline.json
mcap-trust diff baseline.json cand.mcap
```

A profile records the trust contract its bag passed. You can change tolerances freely, but if the trust requirements in `--config` have changed since, the diff is inconclusive (exit 4) until you regenerate the profile. `diff` always needs events: pass `--config`, or a profile, which contains its own.

See [`examples/trust.toml`](examples/trust.toml) for a complete, commented contract. Unknown keys and bare-number durations are errors, so a typo can't silently disable a check.

## In CI

```yaml
- run: |
    mcap-trust diff baseline.json run.mcap --json report.json --md report.md \
      --artifact-url "https://your-bucket.example/run.mcap" || code=$?
    [ -f report.md ] && cat report.md >> "$GITHUB_STEP_SUMMARY"
    exit ${code:-0}
```

With `--artifact-url`, findings link to the exact moment in Foxglove. Foxglove must be able to fetch that URL. The URL is written into the reports, so don't pass one that contains a secret. Without it, reports give the command to open the file locally in Foxglove or Rerun, plus timestamps to copy.

JSON reports carry `schema_version` and store nanoseconds as strings, because JavaScript numbers lose precision at that size.

## Performance

`python bench/benchmark.py`, on Windows 11, Core Ultra 9 275HX, Python 3.12.10, one thread. Files were already in the page cache, so this measures processing, not your disk.

| Recording | File MB | Messages | File MB/s | Payload MB/s | Messages/s | Peak RSS MiB |
|---|---:|---:|---:|---:|---:|---:|
| uncompressed | 76 | 6,425 | 1,013 | 1,009 | 85,905 | 33 |
| zstd | 71 | 12,212 | 663 | 1,342 | 114,023 | 33 |
| lz4 | 72 | 12,212 | 307 | 613 | 52,091 | 36 |
| uncompressed x4 | 304 | 25,712 | 1,120 | 1,115 | 94,713 | 33 |
| zstd x4 | 284 | 48,855 | 703 | 1,425 | 120,971 | 34 |
| small messages | 75 | 202,498 | 141 | 123 | 382,181 | 33 |
| Tesla bag | 1098 | 315,493 | 1,309 | 1,291 | 376,012 | 26 |
| 10 GB of 1 MB images, 1 run | 10,019 | 40,000 | 1,260 | 1,260 | 5,032 | 34 |

- Peak memory grew by at most 0.4 MiB when the file grew fourfold. The benchmark exits non-zero if memory follows file size.
- **Small messages are the worst case.** Cost there is per message, not per byte.
- Beyond 10 GB is untested. Nothing in the design retains per-message state, but please measure before relying on it.

Memory depends on the largest chunk, not the file. Chunks above the caps in `[limits]` (256 MiB compressed, 512 MiB decompressed) are skipped and reported as inconclusive.

## Try it on public recordings

These are the exact files used during development.

**Tesla Model 3** ([`tfoldi/tesla3_av_rosbags`](https://huggingface.co/datasets/tfoldi/tesla3_av_rosbags), 1.1 GB, ROS 2). Passes; its CRCs are reported as absent.

```bash
curl -L -o tesla.mcap "https://huggingface.co/datasets/tfoldi/tesla3_av_rosbags/resolve/main/rosbag2_2024_02_10-14_24_59/rosbag2_2024_02_10-14_24_59_0.mcap"
mcap-trust audit tesla.mcap
```

**Campus drives** ([`OneLegend/av-campus-drives`](https://huggingface.co/datasets/OneLegend/av-campus-drives), ROS 2 Humble). Fetching only the first 80 MB of the 2.3 GB file gives you a genuine crash-cut recording: exit 1, with everything before the cut still analysed. Remove `-r 0-79999999` for the whole file.

```bash
curl -L -r 0-79999999 -o campus_cut.mcap "https://huggingface.co/datasets/OneLegend/av-campus-drives/resolve/main/campus_2026-10-23_00-10/bag/campus_2026-10-23_00-10_0.mcap"
mcap-trust audit campus_cut.mcap
```

It also shows a false positive. `/lio_sam/mapping/trajectory` is a computed `PointCloud2` that legitimately repeats, and `STALE001` warns about it. The fix is one line: `stale = "off"` for that topic.

**Off-road** ([`nominal-io/offroad_sim_mcaps`](https://huggingface.co/datasets/nominal-io/offroad_sim_mcaps), 6.3 and 10.5 GB). These files hold **ROS 1** messages, so you get integrity, rate and gap checks, while content checks report `not_evaluable`.

```bash
curl -L -r 0-79999999 -o forest_cut.mcap "https://huggingface.co/datasets/nominal-io/offroad_sim_mcaps/resolve/main/forest.mcap"
mcap-trust audit forest_cut.mcap
```

## Limits worth knowing

- **A clean early stop is invisible without an expectation.** Set `recording.min_duration` or `recording.end_event`.
- **A parked robot in a noise-free simulator looks like a frozen sensor.** If odometry says the robot is stationary, the check says it can't tell, unless you set `stale_after`.
- **Constant latency and constant clock offset look the same from one recording.** `sensor_pairs` measures their sum.
- **`--use-sim-time` recordings can't show simulator slowdown**, because `log_time` follows the clock. The check says so. It trusts a time source only if every sample is at least 60 s away from the simulation clock; if you know better, set `clock.reference`.
- **A few scans before the first transform can warn** in a very short recording, because nothing could have placed them.
- **A missing `/tf_static` is reported as consistent with a QoS mismatch.** The bag can't prove the cause.
- **Per-point timestamps inside a `PointCloud2` can hide a frozen lidar**, since the bytes still change.
- Content checks need `cdr` with `ros2msg` schemas. ROS 1, protobuf, `.db3` and split recordings are not supported yet.

`mcap doctor` and `mcap recover` cover structural checks and repair. Use them to fix a file; use this to decide whether to believe it.

## Development

```bash
pip install -e ".[dev]"
pytest -n auto
python bench/benchmark.py
```

The scan engine sits behind one function, `scan(path, plan) -> ScanFacts`. Detectors, diff and reports see only `ScanFacts`, so a compiled engine can replace the Python one without touching them.

Apache-2.0.
