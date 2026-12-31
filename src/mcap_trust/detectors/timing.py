"""(e) Clock offset, drift, steps, skew, TF lag, backward and future stamps."""

from __future__ import annotations

from statistics import median

from ..cdr import HEADER_TYPES
from ..config import DEFAULT_FUTURE, Config
from ..facts import MS, SEC, ScanFacts, StampFacts, TopicFacts
from ..results import FAIL, WARN, Check

DOMAIN_LIMIT = 86_400 * SEC  # further apart than this, stamps and log_time are different clocks
DEFAULT_STEP = 100 * MS
DEFAULT_BACKWARD = 50 * MS
DEFAULT_DRIFT_PPM = 200.0
MIN_DRIFT = 20 * MS
DEFAULT_TF_LAG = 100 * MS


def _ms(ns: float) -> str:
    return f"{ns / MS:.1f}ms"


def _foreign(s: StampFacts) -> bool:
    return abs(s.min_offset_ns) > DOMAIN_LIMIT


def _step(pts: list[tuple[int, int]]) -> tuple[int, int]:
    """Largest persistent change in level: three windows before against three after."""
    best, at = 0, 0
    v = [p[1] for p in pts]
    for i in range(3, len(v) - 2):
        d = sorted(v[i : i + 3])[1] - sorted(v[i - 3 : i])[1]
        if abs(d) > abs(best):
            best, at = d, pts[i][0]
    return best, at


def _drift(pts: list[tuple[int, int]], window: int) -> tuple[float, float, float]:
    """Return (ppm, total drift ns, residual standard deviation ns) of a linear fit."""
    x0, y0 = pts[0]
    xs = [(p[0] - x0) * window for p in pts]
    ys = [p[1] - y0 for p in pts]
    n = len(pts)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    k = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    res = (sum((y - my - k * (x - mx)) ** 2 for x, y in zip(xs, ys, strict=True)) / n) ** 0.5
    return k * 1e6, k * xs[-1], res


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    return [_skew(facts, cfg), _tf(facts, cfg), *_monotonic(facts, cfg)]


def _is_sensor(t: TopicFacts) -> bool:
    """Known sensor types, plus any other steady stream whose type starts with a std_msgs/Header."""
    return t.stamps is not None and not t.undecodable and (t.type in HEADER_TYPES or t.periodic)


def _stamped(facts: ScanFacts):
    for t in facts.topics.values():
        if _is_sensor(t) and t.stamps.count:
            yield t, t.stamps


def _skew(facts: ScanFacts, cfg: Config) -> Check:
    c = Check("TIME001", "Sensor clocks agree and stay steady")
    judged, foreign = 0, []
    declared = cfg.max_step is not None or cfg.max_drift_ppm is not None
    for t, s in _stamped(facts):
        if _foreign(s):
            foreign.append(t.topic)
            continue
        pts = s.envelope.points()
        if len(pts) < 6:
            continue
        judged += 1
        w = s.envelope.window
        limit = cfg.max_step if cfg.max_step is not None else DEFAULT_STEP
        step, at = _step(pts)
        if abs(step) > limit:
            c.add(FAIL if cfg.max_step is not None else WARN,
                  f"offset between log_time and header.stamp jumps by {_ms(step)} (limit {_ms(limit)}): clock step or latency shift",
                  topic=t.topic, start_ns=at * w, evidence={"step_ns": step, "threshold_ns": limit})
            continue  # a step would also masquerade as drift
        ppm, total, noise = _drift(pts, w)
        max_ppm = cfg.max_drift_ppm if cfg.max_drift_ppm is not None else DEFAULT_DRIFT_PPM
        span = (pts[-1][0] - pts[0][0]) * w
        if span >= 30 * SEC and abs(ppm) > max_ppm and abs(total) > max(MIN_DRIFT, 4 * noise):
            c.add(FAIL if cfg.max_drift_ppm is not None else WARN,
                  f"header.stamp drifts {ppm:+.0f} ppm against log_time ({_ms(total)} over {span / SEC:.0f}s): "
                  "clock drift or steadily growing latency", topic=t.topic, start_ns=pts[0][0] * w, end_ns=pts[-1][0] * w,
                  evidence={"drift_ppm": round(ppm, 1), "total_ns": round(total), "threshold_ppm": max_ppm})
    if foreign:
        c.skip(f"header.stamp and log_time are in different clock domains on {', '.join(foreign[:5])}", declared)
    elif not judged:
        c.skip("no sensor with at least 6s of header stamps", declared)
    for p in cfg.pairs:
        _pair(facts, c, p)
    return c


def _pair(facts: ScanFacts, c: Check, p) -> None:
    sides = []
    for name in (p.a, p.b):
        t = facts.topics.get(name)
        if t is None or not t.stamps or not t.stamps.count or t.undecodable:
            c.skip(f"pair {p.a} / {p.b}: {name} has no usable header stamps", True)
            return
        sides.append(t.stamps.envelope)
    w = max(e.window for e in sides)
    a, b = (dict(e.points(w)) for e in sides)
    shared = sorted(a.keys() & b.keys())
    if len(shared) < 3:
        c.skip(f"pair {p.a} / {p.b}: fewer than three shared time windows", True)
        return
    diffs = [a[i] - b[i] for i in shared]
    # The best of any three neighbouring windows, so one latency spike does not count as skew.
    best, at = 0, shared[0]
    for i in range(len(diffs) - 2):
        three = diffs[i : i + 3]
        low = min(three, key=abs)
        if abs(low) > abs(best) and (min(three) > 0 or max(three) < 0):
            best, at = low, shared[i]
    if abs(best) > p.max_skew:
        c.add(FAIL, f"stamps of {p.a} and {p.b} disagree by {_ms(abs(best))} (limit {_ms(p.max_skew)}; median "
              f"{_ms(abs(median(diffs)))}). Includes any constant latency difference", topic=p.a, start_ns=at * w,
              evidence={"other_topic": p.b, "skew_ns": best, "threshold_ns": p.max_skew})


