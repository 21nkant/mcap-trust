"""Streaming event detection and event-relative window metrics.

Samples pass through a bounded reorder buffer keyed on log_time, then drive one small
state machine per event. Pre-event data comes from a capped history per signal.
"""

from __future__ import annotations

import heapq
import math
from collections import deque

from .config import Config, EventRule, MetricRule
from .facts import SEC, Event, EventFacts, MetricValue

CLOCK_SIGNAL = -1
MAX_CANDIDATES = 10_000


def signal_key(topic: str, fld: str | None) -> str:
    return f"{topic}.{fld}" if fld else topic


def blockers(facts: EventFacts, cfg: Config) -> dict[str, str]:
    """Events whose presence, absence or timing cannot be relied on, with the reason."""
    rules = {e.name: e for e in cfg.events}
    out = {}
    for name in rules:
        cur = rules[name]
        while cur:
            why = facts.problems[0] if facts.problems else facts.unavailable.get(signal_key(cur.topic, cur.field))
            if why:
                out[name] = why
                break
            cur = rules.get(cur.after)
    return out


class _Detector:
    """Finds confirmed occurrences of one event.

    An event is confirmed late but dated back to when its condition began. So when event B
    waits for A, B may be over before A is confirmed. B's confirmed occurrences therefore
    stay in `candidates` for as long as A could still be dated at or before them. Order is
    decided by event time alone, never by the order of messages or of the config file.
    """

    __slots__ = ("rule", "parent", "start", "start_log", "fired", "seen_false", "armed_at", "count", "dependents", "candidates")

    def __init__(self, rule: EventRule):
        self.rule = rule
        self.start = self.start_log = self.armed_at = None
        self.fired = self.seen_false = False
        self.count = 0
        self.dependents: list[_Detector] = []
        self.parent: _Detector | None = None
        self.candidates: deque[tuple[int, int]] = deque()

    def horizon(self, now: int) -> int:
        """Earliest time at which this event could still turn out to have happened."""
        t = now if self.start is None or self.fired else min(now, self.start)
        return min(t, self.candidates[0][0]) if self.candidates else t

    def arm(self, t: int) -> tuple[int, int] | None:
        """The event this one waits for happened at `t`. Return an occurrence already confirmed since."""
        self.armed_at = t
        c = self.candidates
        while c and c[0][0] < t:
            c.popleft()
        if not c or (self.count and self.rule.trigger == "first_message"):
            return None
        self.armed_at = None
        return c.popleft()

    def _release(self, start: int, log: int, now: int) -> tuple[int, int] | None:
        """Fire a confirmed occurrence, or keep it until the event it waits for is settled."""
        if self.parent is None:
            return start, log
        if self.armed_at is not None and start >= self.armed_at:
            self.armed_at = None
            return start, log
        self.prune(now)
        if start >= self.parent.horizon(now):
            self.candidates.append((start, log))
        return None

    def prune(self, now: int) -> None:
        c, floor = self.candidates, self.parent.horizon(now)
        while c and c[0][0] < floor:
            c.popleft()

    def _condition(self, v: float) -> bool:
        r = self.rule
        slack = r.hysteresis if self.start is not None else 0.0
        if r.trigger == "above":
            return v > r.threshold - slack
        if r.trigger == "below":
            return v < r.threshold + slack
        if r.trigger == "abs_below":
            return abs(v) < r.threshold + slack
        if r.trigger == "rising_edge":
            return v != 0
        if r.trigger == "falling_edge":
            return v == 0
        return True  # first_message

    def update(self, t: int, log: int, v: float) -> tuple[int, int] | None:
        """Return (time, log_time) of the event if this sample confirms one."""
        r = self.rule
        if r.trigger == "first_message":
            return None if self.count else self._release(t, log, t)
        if not self._condition(v):
            self.start, self.fired, self.seen_false = None, False, True
            return None
        if self.start is None:
            self.start, self.start_log = t, log
            # An edge needs an observed "before"; a level that was already true is not one.
            self.fired = r.trigger in ("rising_edge", "falling_edge") and not self.seen_false
        if self.fired or t - self.start < r.sustain:
            return None
        self.fired = True
        return self._release(self.start, self.start_log, t)


