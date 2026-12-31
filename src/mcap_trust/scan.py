"""The scan engine: one sequential pass, bounded state, no verdicts."""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections import deque

from xxhash import xxh3_128_intdigest

from . import cdr
from .cdr.cursor import CdrError, Cursor
from .cdr.known import odometry_twist, tf_transforms
from .config import DEFAULT_FUTURE, Config, TfRule
from .events import CLOCK_SIGNAL, EventEngine, signal_key
from .facts import SEC, ClockFacts, FrozenRun, ScanFacts, StampFacts, TfLagFacts, TfTopicFacts, TopicFacts
from .reader import McapReader
from .reader import records as R
from .reader.records import MSG, REC, MalformedRecord
from .scope import basename, nearest, nearest_one

SCAN_TYPES = ("sensor_msgs/LaserScan", "sensor_msgs/PointCloud2")
MAX_AUTO_TF = 16
MAX_PENDING_SCANS = 4096
MAX_TF_HISTORY = 4096
MAX_DEFINITION_ERRORS = 20
MAX_SCHEMA_TEXT = 1 << 20  # parsing costs far more memory than the text itself
CLOCK_CAP = 16_384
_LATCHED = re.compile(r"durability:\s*[\"']?(1\b|transient_local)", re.IGNORECASE)
_DECODE_ERRORS = (CdrError, struct.error, IndexError)


