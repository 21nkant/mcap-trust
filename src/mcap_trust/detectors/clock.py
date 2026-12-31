"""(f) Simulation running slower than real time."""

from __future__ import annotations

from ..config import Config
from ..facts import SEC, ClockFacts, ScanFacts
from ..results import FAIL, WARN, Check

INDEPENDENT = 60 * SEC  # --use-sim-time recordings trail the clock by latency only, never by this much


def rtf_windows(ref, sim, window: int) -> list[tuple[int, int, float]]:
    """(start, end, real-time factor) for each rolling window that does not cross a clock reset."""
    out, j, reset = [], 0, 0
    resets = [i for i in range(1, len(sim)) if sim[i] < sim[i - 1]] + [len(sim)]
    for i in range(len(ref)):
        while resets[reset] <= i:
            reset += 1
        j = max(j, i + 1)
        while j < len(ref) and ref[j] - ref[i] < window:
            j += 1
        if j < resets[reset] and ref[j] > ref[i]:
            out.append((ref[i], ref[j], (sim[j] - sim[i]) / (ref[j] - ref[i])))
    return out


def reference(c: ClockFacts, choice: str = "auto"):
    """Pick a time source known to be independent of the clock topic, or None.

    A few large differences prove nothing, since latency causes them too. The source counts as
    independent only if every single sample is far from the clock, as wall time is from sim time.
    """
    for name, times, span in (("log_time", c.log, c.log_offset), ("publish_time", c.pub, c.pub_offset)):
        if choice == name or (choice == "auto" and span and (span[0] >= INDEPENDENT or span[1] <= -INDEPENDENT)):
            return times, name
    return None


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    c = Check("CLOCK001", "Simulation keeps real time")
    required = cfg.clock_required
    names = [cfg.clock_topic] if cfg.clock_topic else sorted(
        n for n, t in facts.topics.items() if t.type == "rosgraph_msgs/Clock" and t.count)
    for name in names:
        _judge(facts, cfg, c, name, required)
    if not names:
        c.skip("no simulation clock (rosgraph_msgs/Clock) was recorded", required)
    return [c]


def _judge(facts: ScanFacts, cfg: Config, c: Check, topic: str, required: bool) -> None:
    k, t = facts.clocks.get(topic), facts.topics.get(topic)
    if t and t.undecodable:
        c.skip(t.undecodable, required)
        return
    if not k or not k.log:
        c.skip(f"{topic} is a {t.type or 'untyped'} topic, not rosgraph_msgs/Clock" if t and t.count and not k
               else f"no messages on {topic}", required)
        return
    severity = FAIL if required else WARN
    if k.backward:
        c.add(severity, f"clock jumps backwards {k.backward} time(s), by up to {k.max_backward_ns / SEC:.2f}s: simulator reset",
              topic=topic, start_ns=k.max_backward_at_ns, evidence={"jumps": k.backward, "max_jump_ns": k.max_backward_ns})
    ref = reference(k, cfg.clock_reference)
    if ref is None:
        c.skip(f"log_time may follow {topic} (recorded with --use-sim-time?), so there is no independent clock to measure "
               "slowdown against. If you know one is independent, set clock.reference", required)
        return
    times, name = ref
    if name == "log_time" and k.pause_ns > cfg.max_pause:
        c.add(severity, f"clock stands still for {k.pause_ns / SEC:.2f}s", topic=topic, start_ns=k.pause_start_ns,
              end_ns=k.pause_start_ns + k.pause_ns, evidence={"pause_ns": k.pause_ns, "threshold_ns": cfg.max_pause})
    wins = rtf_windows(times, k.sim, cfg.rtf_window)
    if not wins:
        c.skip(f"{topic} covers less than one {cfg.rtf_window / SEC:g}s window", required)
        return
    # A rolling reading exists at each window's end. Time how long the reading stays low,
    # rather than the span the windows touch, which would add a window length to every dip.
    best, run_ = None, None
    for _, now, rtf in wins:
        if rtf >= cfg.min_rtf:
            run_ = None
            continue
        run_ = (run_[0], min(run_[1], rtf)) if run_ else (now, rtf)
        if best is None or now - run_[0] > best[0]:
            best = (now - run_[0], run_[0], now, run_[1])
    if best and best[0] >= cfg.rtf_sustain:
        c.add(severity, f"simulation runs at {best[3]:.2f}x real time at worst, below {cfg.min_rtf:g}x for {best[0] / SEC:.0f}s "
              f"(measured against {name})", topic=topic, start_ns=best[1] if name == "log_time" else None,
              end_ns=best[2] if name == "log_time" else None,
              evidence={"min_rtf": round(best[3], 3), "threshold": cfg.min_rtf, "duration_ns": best[0], "reference": name})