def _tf(facts: ScanFacts, cfg: Config) -> Check:
    c = Check("TIME002", "Transforms keep up with scans")
    if not facts.tf_lags and not facts.tf_unresolved:
        return c.skip("no timing.tf rule, and no scan topics to check by default")
    for topic, why in sorted(facts.tf_unresolved.items()):
        c.skip(f"{topic}: {why}")
    for f in facts.tf_lags:
        rule = cfg.tf[f.rule] if f.rule is not None else None
        edge = f"{f.parent} -> {f.child}"
        t = facts.topics.get(f.scan_topic)
        if t and t.undecodable:
            c.skip(t.undecodable, bool(rule))
            continue
        if not f.transforms:
            c.skip(f"{f.scan_topic}: {edge} was never recorded on {f.tf_topic or 'a TF topic in its namespace'}", bool(rule))
            continue
        decided = f.scans - f.insufficient - f.overflow
        if decided < 5:
            c.skip(f"{f.scan_topic} against {edge}: only {decided} scans could be compared"
                   + (f"; the recording ends within the lookahead of {f.insufficient} others" if f.insufficient else ""), bool(rule))
            continue
        lag, delay = f.lag.quantile(0.95), f.delay.quantile(0.95)
        limit = rule.max_lag if rule else DEFAULT_TF_LAG
        sev = FAIL if rule else WARN
        ev = {"edge": edge, "tf_topic": f.tf_topic, "timestamp_lag_p95_ns": lag, "timestamp_lag_max_ns": f.lag.max,
              "arrival_delay_p95_ns": delay, "arrival_delay_max_ns": f.delay.max, "scans": f.scans, "covered": f.covered,
              "before_first": f.before_first, "expired": f.expired, "too_far_apart": f.wide,
              "undecided_at_end": f.insufficient, "threshold_ns": limit}
        if lag is not None and lag > limit:
            c.add(sev, f"newest {edge} is {_ms(lag)} older than the scan at p95 (limit {_ms(limit)}); "
                  f"arrival delay p95 {_ms(delay or 0)}", topic=f.scan_topic, start_ns=f.worst_lag_at_ns, evidence=ev)
        elif f.uncovered > max(1, 0.05 * decided):
            parts = [(f.before_first, "come before the first transform"),
                     (f.expired, f"got no newer transform within {f.lookahead_ns / SEC:g}s"),
                     (f.wide, f"fall between transforms more than {f.max_bracket_ns / SEC:g}s apart")]
            c.add(sev, f"{f.uncovered} of {decided} scans have no usable {edge}: "
                  + ", ".join(f"{n} {why}" for n, why in parts if n),
                  topic=f.scan_topic, start_ns=f.first_uncovered_ns, evidence=ev)
        elif rule and rule.max_arrival_delay is not None and delay is not None and delay > rule.max_arrival_delay:
            c.add(sev, f"covering {edge} arrives {_ms(delay)} after the scan at p95 (limit {_ms(rule.max_arrival_delay)})",
                  topic=f.scan_topic, start_ns=f.worst_lag_at_ns, evidence=ev)
    return c


def _monotonic(facts: ScanFacts, cfg: Config) -> list[Check]:
    back = Check("TIME003", "Sensor stamps never run backwards")
    future = Check("TIME004", "Sensor stamps are not in the future")
    judged, foreign, unset = 0, [], []
    for t in facts.topics.values():
        if _is_sensor(t) and t.stamps.unset and not t.stamps.count:
            unset.append(t.topic)
    for t, s in _stamped(facts):
        judged += 1
        limit = cfg.max_backward if cfg.max_backward is not None else DEFAULT_BACKWARD
        if s.max_backward_ns > limit:
            back.add(FAIL if cfg.max_backward is not None else WARN,
                     f"header.stamp goes backwards {s.backward} time(s), by up to {_ms(s.max_backward_ns)}",
                     topic=t.topic, start_ns=s.max_backward_at_ns,
                     evidence={"jumps": s.backward, "max_jump_ns": s.max_backward_ns, "threshold_ns": limit})
        if _foreign(s):
            foreign.append(t.topic)
            continue
        limit = cfg.max_future if cfg.max_future is not None else DEFAULT_FUTURE
        if s.min_offset_ns < -limit:
            future.add(FAIL if cfg.max_future is not None else WARN,
                       f"header.stamp is up to {_ms(-s.min_offset_ns)} later than the time it was recorded "
                       f"({s.future} messages): the sensor and recorder clocks disagree", topic=t.topic,
                       start_ns=s.min_offset_at_ns,
                       evidence={"max_future_ns": -s.min_offset_ns, "messages": s.future, "threshold_ns": limit})
    if unset:
        back.skip(f"header.stamp is never set on {', '.join(unset[:5])}", cfg.max_backward is not None)
        future.skip(f"header.stamp is never set on {', '.join(unset[:5])}", cfg.max_future is not None)
    elif not judged:
        back.skip("no known sensor types with header stamps", cfg.max_backward is not None)
        future.skip("no known sensor types with header stamps", cfg.max_future is not None)
    if foreign:
        future.skip(f"different clock domains on {', '.join(foreign[:5])}", cfg.max_future is not None)
    return [back, future]
