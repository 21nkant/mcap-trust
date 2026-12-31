"""ScanFacts: everything a scan learns, with no judgement attached.

This is the engine boundary. `scan(path, plan) -> ScanFacts` is the only thing a
faster engine has to reimplement; detectors, diff and reports read nothing else.
"""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left
from dataclasses import dataclass, field

from .reader import IntegrityFacts, Limits

SEC = 1_000_000_000
MS = 1_000_000


class LogHist:
    """Histogram of non-negative integers with about 3% relative resolution and bounded size."""

    __slots__ = ("buckets", "n", "max")

    def __init__(self):
        self.buckets: dict[int, int] = {}
        self.n = 0
        self.max = 0

    def add(self, v: int) -> None:
        b = v.bit_length()
        k = v if b <= 6 else ((b - 5) << 5) + (v >> (b - 6))
        self.buckets[k] = self.buckets.get(k, 0) + 1
        self.n += 1
        if v > self.max:
            self.max = v

    @staticmethod
    def _low(k: int) -> int:
        if k < 64:
            return k
        shift = (k >> 5) - 2
        return (k - ((shift + 1) << 5)) << shift

    def quantile(self, q: float) -> int | None:
        """Lower edge of the bucket holding quantile q, so thresholds err towards not flagging."""
        if not self.n:
            return None
        rank, seen = max(1, math.ceil(q * self.n)), 0  # nearest rank: p95 of five values is the largest
        for k in sorted(self.buckets):
            seen += self.buckets[k]
            if seen >= rank:
                return self._low(k)
        return self.max


class Gaps:
    """The largest silences in a stream, corrected when late messages turn out to fill them.

    Files are not guaranteed to be in log_time order. A gap seen while reading is split when
    a message inside it shows up later, so only silence that really happened is reported.
    """

    __slots__ = ("top", "floor", "lost", "last_end")
    CAP = 64

    def __init__(self):
        self.top: list[tuple[int, int]] = []  # (length, start)
        self.floor = 0  # gaps this short or shorter are not kept
        self.lost = 0  # largest gap evicted
        self.last_end = 0

    def add(self, start: int, end: int) -> None:
        d = end - start
        if d <= self.floor:
            return
        self.top.append((d, start))
        if end > self.last_end:
            self.last_end = end
        if len(self.top) > self.CAP:
            small = min(self.top)
            self.top.remove(small)
            self.lost = max(self.lost, small[0])
            self.floor = min(self.top)[0]

    def fill(self, t: int) -> None:
        """A message at `t` arrived after newer ones."""
        if t >= self.last_end:
            return
        for i, (d, a) in enumerate(self.top):
            if a < t < a + d:
                del self.top[i]
                self.add(a, t)
                self.add(t, a + d)
                return

    @property
    def largest(self) -> tuple[int, int | None]:
        return max(self.top) if self.top else (0, None)

    @property
    def exact(self) -> bool:
        """False if so many gaps were filled that an evicted one might now be the largest."""
        return self.largest[0] >= self.lost


