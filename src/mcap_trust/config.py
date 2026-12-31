"""Strict trust.toml parsing. Unknown keys and bare-number durations are errors."""

from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal

from .facts import MS, SEC
from .reader import Limits

UNITS = {"ns": 1, "us": 1_000, "ms": MS, "s": SEC, "m": 60 * SEC, "h": 3600 * SEC}
MAX_DURATION = 100 * 365 * 86_400 * SEC
MAX_CONFIG_BYTES = 4 << 20
DEFAULT_STALE_AFTER = 2 * SEC
DEFAULT_FUTURE = 20 * MS
SIZES = {"KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30, "B": 1}
TRIGGERS = ("rising_edge", "falling_edge", "above", "below", "abs_below", "first_message")
REDUCERS = ("min", "max", "max_abs", "mean", "rms", "first", "last", "count", "rate_hz")
_NAME = re.compile(r"^[A-Za-z][\w-]{0,63}$")


class ConfigError(ValueError):
    """The configuration is wrong; the CLI maps this to exit code 2."""


def parse_duration(v, where: str, signed: bool = False) -> int:
    m = re.fullmatch(r"(-?)(\d+(?:\.\d+)?)(ns|us|ms|s|m|h)", v) if isinstance(v, str) else None
    if not m or (m.group(1) and not signed):
        raise ConfigError(f"{where}: expected a duration such as \"200ms\" or \"1.5s\", got {v!r}")
    exact = Decimal(m.group(2)) * UNITS[m.group(3)] if len(v) <= 40 else Decimal("Infinity")
    if exact > MAX_DURATION:
        raise ConfigError(f"{where}: {v!r} is too long")
    if exact != int(exact):
        raise ConfigError(f"{where}: {v!r} is not a whole number of nanoseconds")
    return int(exact) * (-1 if m.group(1) else 1)


@dataclass(slots=True)
class TopicRule:
    required: bool = False
    type: str | None = None
    min_hz: float | None = None
    max_gap: int | None = None
    max_tail_gap: int | None = None
    stale: str | None = None
    stale_after: int | None = None
    stale_min_samples: int = 10
    required_edges: list[tuple[str, str]] = field(default_factory=list)
    role: str | None = None  # "tf" or "tf_static", when name and QoS do not say
    motion_source: str | None = None  # odometry topic that says whether this sensor moves


@dataclass(slots=True)
class SensorPair:
    a: str
    b: str
    max_skew: int


@dataclass(slots=True)
class TfRule:
    scan: str
    parent: str
    child: str
    max_lag: int
    max_arrival_delay: int | None
    lookahead: int
    max_bracket: int
    tf_topic: str | None


@dataclass(slots=True)
class EventRule:
    name: str
    topic: str
    field: str | None
    trigger: str
    threshold: float
    hysteresis: float
    sustain: int
    after: str | None
    ignore_extra: bool


@dataclass(slots=True)
class Tolerance:
    abs: float
    rel: float
    direction: str


@dataclass(slots=True)
class MetricRule:
    name: str
    topic: str
    field: str | None
    reduce: str
    event: str
    start: int
    end: int
    tolerance: Tolerance


@dataclass(slots=True)
class DurationRule:
    name: str
    start: str
    end: str
    tolerance: Tolerance


@dataclass(slots=True)
class Config:
    raw: dict = field(default_factory=dict)
    # recording
    min_duration: int | None = None
    max_stall: int | None = None
    end_event: str | None = None
    require_index: bool = False
    require_crc: bool = False
    limits: Limits = field(default_factory=Limits)
    topics: dict[str, TopicRule] = field(default_factory=dict)
    # timing
    max_future: int | None = None
    max_backward: int | None = None
    max_step: int | None = None
    max_drift_ppm: float | None = None
    pairs: list[SensorPair] = field(default_factory=list)
    tf: list[TfRule] = field(default_factory=list)
    # clock
    clock_required: bool = False
    min_rtf: float = 0.90
    rtf_sustain: int = 10 * SEC
    rtf_window: int = 5 * SEC
    max_pause: int = SEC
    clock_topic: str | None = None
    clock_reference: str = "auto"
    # motion evidence for the frozen-sensor check
    min_linear: float = 0.05
    min_angular: float = 0.05
    # diff
    time_base: str = "log"
    reorder_window: int = SEC
    order_tolerance: int = 50 * MS
    max_dropped_samples: int = 0
    events: list[EventRule] = field(default_factory=list)
    metrics: list[MetricRule] = field(default_factory=list)
    durations: list[DurationRule] = field(default_factory=list)

    @property
    def fingerprint(self) -> str:
        return _digest(self.raw)

    @property
    def definition_fingerprint(self) -> str:
        """Covers what is measured (events, windows, time base), not the tolerances."""
        return _digest({
            "semantics": 2,
            "time_base": self.time_base,
            "clock": self.clock_topic if self.time_base == "sim" else None,
            "max_dropped_samples": self.max_dropped_samples,
            "reorder_window": self.reorder_window,
            "events": [[e.name, e.topic, e.field, e.trigger, e.threshold, e.hysteresis, e.sustain, e.after]
                       for e in self.events],
            "metrics": [[m.name, m.topic, m.field, m.reduce, m.event, m.start, m.end] for m in self.metrics],
        })

    @property
    def contract_fingerprint(self) -> str:
        """Covers what makes a recording acceptable: everything except events, budgets and diff settings."""
        return _digest({k: v for k, v in self.raw.items() if k not in ("events", "metrics", "durations", "diff") and v != {}})

    def stale_policy(self, topic: str) -> tuple[int, int]:
        """(minimum duration, minimum identical samples) for a run to count as frozen."""
        rule = self.topics.get(topic)
        if rule is None:
            return DEFAULT_STALE_AFTER, TopicRule().stale_min_samples
        return rule.stale_after or DEFAULT_STALE_AFTER, rule.stale_min_samples


def _digest(obj) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


class _Table:
    """Typed access to a TOML table that remembers which keys were never read."""

    def __init__(self, data, where: str):
        if not isinstance(data, dict):
            raise ConfigError(f"{where}: expected a table")
        self.data, self.where, self.left = data, where, set(data)

    def _get(self, key: str, default, required: bool):
        self.left.discard(key)
        if key not in self.data:
            if required:
                raise ConfigError(f"{self.where}: missing required key {key!r}")
            return default, False
        return self.data[key], True

    def _typed(self, key, default, required, ok, what):
        v, found = self._get(key, default, required)
        if found and not ok(v):
            raise ConfigError(f"{self.where}.{key}: expected {what}, got {v!r}")
        return v

    def str(self, key, default=None, required=False, choices=None):
        v = self._typed(key, default, required, lambda x: isinstance(x, str) and x != "", "a non-empty string")
        if v is not None and choices and v not in choices:
            raise ConfigError(f"{self.where}.{key}: expected one of {', '.join(choices)}, got {v!r}")
        return v

    def bool(self, key, default=False):
        return self._typed(key, default, False, lambda x: isinstance(x, bool), "true or false")

    def num(self, key, default=None, required=False, low=None, integer=False):
        kinds = (int,) if integer else (int, float)
        v = self._typed(key, default, required,
                        lambda x: isinstance(x, kinds) and not isinstance(x, bool) and math.isfinite(x), "a number")
        if v is not None and low is not None and v < low:
            raise ConfigError(f"{self.where}.{key}: must be at least {low}, got {v}")
        return v

    def dur(self, key, default=None, required=False, signed=False):
        v, found = self._get(key, default, required)
        return parse_duration(v, f"{self.where}.{key}", signed) if found else v

    def size(self, key, default):
        v, found = self._get(key, default, False)
        if not found:
            return v
        m = re.fullmatch(r"(\d+)(KiB|MiB|GiB|B)", v) if isinstance(v, str) else None
        if not m or int(m.group(1)) == 0:
            raise ConfigError(f"{self.where}.{key}: expected a size such as \"256MiB\", got {v!r}")
        return int(m.group(1)) * SIZES[m.group(2)]

    def table(self, key, required=False):
        v, _ = self._get(key, {}, required)
        return _Table(v, f"{self.where}.{key}" if self.where != "config" else key)

    def tables(self, key):
        v, _ = self._get(key, [], False)
        if not isinstance(v, list):
            raise ConfigError(f"{self.where}.{key}: expected an array of tables ([[{key}]])")
        return [_Table(x, f"{key}[{i}]") for i, x in enumerate(v)]

    def pair(self, key):
        v, _ = self._get(key, None, True)
        return _pair(v, f"{self.where}.{key}")

    def done(self):
        if self.left:
            raise ConfigError(f"{self.where}: unknown key(s): {', '.join(sorted(map(repr, self.left)))}")


def _pair(v, where: str) -> tuple[str, str]:
    if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) and x for x in v) and v[0] != v[1]):
        raise ConfigError(f"{where}: expected two different names, got {v!r}")
    return v[0], v[1]