class _Window:
    __slots__ = ("rule", "occurrence", "lo", "hi", "log", "n", "min", "max", "sum", "sq", "first", "last", "cut")

    def __init__(self, rule: MetricRule, ev: Event):
        self.rule, self.occurrence, self.log = rule, ev.occurrence, ev.log_ns
        self.lo, self.hi = ev.t_ns + rule.start, ev.t_ns + rule.end
        self.n, self.sum, self.sq = 0, 0.0, 0.0
        self.min, self.max = math.inf, -math.inf
        self.first = self.last = None
        self.cut = False

    def add(self, t: int, v: float) -> None:
        # Counting is half-open, or a 10 Hz topic would read 11 Hz over one second.
        if self.lo <= t < self.hi or (t == self.hi and self.rule.reduce not in ("count", "rate_hz")):
            if not self.n:
                self.first = v
            self.n += 1
            self.last = v
            self.sum += v
            self.sq += v * v
            self.min, self.max = min(self.min, v), max(self.max, v)

    def result(self, begin: int, end: int) -> MetricValue:
        r = self.rule
        reason = ""
        if self.hi > end:
            reason = f"recording ends {(self.hi - end) / SEC:.2f}s before the window does"
        elif self.lo < begin:
            reason = f"recording starts {(begin - self.lo) / SEC:.2f}s after the window does"
        elif self.cut:
            reason = "samples from before the event were no longer held when it was confirmed"
        elif not self.n and r.reduce not in ("count", "rate_hz"):
            reason = "no samples in the window"
        value = None
        if self.n:
            value = {
                "min": self.min, "max": self.max, "max_abs": max(abs(self.min), abs(self.max)),
                "mean": self.sum / self.n, "rms": math.sqrt(self.sq / self.n),
                "first": self.first, "last": self.last, "count": float(self.n),
                "rate_hz": self.n * SEC / (self.hi - self.lo),
            }[r.reduce]
        elif r.reduce in ("count", "rate_hz"):
            value = 0.0
        if value is not None and not math.isfinite(value):
            value, reason = None, reason or "value is not finite"
        return MetricValue(r.name, self.occurrence, value, self.n, not reason, reason, self.log)


class EventEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.facts = EventFacts()
        self.signals: list[tuple[str, str | None]] = []
        self.detectors = {e.name: _Detector(e) for e in cfg.events}
        for d in self.detectors.values():
            if d.rule.after:
                d.parent = self.detectors[d.rule.after]
                d.parent.dependents.append(d)
        self._events_by_signal: list[list[_Detector]] = []
        self._keep: list[int] = []
        for e in cfg.events:
            self._events_by_signal[self._signal(e.topic, e.field)].append(self.detectors[e.name])
        self._metrics: dict[str, list[tuple[int, MetricRule]]] = {}
        # How late an event can be confirmed: its own sustain plus that of every event it waits for.
        sustain = {}
        for e in cfg.events:
            d, total = self.detectors[e.name], 0
            while d:
                total += d.rule.sustain
                d = d.parent
            sustain[e.name] = total
        for m in cfg.metrics:
            s = self._signal(m.topic, m.field)
            self._metrics.setdefault(m.event, []).append((s, m))
            # Reach back to the window start even though the event is confirmed late.
            self._keep[s] = max(self._keep[s], max(0, -m.start) + sustain[m.event] + 2 * SEC)
        n = len(self.signals)
        self._history = [deque() for _ in range(n)]
        self._dropped_to = [None] * n
        self._open: list[list[_Window]] = [[] for _ in range(n)]
        self._heap: list = []
        self._seq = 0
        self._high = self._emitted = None
        self._sim = cfg.time_base == "sim"
        self._now = self._begin = None
        self._sim_reset = False
        self._dropped = [0] * n
        self._drop_reason = [""] * n

    def _signal(self, topic: str, fld: str | None) -> int:
        key = (topic, fld)
        if key not in self.signals:
            self.signals.append(key)
            self._events_by_signal.append([])
            self._keep.append(0)
        return self.signals.index(key)

    @property
    def active(self) -> bool:
        return bool(self.signals)

    @property
    def wants_clock(self) -> bool:
        return self._sim and self.active

    def advance(self, log: int) -> None:
        """Every message moves the watermark, so quiet signals still flush."""
        if self._high is None or log > self._high:
            self._high = log
            heap = self._heap
            mark = log - self.cfg.reorder_window
            while heap and heap[0][0] <= mark:
                self._emit(heapq.heappop(heap))

    def problem(self, text: str) -> None:
        """Something that makes every event unreliable."""
        if text not in self.facts.problems:
            self.facts.problems.append(text)

    def drop(self, signal: int, why: str) -> None:
        """Remember that evidence was lost, so that its absence is never read as "nothing happened"."""
        if not self._dropped[signal]:
            self._drop_reason[signal] = why
        self._dropped[signal] += 1

    def push(self, signal: int, log: int, value: float) -> None:
        if not math.isfinite(value):
            self.drop(signal, "the value is not a finite number")
            return
        if self._emitted is not None and log < self._emitted:
            if signal == CLOCK_SIGNAL:
                self.problem("clock messages arrived later than diff.reorder_window allows")
            else:
                self.drop(signal, "it arrived later than diff.reorder_window allows")
            return
        self._seq += 1
        heapq.heappush(self._heap, (log, self._seq, signal, value))
        if len(self._heap) > self.cfg.limits.max_signal_samples:
            self._emit(heapq.heappop(self._heap))

    def _emit(self, item) -> None:
        log, _, sig, v = item
        self._emitted = log
        if self._sim:
            if sig == CLOCK_SIGNAL:
                if self._now is not None and v < self._now:
                    self._sim_reset = True
                self._now = v
                if self._begin is None:
                    self._begin = v
                return
            if self._now is None:
                self.drop(sig, "it was recorded before the first clock message")
                return
            t = self._now
        else:
            t = log
        if self._keep[sig]:
            hist = self._history[sig]
            hist.append((t, v))
            floor = t - self._keep[sig]
            while hist[0][0] < floor:
                self._dropped_to[sig] = hist.popleft()[0]
            if len(hist) > self.cfg.limits.max_signal_samples:
                self._dropped_to[sig] = hist.popleft()[0]
        wins = self._open[sig]
        if wins:
            for w in wins:
                w.add(t, v)
            if wins[0].hi < t:
                self._close(sig, t)
        for d in self._events_by_signal[sig]:
            hit = d.update(t, log, v)
            if hit:
                self._fire(d, *hit)
            elif len(d.candidates) > MAX_CANDIDATES:
                d.candidates.popleft()
                self.problem(f"too many occurrences of {d.rule.name} while waiting for {d.rule.after}")

    def _close(self, sig: int, t: int) -> None:
        still = []
        for w in self._open[sig]:
            if w.hi < t:
                self.facts.metrics.append(w.result(self._start_of_run(), t))
            else:
                still.append(w)
        self._open[sig] = still

    def _start_of_run(self) -> int:
        return self._begin if self._begin is not None else 0

    def _fire(self, d: _Detector, t: int, log: int) -> None:
        if len(self.facts.events) >= self.cfg.limits.max_events:
            self.problem(f"more than {self.cfg.limits.max_events} events; raise limits.max_events or tighten the triggers")
            return
        d.count += 1
        ev = Event(d.rule.name, d.count, t, log)
        self.facts.events.append(ev)
        for sig, rule in self._metrics.get(ev.name, ()):
            w = _Window(rule, ev)
            dropped = self._dropped_to[sig]
            w.cut = dropped is not None and dropped >= w.lo
            for ht, hv in self._history[sig]:
                w.add(ht, hv)
            self._open[sig].append(w)
        for dep in d.dependents:
            hit = dep.arm(t)
            if hit:
                self._fire(dep, *hit)

    def begin(self, log: int) -> None:
        if not self._sim and (self._begin is None or log < self._begin):
            self._begin = log

    def finish(self, end_log: int | None) -> EventFacts:
        while self._heap:
            self._emit(heapq.heappop(self._heap))
        end = self._now if self._sim else end_log
        for wins in self._open:
            for w in wins:
                self.facts.metrics.append(w.result(self._start_of_run(), end))
        f = self.facts
        for (topic, fld), n, why in zip(self.signals, self._dropped, self._drop_reason, strict=True):
            if n > self.cfg.max_dropped_samples:
                f.unavailable.setdefault(signal_key(topic, fld), f"{n} sample(s) could not be used: {why}")
        if self._sim and self.active:
            if self._now is None:
                self.problem(f"diff.time_base is \"sim\" but the recording has no {self.cfg.clock_topic or 'clock'} messages")
            elif self._sim_reset:
                self.problem("the simulation clock jumped backwards, so event times are ambiguous")
        f.events.sort(key=lambda e: (e.t_ns, e.name))
        f.metrics.sort(key=lambda m: (m.metric, m.occurrence))
        return f