class Envelope:
    """Per-window minimum of (log_time - header.stamp).

    The minimum discards queueing jitter and keeps clock offset plus fixed latency.
    When full, neighbouring windows merge, so memory is constant for any duration.
    """

    __slots__ = ("window", "index", "low", "cap")

    def __init__(self, window: int = SEC, cap: int = 1024):
        self.window, self.cap = window, cap
        self.index, self.low = array("q"), array("q")

    def add(self, t: int, v: int) -> None:
        i = t // self.window
        idx = self.index
        if idx and i <= idx[-1]:  # same window, or a message written late: find where it belongs
            at = len(idx) - 1 if i == idx[-1] else bisect_left(idx, i)
            if idx[at] == i:
                if v < self.low[at]:
                    self.low[at] = v
                return
            idx.insert(at, i)
            self.low.insert(at, v)
        else:
            idx.append(i)
            self.low.append(v)
        if len(self.index) > self.cap:
            self.rebin(self.window * 2)

    def rebin(self, window: int) -> None:
        self.index, self.low = _rebin(self.index, self.low, window // self.window)
        self.window = window

    def points(self, window: int | None = None) -> list[tuple[int, int]]:
        idx, low = self.index, self.low
        if window and window != self.window:
            idx, low = _rebin(idx, low, window // self.window)
        return list(zip(idx, low, strict=True))


def _rebin(index: array, low: array, k: int) -> tuple[array, array]:
    oi, ol = array("q"), array("q")
    for i, v in zip(index, low, strict=True):
        i //= k
        if oi and oi[-1] == i:
            ol[-1] = min(ol[-1], v)
        else:
            oi.append(i)
            ol.append(v)
    return oi, ol


@dataclass(slots=True)
class FrozenRun:
    """Consecutive messages carrying identical measurement content."""

    count: int
    start_ns: int
    end_ns: int
    moving: bool | None  # odometry during the run: moving, stationary, or no odometry

    @property
    def span_ns(self) -> int:
        return self.end_ns - self.start_ns


@dataclass(slots=True)
class StampFacts:
    count: int = 0
    unset: int = 0
    envelope: Envelope = field(default_factory=Envelope)
    min_offset_ns: int | None = None
    min_offset_at_ns: int | None = None
    future: int = 0
    backward: int = 0
    max_backward_ns: int = 0
    max_backward_at_ns: int | None = None


@dataclass(slots=True)
class TopicFacts:
    topic: str
    type: str = ""
    encoding: str = ""
    schema_encoding: str = ""
    latched: bool = False
    count: int = 0
    bytes: int = 0
    first_log_ns: int | None = None
    last_log_ns: int | None = None
    intervals: LogHist = field(default_factory=LogHist)
    gaps: Gaps = field(default_factory=Gaps)
    out_of_order: int = 0
    decode_errors: int = 0
    decode_error: str | None = None
    conflict: str = ""  # channels on this topic disagree about its type
    other_types: set = field(default_factory=set)
    # Longest run that met this topic's stale policy, by what odometry said: True, False or None.
    frozen: dict = field(default_factory=dict)
    frozen_runs: int = 0
    fingerprinted: bool = False
    stamps: StampFacts | None = None

    @property
    def undecodable(self) -> str:
        """Why the content of this topic was not looked at, or ""."""
        if self.count and self.conflict:
            return self.conflict
        if self.count and self.encoding != "cdr":
            return f"{self.topic} is {self.encoding or 'unknown'}-encoded; only ROS 2 cdr is decoded"
        if self.count and self.decode_errors == self.count:
            return f"{self.topic} could not be decoded: {self.decode_error}"
        return ""

    @property
    def max_gap_ns(self) -> int:
        return self.gaps.largest[0]

    @property
    def max_gap_start_ns(self) -> int | None:
        return self.gaps.largest[1]

    @property
    def span_ns(self) -> int:
        return (self.last_log_ns - self.first_log_ns) if self.count else 0

    @property
    def rate_hz(self) -> float | None:
        return (self.count - 1) * SEC / self.span_ns if self.count > 1 and self.span_ns else None

    @property
    def periodic(self) -> bool:
        """Steady enough that silence means something."""
        if self.latched or self.count < 20:
            return False
        p50, p95 = self.intervals.quantile(0.5), self.intervals.quantile(0.95)
        return bool(p50) and p95 <= 4 * p50


@dataclass(slots=True)
class TfLagFacts:
    """How well one dynamic transform covers one scan topic."""

    scan_topic: str
    tf_topic: str | None
    parent: str
    child: str
    rule: int | None  # index into Config.tf, or None if discovered
    lookahead_ns: int
    max_bracket_ns: int
    scans: int = 0
    covered: int = 0
    before_first: int = 0  # no transform at or before the scan
    expired: int = 0  # nothing newer arrived within the lookahead
    wide: int = 0  # the surrounding transforms are too far apart to interpolate
    insufficient: int = 0  # the recording ended before the lookahead did
    overflow: int = 0  # evidence dropped by our own caps
    transforms: int = 0
    first_uncovered_ns: int | None = None
    lag: LogHist = field(default_factory=LogHist)
    delay: LogHist = field(default_factory=LogHist)
    worst_lag_at_ns: int | None = None

    @property
    def uncovered(self) -> int:
        return self.before_first + self.expired + self.wide


@dataclass(slots=True)
class TfTopicFacts:
    """Transforms seen on one topic. Never merged across topics: robots may share frame names."""

    static: bool
    messages: int = 0
    edges: set = field(default_factory=set)  # (parent, child)
    parents: dict = field(default_factory=dict)  # child -> parent


@dataclass(slots=True)
class ClockFacts:
    count: int = 0
    log: array = field(default_factory=lambda: array("q"))
    pub: array = field(default_factory=lambda: array("q"))
    sim: array = field(default_factory=lambda: array("q"))
    window_ns: int = SEC
    log_offset: tuple[int, int] | None = None  # smallest and largest log_time - clock
    pub_offset: tuple[int, int] | None = None
    out_of_order: int = 0
    backward: int = 0
    max_backward_ns: int = 0
    max_backward_at_ns: int | None = None
    pause_ns: int = 0
    pause_start_ns: int | None = None


@dataclass(slots=True)
class Event:
    name: str
    occurrence: int
    t_ns: int  # diff time base
    log_ns: int


@dataclass(slots=True)
class MetricValue:
    metric: str
    occurrence: int
    value: float | None
    samples: int
    complete: bool
    reason: str = ""
    log_ns: int | None = None


@dataclass(slots=True)
class EventFacts:
    events: list[Event] = field(default_factory=list)
    metrics: list[MetricValue] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # reasons no event can be relied on
    unavailable: dict[str, str] = field(default_factory=dict)  # "topic.field" -> why it cannot be relied on


@dataclass(slots=True)
class ScanFacts:
    path: str
    integrity: IntegrityFacts
    limits: Limits
    topics: dict[str, TopicFacts] = field(default_factory=dict)
    messages: int = 0
    orphan_messages: int = 0
    headers: int = 0
    start_ns: int | None = None
    end_ns: int | None = None
    stalls: Gaps = field(default_factory=Gaps)
    definition_errors: list[tuple[str, str]] = field(default_factory=list)  # (kind, message)
    definition_errors_total: int = 0
    tf_topics: dict[str, TfTopicFacts] = field(default_factory=dict)
    tf_lags: list[TfLagFacts] = field(default_factory=list)
    tf_unresolved: dict[str, str] = field(default_factory=dict)  # scan topic -> why no transform was picked
    clocks: dict[str, ClockFacts] = field(default_factory=dict)
    events: EventFacts = field(default_factory=EventFacts)

    @property
    def duration_ns(self) -> int:
        return self.end_ns - self.start_ns if self.start_ns is not None else 0

    @property
    def damaged(self) -> bool:
        return self.integrity.structure != "valid" or any(c.corrupt for c in self.integrity.crc.values())

    @property
    def partial(self) -> bool:
        """Data was skipped because of our caps, so absence proves nothing."""
        return self.integrity.limits_total > 0

    @property
    def definitions_lost(self) -> bool:
        """Schema or channel records may be among the data that was skipped or damaged."""
        return bool(self.integrity.skipped_records or self.integrity.chunks_lost)