def _tolerance(t: _Table, duration: bool) -> Tolerance:
    tol = t.table("tolerance", required=True)
    a = tol.dur("abs", required=True) if duration else tol.num("abs", required=True, low=0)
    out = Tolerance(a, tol.num("rel", required=True, low=0),
                    tol.str("direction", "both", choices=("both", "increase", "decrease")))
    tol.done()
    return out


def load_config(path: str) -> Config:
    with open(path, "rb") as f:
        data = f.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{path}: larger than {MAX_CONFIG_BYTES >> 20} MiB; this is not a config file")
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from None
    return build_config(raw)


def build_config(raw: dict) -> Config:
    try:
        json.dumps(raw)
    except TypeError:
        raise ConfigError("config: TOML dates and times are not used here; write durations as strings") from None
    root = _Table(raw, "config")
    if root.num("version", required=True, integer=True) != 1:
        raise ConfigError("version: only version 1 is supported")
    c = Config(raw=raw)

    t = root.table("recording")
    c.min_duration, c.max_stall = t.dur("min_duration"), t.dur("max_stall")
    c.end_event = t.str("end_event")
    c.require_index, c.require_crc = t.bool("require_index"), t.bool("require_crc")
    t.done()

    t, d = root.table("limits"), Limits()
    c.limits = Limits(
        **{k: t.size(k, getattr(d, k)) for k in
           ("max_compressed_chunk", "max_decompressed_chunk", "max_record", "max_schema_bytes")},
        **{k: t.num(k, getattr(d, k), low=1, integer=True) for k in
           ("max_tf_edges", "max_events", "max_signal_samples")},
    )
    t.done()

    topics = root.table("topics")
    for name in list(topics.data):
        t = topics.table(name)
        t.where = f"topics.{name!r}"
        rule = TopicRule(
            required=t.bool("required"), type=t.str("type"), min_hz=t.num("min_hz"),
            max_gap=t.dur("max_gap"), max_tail_gap=t.dur("max_tail_gap"),
            stale=t.str("stale", choices=("off", "warn", "error")), stale_after=t.dur("stale_after"),
            stale_min_samples=t.num("stale_min_samples", 10, low=2, integer=True),
            role=t.str("role", choices=("tf", "tf_static")), motion_source=t.str("motion_source"),
        )
        if rule.stale == "off" and (rule.stale_after is not None or "stale_min_samples" in t.data):
            raise ConfigError(f"{t.where}: stale = \"off\" contradicts stale_after and stale_min_samples")
        if rule.stale_after == 0:
            raise ConfigError(f"{t.where}.stale_after: must be longer than zero")
        if rule.min_hz is not None and rule.min_hz <= 0:
            raise ConfigError(f"{t.where}.min_hz: must be positive")
        edges = t._typed("required_edges", [], False, lambda x: isinstance(x, list), "a list of [parent, child] pairs")
        if edges:
            if rule.role == "tf":
                raise ConfigError(f"{t.where}.required_edges: lists static transforms, but role is \"tf\"")
            rule.role = "tf_static"
        rule.required_edges = [_pair(e, f"{t.where}.required_edges") for e in edges]
        t.done()
        c.topics[name] = rule
    topics.done()

    t = root.table("timing")
    c.max_future, c.max_backward, c.max_step = t.dur("max_future"), t.dur("max_backward"), t.dur("max_step")
    c.max_drift_ppm = t.num("max_drift_ppm", low=0)
    for p in t.tables("sensor_pairs"):
        a, b = p.pair("topics")
        c.pairs.append(SensorPair(a, b, p.dur("max_skew", required=True)))
        p.done()
    for p in t.tables("tf"):
        parent, child = p.pair("edge")
        c.tf.append(TfRule(p.str("scan", required=True), parent.lstrip("/"), child.lstrip("/"),
                           p.dur("max_lag", required=True), p.dur("max_arrival_delay"), p.dur("lookahead", SEC),
                           p.dur("max_bracket", SEC), p.str("tf_topic")))
        p.done()
    t.done()

    t = root.table("clock")
    c.clock_required = "clock" in raw
    c.min_rtf = t.num("min_rtf", 0.90, low=0)
    c.rtf_sustain, c.rtf_window = t.dur("sustain", 10 * SEC), t.dur("window", 5 * SEC)
    c.max_pause = t.dur("max_pause", SEC)
    c.clock_topic = t.str("topic")
    c.clock_reference = t.str("reference", "auto", choices=("auto", "log_time", "publish_time"))
    if c.rtf_window < SEC:
        raise ConfigError("clock.window: must be at least 1s")
    t.done()

    t = root.table("motion")
    c.min_linear, c.min_angular = (float(t.num(k, 0.05, low=0)) for k in ("min_linear", "min_angular"))
    t.done()

    t = root.table("diff")
    c.time_base = t.str("time_base", "log", choices=("log", "sim"))
    c.reorder_window, c.order_tolerance = t.dur("reorder_window", SEC), t.dur("order_tolerance", 50 * MS)
    c.max_dropped_samples = t.num("max_dropped_samples", 0, low=0, integer=True)
    t.done()

    events = root.table("events")
    for name in list(events.data):
        if not _NAME.match(name):
            raise ConfigError(f"events: invalid event name {name!r}")
        t = events.table(name)
        trig = t.str("trigger", required=True, choices=TRIGGERS)
        level = trig in ("above", "below", "abs_below")
        fld = t.str("field", required=trig != "first_message")
        if trig == "first_message" and fld:
            raise ConfigError(f"events.{name}: first_message does not take a field")
        if not level and ("threshold" in t.data or "hysteresis" in t.data):
            raise ConfigError(f"events.{name}: {trig} does not take a threshold or hysteresis")
        c.events.append(EventRule(
            name, t.str("topic", required=True), fld, trig,
            float(t.num("threshold", 0.0, required=level)), float(t.num("hysteresis", 0.0, low=0)),
            t.dur("sustain", 0), t.str("after"), t.bool("ignore_extra")))
        if trig == "first_message" and c.events[-1].sustain:
            raise ConfigError(f"events.{name}: first_message does not take sustain")
        t.done()
    events.done()
    by_name = {e.name: e for e in c.events}

    def known(ref: str | None, where: str) -> None:
        if ref is not None and ref not in by_name:
            raise ConfigError(f"{where}: unknown event {ref!r}")

    for e in c.events:
        known(e.after, f"events.{e.name}.after")
        seen, cur = set(), e
        while cur.after:
            if cur.name in seen:
                raise ConfigError(f"events.{e.name}.after: circular dependency")
            seen.add(cur.name)
            cur = by_name[cur.after]
    known(c.end_event, "recording.end_event")

    names = set()

    def unique(t: _Table) -> str:
        n = t.str("name", required=True)
        if not _NAME.match(n) or n in names:
            raise ConfigError(f"{t.where}.name: {n!r} is invalid or already used")
        names.add(n)
        return n

    for t in root.tables("metrics"):
        w = t.table("window", required=True)
        red = t.str("reduce", required=True, choices=REDUCERS)
        m = MetricRule(unique(t), t.str("topic", required=True),
                       t.str("field", required=red not in ("count", "rate_hz")), red,
                       w.str("event", required=True), w.dur("from", required=True, signed=True),
                       w.dur("to", required=True, signed=True), _tolerance(t, False))
        w.done()
        t.done()
        known(m.event, f"{t.where}.window.event")
        if m.end <= m.start:
            raise ConfigError(f"{t.where}.window: 'to' must be later than 'from'")
        c.metrics.append(m)
    for t in root.tables("durations"):
        r = DurationRule(unique(t), t.str("from", required=True), t.str("to", required=True), _tolerance(t, True))
        t.done()
        known(r.start, f"{t.where}.from")
        known(r.end, f"{t.where}.to")
        if r.start == r.end:
            raise ConfigError(f"{t.where}: 'from' and 'to' must differ")
        c.durations.append(r)
    root.done()
    return c