class _TfLag:
    """Match scans to one transform, waiting a bounded time for a pair of stamps that brackets each scan."""

    __slots__ = ("facts", "rule", "frame", "bound", "stamps", "trimmed", "pending", "newest", "worst")

    def __init__(self, facts: TfLagFacts, rule: TfRule | None):
        self.facts, self.rule = facts, rule
        self.frame: bytes | None = None
        self.bound = False
        self.stamps: list[int] = []  # recent transform stamps, sorted
        self.trimmed: int | None = None  # newest stamp dropped from that history
        self.pending: deque = deque()
        self.newest: int | None = None
        self.worst = -1

    def on_scan(self, stamp: int, log: int) -> None:
        f = self.facts
        self._expire(log)
        f.scans += 1
        if self.newest is not None:
            lag = stamp - self.newest
            if lag > self.worst:
                self.worst, f.worst_lag_at_ns = lag, log
            f.lag.add(max(0, lag))
        if not self._gap(stamp):
            f.covered += 1
            f.delay.add(0)
            return
        self.pending.append((stamp, log))
        if len(self.pending) > MAX_PENDING_SCANS:
            self.pending.popleft()
            f.overflow += 1

    def on_tf(self, stamp: int, log: int) -> None:
        self._expire(log)  # a transform that arrives after the lookahead is too late to help
        self.facts.transforms += 1
        s = self.stamps
        if self.newest is None or stamp > self.newest:
            self.newest = stamp
            s.append(stamp)
        else:
            i = bisect_right(s, stamp)
            if i and s[i - 1] == stamp:
                return
            s.insert(i, stamp)
        if len(s) > MAX_TF_HISTORY:
            self.trimmed = s[MAX_TF_HISTORY // 4 - 1]
            del s[: MAX_TF_HISTORY // 4]
        if self.pending:
            still = deque()
            for scan in self.pending:
                if self._gap(scan[0]):
                    still.append(scan)
                else:
                    self.facts.covered += 1
                    self.facts.delay.add(max(0, log - scan[1]))
            self.pending = still

    def _gap(self, stamp: int) -> str:
        """Why no pair of transforms brackets `stamp` (a counter name in TfLagFacts), or ""."""
        s = self.stamps
        i = bisect_right(s, stamp)
        if i:
            before = s[i - 1]
        elif self.trimmed is None:
            return "before_first"
        elif self.trimmed <= stamp:
            before = self.trimmed
        else:
            return "overflow"
        if before == stamp:
            return ""
        if i == len(s):
            return "expired"
        return "wide" if s[i] - before > self.facts.max_bracket_ns else ""

    def _count(self, why: str, log: int) -> None:
        f = self.facts
        setattr(f, why, getattr(f, why) + 1)
        if why not in ("insufficient", "overflow") and f.first_uncovered_ns is None:
            f.first_uncovered_ns = log

    def _expire(self, log: int) -> None:
        p = self.pending
        while p and log - p[0][1] > self.facts.lookahead_ns:
            stamp, at = p.popleft()
            self._count(self._gap(stamp), at)

    def finish(self, end: int) -> None:
        self._expire(end)
        for stamp, at in self.pending:
            why = self._gap(stamp)
            # The recording ended while a later transform could still have arrived.
            self._count("insufficient" if why == "expired" or not self.stamps else why, at)
        self.pending.clear()


class _Odom:
    __slots__ = ("last", "motion")

    def __init__(self):
        self.last = self.motion = None


class _Topic:
    """Mutable per-topic scan state. The scanner's hot loop updates `facts` directly."""

    __slots__ = (
        "facts", "handler", "fingerprint", "stale_after", "stale_min", "frozen_fp", "frozen_n", "frozen_t0", "frozen_t1",
        "frozen_moving", "motion_source", "odometry", "odometry_seen", "is_odometry", "last_stamp", "last_stamp_log", "signals", "tf_lags",
        "head", "tf", "clock", "clock_log", "clock_sim", "pause_from",
    )

    def __init__(self, facts: TopicFacts):
        self.facts = facts
        self.handler = self.fingerprint = None
        self.stale_after = self.stale_min = 0
        self.frozen_fp, self.frozen_n, self.frozen_t0, self.frozen_t1 = None, 0, 0, 0
        self.frozen_moving: bool | None = None
        self.motion_source: str | None = None
        self.odometry: _Odom | None = None
        self.odometry_seen = -1
        self.is_odometry: _Odom | None = None
        self.last_stamp = self.last_stamp_log = None
        self.signals: list[tuple[int, object]] = []
        self.tf_lags: list[_TfLag] = []
        self.head = False
        self.tf: TfTopicFacts | None = None
        self.clock: ClockFacts | None = None
        self.clock_log = self.clock_sim = self.pause_from = None


class _Scanner:
    def __init__(self, path: str, cfg: Config):
        self.cfg = cfg
        self.reader = McapReader(path, cfg.limits)
        self.facts = ScanFacts(path, self.reader.integrity, cfg.limits)
        self.engine = EventEngine(cfg)
        self.topics: dict[str, _Topic] = {}
        self.channels: list[_Topic | None] = [None] * 65536
        self.schemas: dict[int, R.Schema] = {}
        self.schema_digests: dict[int, int] = {}
        self.channel_digests: dict[int, int] = {}
        self.topic_shape: dict[str, tuple] = {}
        self.definition_bytes = 0
        self.parsed: tuple[int, dict] = (-1, {})  # definitions of the schema parsed last
        self.header_first: dict[int, bool] = {}
        self.limited: set[str] = set()
        self.odoms: dict[str, _Odom] = {}
        self.min_linear, self.min_angular = cfg.min_linear, cfg.min_angular
        self.max_future = cfg.max_future if cfg.max_future is not None else DEFAULT_FUTURE
        self.clock_source: str | None = cfg.clock_topic
        self.tf_edges = 0
        self.tf_watch: dict[tuple[str, tuple[bytes, bytes]], list[_TfLag]] = {}
        self.lags: list[_TfLag] = []
        self.unbound: list[_TfLag] = []
        for i, r in enumerate(cfg.tf):
            lag = _TfLag(TfLagFacts(r.scan, r.tf_topic, r.parent, r.child, i, r.lookahead, r.max_bracket), r)
            self.lags.append(lag)
            self.unbound.append(lag)

    def run(self) -> ScanFacts:
        integrity = self.reader.integrity
        for buf, a, b, off, section in self.reader.segments():
            try:
                self._walk(buf, a, b, off, section)
            except MalformedRecord as e:
                integrity.add_damage("corrupt", off, f"malformed record content: {e}")
            if self.facts.end_ns is not None:
                integrity.last_valid_log_time_ns = self.facts.end_ns
        for t in self.topics.values():
            self._end_run(t)
        facts = self.facts
        facts.topics = {name: self.topics[name].facts for name in sorted(self.topics)}
        self._finish_tf()
        facts.events = self.engine.finish(facts.end_ns)
        for topic, fld in self.engine.signals:
            t = facts.topics.get(topic)
            if t is None or not t.count:
                facts.events.unavailable.setdefault(signal_key(topic, fld), f"no messages on {topic}")
        return facts

    # -- hot loop --------------------------------------------------------------

    def _walk(self, buf, p: int, end: int, off: int, section: str) -> None:
        channels, facts, engine = self.channels, self.facts, self.engine
        rec, msg = REC.unpack_from, MSG.unpack_from
        use_engine = engine.active
        stalls = facts.stalls
        high = facts.end_ns
        chunked = section == "chunk"
        n = 0
        try:
            while p < end:
                if p + 9 > end:
                    raise MalformedRecord("record header runs past the chunk")
                op, ln = rec(buf, p)
                p += 9
                q = p + ln
                if q > end:
                    raise MalformedRecord(f"record 0x{op:02x} runs past the chunk")
                if op == 5:
                    if ln < 22:
                        raise MalformedRecord("message record too short")
                    cid, _, log, pub = msg(buf, p)
                    st = channels[cid]
                    n += 1
                    if st is None:
                        facts.orphan_messages += 1
                        p = q
                        continue
                    t = st.facts
                    t.count += 1
                    t.bytes += ln - 22
                    last = t.last_log_ns
                    if last is None:
                        t.first_log_ns = t.last_log_ns = log
                    elif log >= last:
                        dt = log - last
                        t.last_log_ns = log
                        t.intervals.add(dt)
                        if dt > t.gaps.floor:
                            t.gaps.add(last, log)
                    else:
                        t.out_of_order += 1
                        if log < t.first_log_ns:
                            t.gaps.add(log, t.first_log_ns)
                            t.first_log_ns = log
                        else:
                            t.gaps.fill(log)
                    if high is None:
                        facts.start_ns = high = log
                    elif log > high:
                        if log - high > stalls.floor:
                            stalls.add(high, log)
                        high = log
                    elif log < facts.start_ns:
                        stalls.add(log, facts.start_ns)
                        facts.start_ns = log
                    elif log < stalls.last_end:
                        stalls.fill(log)
                    if use_engine:
                        engine.begin(log)
                        engine.advance(log)
                    h = st.handler
                    if h is not None:
                        try:
                            h(st, buf, p + 22, q, log, pub)
                        except _DECODE_ERRORS as e:
                            t.decode_errors += 1
                            if t.decode_error is None:
                                t.decode_error = str(e)
                elif op == R.SCHEMA:
                    self._schema(buf, p, q)
                elif op == R.CHANNEL:
                    self._channel(buf, p, q)
                elif op == R.HEADER and not chunked:
                    self._header(buf, p, q, off)
                elif chunked and op <= R.DATA_END:
                    raise MalformedRecord(f"record 0x{op:02x} is not allowed inside a chunk")
                p = q
        finally:
            facts.end_ns = high
            facts.messages += n
            if not chunked:
                self.reader.integrity.unchunked_messages += n

    # -- registration ----------------------------------------------------------

    def _header(self, buf, p: int, q: int, off: int) -> None:
        integrity = self.reader.integrity
        self.facts.headers += 1
        if self.facts.headers > 1:
            integrity.add_damage("corrupt", off, "a second Header record appears in the data section")
        try:
            _, p = R.read_string(buf, p, q)  # profile
            R.read_string(buf, p, q)  # library
        except MalformedRecord as e:
            integrity.add_damage("corrupt", off, f"malformed Header record: {e}")

    def _definition_error(self, kind: str, message: str) -> None:
        f = self.facts
        f.definition_errors_total += 1
        if len(f.definition_errors) < MAX_DEFINITION_ERRORS:
            f.definition_errors.append((kind, message))

    def _limit(self, name: str, message: str, skipped: bool = False) -> None:
        """Report a cap once, however often it is hit."""
        if name not in self.limited:
            self.limited.add(name)
            self.reader.integrity.add_limit(name, 0, message, skipped)

    def _charge(self, n: int, skipped: bool) -> bool:
        self.definition_bytes += n
        if self.definition_bytes <= self.cfg.limits.max_schema_bytes:
            return True
        self.definition_bytes -= n
        self._limit("max_schema_bytes", "schema and channel definitions exceed the retained-size cap", skipped)
        if skipped:
            self.reader.integrity.skipped_records += 1
        return False

    def _schema(self, buf, p: int, q: int) -> None:
        s = R.parse_schema(buf, p, q)
        if s.id == 0:
            self._definition_error("invalid", f"schema {s.name[:80]!r} uses the reserved ID 0 and is ignored")
            return
        digest = s.digest
        known = self.schema_digests.setdefault(s.id, digest)
        if known != digest:
            self._definition_error("conflict", f"schema ID {s.id} is redefined with different content ({s.name[:80]!r})")
        if s.id in self.schemas:
            return
        if not self._charge(len(s.data) + len(s.name) + len(s.encoding), False):
            s = R.Schema(s.id, s.name[:256], s.encoding[:64], b"")
        self.schemas[s.id] = s

    def _channel(self, buf, p: int, q: int) -> None:
        c = R.parse_channel(buf, p, q)
        digest = c.digest
        known = self.channel_digests.setdefault(c.id, digest)
        if known != digest:
            self._definition_error("conflict", f"channel ID {c.id} is redefined with different content ({c.topic[:80]!r})")
        if self.channels[c.id] is not None:
            return
        if not self._charge(len(c.topic) + len(c.encoding), True):
            return  # its messages count as skipped, not as corrupt
        schema = self.schemas.get(c.schema_id)
        if c.schema_id and schema is None:
            self._definition_error("undefined", f"channel {c.id} ({c.topic[:80]!r}) refers to schema {c.schema_id}, "
                                   "which was not defined before it")
        shape = (cdr.normalize_type(schema.name) if schema else "", c.encoding, schema.encoding if schema else "",
                 self.schema_digests.get(c.schema_id))
        st = self.topics.get(c.topic)
        if st is None:
            self.topic_shape[c.topic] = shape
            st = self.topics[c.topic] = self._new_topic(c, schema)
        elif shape != self.topic_shape[c.topic]:
            t = st.facts
            if shape[0] != t.type and len(t.other_types) < 8:
                t.other_types.add(shape[0])
            a, b = (f"{s[0] or 'no type'} ({s[1] or 'no encoding'})" for s in (self.topic_shape[c.topic], shape))
            t.conflict = t.conflict or (f"{c.topic} has channels that disagree: {a} and {b}" if a != b else
                                        f"{c.topic} has channels with different definitions of {t.type}")
            for topic, fld in self.engine.signals:
                if topic == c.topic:
                    self.engine.facts.unavailable[signal_key(topic, fld)] = t.conflict
            st = _Topic(t)  # count it, never misdecode it
        self.channels[c.id] = st

    def _definitions(self, sid: int, typ: str, schema: R.Schema | None) -> dict:
        if schema is None or schema.encoding != "ros2msg" or not schema.data:
            return {}
        if len(schema.data) > MAX_SCHEMA_TEXT:
            self._limit("schema_text", f"schema {typ[:80]!r} is larger than {MAX_SCHEMA_TEXT} bytes, so it was not parsed")
            return {}
        if self.parsed[0] != sid:
            self.parsed = (sid, cdr.parse_ros2msg(typ, schema.data.decode("utf-8", "replace")))
        return self.parsed[1]

    def _new_topic(self, c: R.Channel, schema: R.Schema | None) -> _Topic:
        name, cfg = c.topic, self.cfg
        typ = cdr.normalize_type(schema.name) if schema else ""
        facts = TopicFacts(name, typ, c.encoding, schema.encoding if schema else "")
        st = _Topic(facts)
        rule = cfg.topics.get(name)
        is_cdr = c.encoding == "cdr"
        latched = bool(_LATCHED.search(c.metadata.get("offered_qos_profiles", "")))
        is_tf = is_cdr and typ == "tf2_msgs/TFMessage"
        role = rule.role if rule else None
        static = role == "tf_static" or (role is None and typ == "tf2_msgs/TFMessage"
                                         and (latched or basename(name) == "tf_static"))
        facts.latched = latched or static

        wanted = [(i, fld) for i, (topic, fld) in enumerate(self.engine.signals) if topic == name]
        defs = {}
        if is_cdr and (wanted or c.schema_id not in self.header_first or (rule and (rule.stale or rule.stale_after))):
            defs = self._definitions(c.schema_id, typ, schema)
            first = (defs.get(typ) or [None])[0]
            self.header_first[c.schema_id] = first is not None and first[1:] == ("std_msgs/Header", None)
        st.head = is_cdr and (typ in cdr.HEADER_TYPES or self.header_first.get(c.schema_id, False))
        if st.head:
            facts.stamps = StampFacts()
        if not (rule and rule.stale == "off"):
            if is_cdr and typ in cdr.FINGERPRINTS:
                st.fingerprint = cdr.FINGERPRINTS[typ]
            elif defs.get(typ) and rule and (rule.stale or rule.stale_after):
                # Without a schema we could not tell a changing stamp from changing data.
                st.fingerprint = _generic_fingerprint
        facts.fingerprinted = st.fingerprint is not None
        st.stale_after, st.stale_min = cfg.stale_policy(name)
        st.motion_source = rule.motion_source if rule else None

        for i, fld in wanted:
            why = None
            if fld is None:
                st.signals.append((i, None))
            elif not is_cdr or not defs:
                why = f"{name} is {c.encoding or 'unknown'}/{facts.schema_encoding or 'no schema'}, not cdr/ros2msg"
            else:
                try:
                    st.signals.append((i, cdr.compile_path(defs, typ, fld)))
                except cdr.PathError as e:
                    why = str(e)
            if why:
                self.engine.facts.unavailable[signal_key(name, fld)] = why

        st.tf_lags = [x for x in self.lags if x.rule and x.facts.scan_topic == name]
        if st.head and typ in SCAN_TYPES and not cfg.tf:
            if len(self.lags) < MAX_AUTO_TF:
                lag = _TfLag(TfLagFacts(name, None, "", "", None, SEC, SEC), None)
                self.lags.append(lag)
                self.unbound.append(lag)
                st.tf_lags.append(lag)
            else:
                self.facts.tf_unresolved[name] = f"only the first {MAX_AUTO_TF} scan topics are checked by default"
        if is_tf:
            st.tf = self.facts.tf_topics[name] = TfTopicFacts(static)
            st.handler = self._on_tf
        elif is_cdr and typ == "rosgraph_msgs/Clock":
            st.clock = self.facts.clocks[name] = ClockFacts()
            st.handler = self._on_clock
        elif st.head or st.fingerprint or st.signals:
            if is_cdr and typ == "nav_msgs/Odometry":
                st.is_odometry = self.odoms[name] = _Odom()
            st.handler = self._on_message
        elif wanted:  # keep counting, the reason is recorded above
            st.handler = None
        return st

    # -- transforms ------------------------------------------------------------

    def _bind_all(self) -> None:
        self.unbound = [lag for lag in self.unbound if not self._bind(lag)]

    def _bind(self, lag: _TfLag) -> bool:
        """Decide which transform on which topic a scan depends on, from namespaces and the TF tree alone."""
        f, topics = lag.facts, self.facts.tf_topics
        if lag.rule:
            edge = (f.parent.encode(), f.child.encode())
            having = [n for n, t in topics.items() if not t.static and edge in t.edges]
            source = f.tf_topic if f.tf_topic in having else None if lag.rule.tf_topic else nearest_one(f.scan_topic, having)
        else:
            source, edge, _ = self._dynamic_parent(f.scan_topic, lag.frame)
            if source:
                f.parent, f.child = (e.decode("utf-8", "replace") for e in edge)
        if source is None:
            return False
        f.tf_topic, lag.bound = source, True
        self.tf_watch.setdefault((source, edge), []).append(lag)
        return True

    def _dynamic_parent(self, scan: str, frame: bytes | None):
        """Walk up from the scan's frame to the first moving transform. Returns (topic, edge, why not)."""
        topics = self.facts.tf_topics
        if frame is None:
            return None, None, "it has no stamped messages"
        moving = nearest(scan, [n for n, t in topics.items() if not t.static])
        fixed = nearest(scan, [n for n, t in topics.items() if t.static])
        if not moving:
            return None, None, "no TF topic in its namespace or at the root"
        at = frame
        for _ in range(64):
            hits = [n for n in moving if at in topics[n].parents]
            if len(hits) > 1:
                return None, None, f"frame {_name(at)} is published on several TF topics: {', '.join(hits[:4])}"
            if hits:
                return hits[0], (topics[hits[0]].parents[at], at), ""
            up = next((topics[n].parents[at] for n in fixed if at in topics[n].parents), None)
            if up is None:
                break
            at = up
        return None, None, f"no moving transform connects to its frame {_name(frame)}"

    def _finish_tf(self) -> None:
        facts = self.facts
        for lag in self.lags:
            f = lag.facts
            if facts.end_ns is not None:
                lag.finish(facts.end_ns)
            if lag.rule or lag.bound:
                facts.tf_lags.append(f)
                if f.overflow:
                    self._limit("tf_pending_scans", f"{f.overflow} scans on {f.scan_topic} could not be compared with TF: "
                                "too many were waiting for a transform")
            else:
                facts.tf_unresolved[f.scan_topic] = self._dynamic_parent(f.scan_topic, lag.frame)[2]

    # -- handlers --------------------------------------------------------------

    def _signals(self, st: _Topic, buf, a: int, b: int, log: int) -> None:
        """Extract every configured signal on its own, so one bad field cannot hide the others."""
        engine = self.engine
        for sig, path in st.signals:
            if path is None:
                engine.push(sig, log, 0.0)
                continue
            try:
                v = path(buf, a, b)
            except _DECODE_ERRORS as e:
                engine.drop(sig, str(e))
                continue
            engine.push(sig, log, v)

    def _on_message(self, st: _Topic, buf, a: int, b: int, log: int, pub: int) -> None:
        if st.signals:
            self._signals(st, buf, a, b, log)
        fingerprint = st.fingerprint
        if st.head:
            c = Cursor(buf, a, b)
            stamp = c.stamp()
            self._stamp(st, stamp, log)
            if st.tf_lags:
                frame = c.string().lstrip(b"/")
                if stamp:
                    for lag in st.tf_lags:
                        if lag.frame is None:
                            lag.frame = frame
                            if not lag.bound:
                                self._bind_all()
                        lag.on_scan(stamp, log)
            else:
                c.skip_string()
            if st.is_odometry is not None:
                v, o = odometry_twist(c), st.is_odometry
                o.last = log
                if (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5 > self.min_linear or max(map(abs, v[3:])) > self.min_angular:
                    o.motion = log
            if fingerprint is _generic_fingerprint:
                self._freeze(st, xxh3_128_intdigest(buf[a + 12 : b]), log)
            elif fingerprint is not None:
                self._freeze(st, fingerprint(c), log)
        elif fingerprint is not None:
            self._freeze(st, xxh3_128_intdigest(buf[a:b]), log)

    def _stamp(self, st: _Topic, stamp: int, log: int) -> None:
        s = st.facts.stamps
        if stamp == 0:
            s.unset += 1
            return
        s.count += 1
        off = log - stamp
        s.envelope.add(log, off)
        if s.min_offset_ns is None or off < s.min_offset_ns:
            s.min_offset_ns, s.min_offset_at_ns = off, log
        if off < -self.max_future:
            s.future += 1
        last = st.last_stamp
        if last is not None:
            if log < st.last_stamp_log:
                return  # stored late: file order says nothing about the sensor's clock
            if stamp < last:
                s.backward += 1
                if last - stamp > s.max_backward_ns:
                    s.max_backward_ns, s.max_backward_at_ns = last - stamp, log
        st.last_stamp, st.last_stamp_log = stamp, log

    def _freeze(self, st: _Topic, fp, log: int) -> None:
        if fp != st.frozen_fp:
            self._end_run(st)
            st.frozen_fp, st.frozen_n, st.frozen_t0, st.frozen_t1, st.frozen_moving = fp, 1, log, log, None
            return
        st.frozen_n += 1
        if log > st.frozen_t1:
            st.frozen_t1 = log
        # Ask on every repeat, so movement after the last repeated frame is never counted.
        if st.odometry_seen != len(self.odoms):
            st.odometry_seen = len(self.odoms)
            st.odometry = self.odoms.get(st.motion_source or nearest_one(st.facts.topic, self.odoms) or "")
        o = st.odometry
        if o is not None and o.last is not None and o.last >= st.frozen_t0:
            st.frozen_moving = o.motion is not None and o.motion >= st.frozen_t0

    def _end_run(self, st: _Topic) -> None:
        """Judge a finished run against this topic's own thresholds, so a long harmless one cannot hide it."""
        n, span, f = st.frozen_n, st.frozen_t1 - st.frozen_t0, st.facts
        if n < max(2, st.stale_min) or span < st.stale_after:
            return
        p50 = f.intervals.quantile(0.5)
        if p50 and (n - 1) * p50 < 0.5 * span:
            return  # publishing slowed down; that is a rate problem, not a frozen sensor
        f.frozen_runs += 1
        best = f.frozen.get(st.frozen_moving)
        if best is None or span > best.span_ns:
            f.frozen[st.frozen_moving] = FrozenRun(n, st.frozen_t0, st.frozen_t1, st.frozen_moving)

    def _on_tf(self, st: _Topic, buf, a: int, b: int, log: int, pub: int) -> None:
        if st.signals:
            self._signals(st, buf, a, b, log)
        t, topic = st.tf, st.facts.topic
        t.messages += 1
        for stamp, parent, child in tf_transforms(Cursor(buf, a, b)):
            edge = (parent, child)
            if edge not in t.edges:
                if self.tf_edges >= self.cfg.limits.max_tf_edges:
                    self._limit("max_tf_edges", "too many distinct TF edges")
                    continue
                self.tf_edges += 1
                t.edges.add(edge)
                t.parents[child] = parent
                if self.unbound:
                    self._bind_all()
            for lag in self.tf_watch.get((topic, edge), ()):
                lag.on_tf(stamp, log)

    def _on_clock(self, st: _Topic, buf, a: int, b: int, log: int, pub: int) -> None:
        if st.signals:
            self._signals(st, buf, a, b, log)
        sim = Cursor(buf, a, b).stamp()
        if self.engine.wants_clock:
            name = st.facts.topic
            if self.clock_source is None:
                self.clock_source = name
            if self.clock_source == name:
                self.engine.push(CLOCK_SIGNAL, log, sim)
            elif self.cfg.clock_topic is None:
                self.engine.problem("several clock topics are recorded; set clock.topic to choose the time base")
        c = st.clock
        c.count += 1
        if st.clock_log is not None and log < st.clock_log:
            c.out_of_order += 1
            return
        st.clock_log = log
        for key, t in (("log_offset", log), ("pub_offset", pub)):
            d, seen = t - sim, getattr(c, key)
            if seen is None:
                setattr(c, key, (d, d))
            elif d < seen[0] or d > seen[1]:
                setattr(c, key, (min(d, seen[0]), max(d, seen[1])))
        last = st.clock_sim
        jumped = last is not None and sim < last
        if jumped:
            c.backward += 1
            if last - sim > c.max_backward_ns:
                c.max_backward_ns, c.max_backward_at_ns = last - sim, log
        if sim != last:
            st.pause_from = log
        elif log - st.pause_from > c.pause_ns:  # only repeats of one value count as standing still
            c.pause_ns, c.pause_start_ns = log - st.pause_from, st.pause_from
        st.clock_sim = sim
        if not c.log or jumped or log - c.log[-1] >= c.window_ns:
            c.log.append(log)
            c.pub.append(pub)
            c.sim.append(sim)
            if len(c.log) > CLOCK_CAP:
                c.log, c.pub, c.sim = c.log[::2], c.pub[::2], c.sim[::2]
                c.window_ns *= 2


def _name(frame: bytes) -> str:
    return repr(frame[:80].decode("utf-8", "replace"))


def _generic_fingerprint(c: Cursor):  # marker: hash everything except the stamp
    raise NotImplementedError


def scan(path: str, plan: Config) -> ScanFacts:
    """Read `path` once and return its facts. `plan` says what to look for and how long a frozen run must be."""
    return _Scanner(path, plan).run()
