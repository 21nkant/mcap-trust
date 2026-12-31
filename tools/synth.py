"""Deterministic synthetic ROS 2 MCAP generator.

Every failure mode the detectors look for has a scenario here, next to a healthy
lookalike that must not be flagged. Uses its own writer so files can be damaged precisely.

    python tools/synth.py --list
    python tools/synth.py frozen_camera out.mcap [--compression zstd]
    python tools/synth.py --all out_dir
"""

from __future__ import annotations

import argparse
import heapq
import math
import os
import random
import struct
import sys
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import lz4.frame
import zstandard

MAGIC = b"\x89MCAP0\r\n"
SEC, MS = 1_000_000_000, 1_000_000
T0 = 1_760_000_000 * SEC

# -- schemas -------------------------------------------------------------------

_TIME = "MSG: builtin_interfaces/Time\nint32 sec\nuint32 nanosec\n"
_HEADER = "MSG: std_msgs/Header\nbuiltin_interfaces/Time stamp\nstring frame_id\n"
_VEC = "MSG: geometry_msgs/Vector3\nfloat64 x\nfloat64 y\nfloat64 z\n"
_POINT = "MSG: geometry_msgs/Point\nfloat64 x\nfloat64 y\nfloat64 z\n"
_QUAT = "MSG: geometry_msgs/Quaternion\nfloat64 x 0\nfloat64 y 0\nfloat64 z 0\nfloat64 w 1\n"
_TWIST = "MSG: geometry_msgs/Twist\nVector3 linear\nVector3 angular\n"


def _schema(body: str, *deps: str) -> bytes:
    return ("\n" + "=" * 80 + "\n").join((body, *deps)).encode()


SCHEMAS = {
    "sensor_msgs/msg/Image": _schema(
        "# An uncompressed image\nstd_msgs/Header header\nuint32 height\nuint32 width\nstring encoding\n"
        "uint8 is_bigendian\nuint32 step\nuint8[] data\n", _HEADER, _TIME),
    "sensor_msgs/msg/CompressedImage": _schema(
        "std_msgs/Header header\nstring format # jpeg, png\nuint8[] data\n", _HEADER, _TIME),
    "sensor_msgs/msg/LaserScan": _schema(
        "std_msgs/Header header\nfloat32 angle_min\nfloat32 angle_max\nfloat32 angle_increment\nfloat32 time_increment\n"
        "float32 scan_time\nfloat32 range_min\nfloat32 range_max\nfloat32[] ranges\nfloat32[] intensities\n", _HEADER, _TIME),
    "sensor_msgs/msg/PointCloud2": _schema(
        "std_msgs/Header header\nuint32 height\nuint32 width\nPointField[] fields\nbool is_bigendian\nuint32 point_step\n"
        "uint32 row_step\nuint8[] data\nbool is_dense\n",
        "MSG: sensor_msgs/PointField\nuint8 INT8 = 1\nuint8 FLOAT32 = 7\nstring name\nuint32 offset\nuint8 datatype\nuint32 count\n",
        _HEADER, _TIME),
    "sensor_msgs/msg/Imu": _schema(
        "std_msgs/Header header\ngeometry_msgs/Quaternion orientation\nfloat64[9] orientation_covariance\n"
        "geometry_msgs/Vector3 angular_velocity\nfloat64[9] angular_velocity_covariance\n"
        "geometry_msgs/Vector3 linear_acceleration\nfloat64[9] linear_acceleration_covariance\n",
        _QUAT, _VEC, _HEADER, _TIME),
    "nav_msgs/msg/Odometry": _schema(
        "std_msgs/Header header\nstring child_frame_id\ngeometry_msgs/PoseWithCovariance pose\n"
        "geometry_msgs/TwistWithCovariance twist\n",
        "MSG: geometry_msgs/PoseWithCovariance\nPose pose\nfloat64[36] covariance\n",
        "MSG: geometry_msgs/Pose\nPoint position\nQuaternion orientation\n",
        "MSG: geometry_msgs/TwistWithCovariance\nTwist twist\nfloat64[36] covariance\n",
        _TWIST, _POINT, _QUAT, _VEC, _HEADER, _TIME),
    "geometry_msgs/msg/Twist": _schema("Vector3 linear\nVector3 angular\n", _VEC),
    "geometry_msgs/msg/TwistStamped": _schema("std_msgs/Header header\nTwist twist\n", _TWIST, _VEC, _HEADER, _TIME),
    "tf2_msgs/msg/TFMessage": _schema(
        "geometry_msgs/TransformStamped[] transforms\n",
        "MSG: geometry_msgs/TransformStamped\nstd_msgs/Header header\nstring child_frame_id\nTransform transform\n",
        "MSG: geometry_msgs/Transform\nVector3 translation\nQuaternion rotation\n", _QUAT, _VEC, _HEADER, _TIME),
    "rosgraph_msgs/msg/Clock": _schema("builtin_interfaces/Time clock\n", _TIME),
    "std_msgs/msg/Bool": b"bool data\n",
    "std_msgs/msg/Float32": b"float32 data\n",
    "std_msgs/msg/String": b"string data\n",
}

# -- CDR encoding --------------------------------------------------------------


class Cdr:
    def __init__(self, little: bool = True):
        self.b = bytearray(b"\0\1\0\0" if little else b"\0\0\0\0")
        self.e = "<" if little else ">"

    def put(self, code: str, *values) -> Cdr:
        size = struct.calcsize("<" + code)
        self.b += bytes(-(len(self.b) - 4) % size)
        self.b += struct.pack(f"{self.e}{len(values)}{code}", *values)
        return self

    def string(self, s: str) -> Cdr:
        raw = s.encode() + b"\0"
        self.put("I", len(raw))
        self.b += raw
        return self

    def blob(self, data: bytes) -> Cdr:
        self.put("I", len(data))
        self.b += data
        return self

    def stamp(self, ns: int) -> Cdr:
        return self.put("i", ns // SEC).put("I", ns % SEC)

    def header(self, ns: int, frame: str) -> Cdr:
        return self.stamp(ns).string(frame)

    def done(self) -> bytes:
        return bytes(self.b)


def image(ns, data: bytes, w=32, h=24, little=True):
    return Cdr(little).header(ns, "camera").put("I", h, w).string("mono8").put("B", 0).put("I", w).blob(data).done()


def compressed_image(ns, data: bytes):
    return Cdr().header(ns, "camera").string("jpeg").blob(data).done()


def laser_scan(ns, ranges, little=True):
    n = len(ranges)
    c = Cdr(little).header(ns, "laser").put("f", -1.5, 1.5, 3.0 / n, 0.0, 0.1, 0.1, 30.0)
    return c.put("I", n).put("f", *ranges).put("I", n).put("f", *([100.0] * n)).done()


def point_cloud(ns, data: bytes):
    c = Cdr().header(ns, "lidar").put("I", 1, len(data) // 12).put("I", 3)
    for i, name in enumerate("xyz"):
        c.string(name).put("I", 4 * i).put("B", 7).put("I", 1)
    return c.put("B", 0).put("I", 12, len(data)).blob(data).put("B", 1).done()


def imu(ns, gyro, accel):
    zeros = [0.0] * 9
    return (Cdr().header(ns, "imu").put("d", 0, 0, 0, 1).put("d", *zeros).put("d", *gyro).put("d", *zeros)
            .put("d", *accel).put("d", *zeros).done())


def odometry(ns, x, v, w=0.0):
    zeros = [0.0] * 36
    return (Cdr().header(ns, "odom").string("base_link").put("d", x, 0, 0, 0, 0, 0, 1).put("d", *zeros)
            .put("d", v, 0, 0, 0, 0, w).put("d", *zeros).done())


def twist(v, w=0.0):
    return Cdr().put("d", v, 0, 0, 0, 0, w).done()


def twist_stamped(ns, v):
    return Cdr().header(ns, "base_link").put("d", v, 0, 0, 0, 0, 0).done()


def tf(transforms):
    c = Cdr().put("I", len(transforms))
    for ns, parent, child, x in transforms:
        c.header(ns, parent).string(child).put("d", x, 0, 0, 0, 0, 0, 1)
    return c.done()


def clock(ns):
    return Cdr().stamp(ns).done()


def boolean(v):
    return Cdr().put("B", int(v)).done()


# -- MCAP writer ---------------------------------------------------------------


def _str(s) -> bytes:
    raw = s if isinstance(s, bytes) else s.encode()
    return struct.pack("<I", len(raw)) + raw


def _map(d: dict) -> bytes:
    return _str(b"".join(_str(k) + _str(v) for k, v in d.items()))


def record(op: int, body: bytes) -> bytes:
    return struct.pack("<BQ", op, len(body)) + body


class Writer:
    """Minimal MCAP writer with a switch for every optional part of the format."""

    def __init__(self, path, compression="", chunk_size=256 * 1024, chunked=True, crc=True, data_crc=False, index=True):
        self.f = open(path, "wb")  # noqa: SIM115 - closed in close()
        self.compression, self.chunk_size, self.chunked = compression, chunk_size, chunked
        self.crc, self.data_crc, self.index = crc, data_crc, index
        self.offset, self.running = 0, 0
        self.schemas: dict[str, tuple[int, bytes]] = {}
        self.channels: dict[str, tuple[int, bytes]] = {}
        self.counts: dict[int, int] = {}
        self.buf, self.t0, self.t1, self.messages = bytearray(), None, None, 0
        self.pending: dict[int, list] = {}
        self.chunk_index: list[bytes] = []
        self.first = self.last = 0
        self._zstd = zstandard.ZstdCompressor(level=1)
        self._put(MAGIC + record(1, _str("ros2") + _str("mcap-trust synth")))

    def _put(self, data) -> None:
        self.f.write(data)
        self.offset += len(data)
        if self.data_crc:
            self.running = zlib.crc32(data, self.running)

    def channel(self, topic: str, typ: str, latched=False, encoding="cdr") -> int:
        if topic in self.channels:
            return self.channels[topic][0]
        out = b""
        if typ not in self.schemas:
            sid = len(self.schemas) + 1
            rec = record(3, struct.pack("<H", sid) + _str(typ) + _str("ros2msg") + _str(SCHEMAS[typ]))
            self.schemas[typ] = (sid, rec)
            out += rec
        cid = len(self.channels)
        qos = f"- history: 3\n  depth: 0\n  reliability: 1\n  durability: {1 if latched else 2}\n"
        rec = record(4, struct.pack("<HH", cid, self.schemas[typ][0]) + _str(topic) + _str(encoding)
                     + _map({"offered_qos_profiles": qos}))
        self.channels[topic] = (cid, rec)
        self._data(out + rec)
        return cid

    def _data(self, rec: bytes) -> None:
        if self.chunked:
            self.buf += rec
        else:
            self._put(rec)

    def message(self, cid: int, log: int, data: bytes, pub: int | None = None) -> None:
        if self.chunked:
            self.pending.setdefault(cid, []).append((log, len(self.buf)))
        self._data(struct.pack("<BQHIQQ", 5, 22 + len(data), cid, 0, log, log if pub is None else pub) + data)
        self.counts[cid] = self.counts.get(cid, 0) + 1
        self.messages += 1
        self.first = min(self.first or log, log)
        self.last = max(self.last, log)
        self.t0 = log if self.t0 is None else min(self.t0, log)
        self.t1 = log if self.t1 is None else max(self.t1, log)
        if len(self.buf) >= self.chunk_size:
            self.flush()

    def flush(self) -> None:
        if not self.buf:
            return
        raw = bytes(self.buf)
        comp = {"": lambda b: b, "zstd": self._zstd.compress, "lz4": lz4.frame.compress}[self.compression](raw)
        start, t0, t1 = self.offset, self.t0 or 0, self.t1 or 0
        body = (struct.pack("<QQQI", t0, t1, len(raw), zlib.crc32(raw) if self.crc else 0) + _str(self.compression)
                + struct.pack("<Q", len(comp)))
        self._put(struct.pack("<BQ", 6, len(body) + len(comp)) + body)
        self._put(comp)
        length = self.offset - start
        offsets, at = b"", self.offset
        if self.index:
            for cid, items in self.pending.items():
                offsets += struct.pack("<HQ", cid, self.offset)
                self._put(record(7, struct.pack("<H", cid) + _str(b"".join(struct.pack("<QQ", *i) for i in items))))
        self.chunk_index.append(record(8, struct.pack("<QQQQ", t0, t1, start, length) + _str(offsets)
                                       + struct.pack("<Q", self.offset - at) + _str(self.compression)
                                       + struct.pack("<QQ", len(comp), len(raw))))
        self.buf, self.pending, self.t0, self.t1 = bytearray(), {}, None, None

    def attachment(self, name: str, data: bytes, bad_crc=False) -> None:
        self.flush()
        body = struct.pack("<QQ", self.last, 0) + _str(name) + _str("text/plain") + struct.pack("<Q", len(data)) + data
        crc = zlib.crc32(body) if self.crc else 0
        self._put(record(9, body + struct.pack("<I", crc ^ 1 if bad_crc else crc)))

    def close(self) -> None:
        self.flush()
        self._put_end()
        self.f.close()

    def _put_end(self) -> None:
        crc = self.running if self.data_crc else 0
        self._put(record(15, struct.pack("<I", crc)))
        start = self.offset
        summary = b""
        if self.index:
            summary = b"".join(r for _, r in self.schemas.values()) + b"".join(r for _, r in self.channels.values())
            summary += record(11, struct.pack("<QHIIIIQQ", self.messages, len(self.schemas), len(self.channels), 0, 0,
                                              len(self.chunk_index), self.first, self.last)
                              + _str(b"".join(struct.pack("<HQ", *kv) for kv in self.counts.items())))
            summary += b"".join(self.chunk_index)
        foot = struct.pack("<BQQQ", 2, 20, start if summary else 0, 0)
        self._put(summary + foot + struct.pack("<I", zlib.crc32(summary + foot) if self.crc else 0) + MAGIC)


def _texture(r: random.Random, n: int) -> bytes:
    """Half noise, half pattern, so compressors have real work to do and reach about 2:1."""
    return r.randbytes(n - n // 2) + (bytes(range(64)) * (n // 128 + 1))[: n // 2]


# -- robot simulation ----------------------------------------------------------


@dataclass
class Drive:
    """A robot that waits, accelerates to cruise speed, brakes on command, and stops."""

    duration: float = 20.0
    start: int = T0
    seed: int = 1
    # behaviour
    go: float = 3.0  # motion starts
    brake: float = 12.0
    decel: float = 1.0
    cruise: float = 1.5
    stationary: bool = False
    overshoot: float = 0.0  # extra yaw rate while driving
    # recording faults
    drop: tuple = ()  # topics never recorded
    silent: tuple = ()  # registered, no messages
    stop: dict = field(default_factory=dict)  # topic -> time it goes quiet
    stall: tuple | None = None  # (from, to): nothing recorded
    freeze: dict = field(default_factory=dict)  # topic -> (from, to): content repeats
    noiseless: bool = False
    offset: dict = field(default_factory=dict)  # topic -> f(t) seconds added to header.stamp
    tf_stamp_lag: float = 0.0
    tf_log_delay: float = 0.0
    sim: Callable[[float], float] | None = None  # wall seconds -> /clock seconds
    use_sim_time: bool = False
    # size
    pixels: tuple = (32, 24)
    points: int = 64
    imu_hz: float = 100.0
    compressed: bool = False

    def speed(self, t: float) -> float:
        if self.stationary or t < self.go:
            return 0.0
        v = min(self.cruise, (t - self.go) * 1.5)
        return max(0.0, v - max(0.0, t - self.brake) * self.decel)

    def messages(self) -> Iterator[tuple]:
        """Yield (log_ns, order, topic, type, payload) in log order without holding the run in memory."""
        streams = [
            self._stream("/scan", "sensor_msgs/msg/LaserScan", 10, self._scan),
            self._stream("/camera/image_raw", "sensor_msgs/msg/Image", 10, self._image),
            self._stream("/points", "sensor_msgs/msg/PointCloud2", 10, self._points),
            self._stream("/imu", "sensor_msgs/msg/Imu", self.imu_hz, self._imu),
            self._stream("/odom", "nav_msgs/msg/Odometry", 50, self._odom),
            self._stream("/tf", "tf2_msgs/msg/TFMessage", 50, self._tf, self.tf_log_delay),
            self._stream("/cmd_vel", "geometry_msgs/msg/Twist", 10, lambda t, ns, r: twist(self.speed(t))),
            self._stream("/emergency_brake", "std_msgs/msg/Bool", 20, lambda t, ns, r: boolean(t >= self.brake)),
            iter([((self.sim_ns(0) if self.use_sim_time else self.start) + 5 * MS, 99, "/tf_static", "tf2_msgs/msg/TFMessage",
                   tf([(self.start, "base_link", "laser", 0.2), (self.start, "base_link", "camera", 0.3)]))]),
        ]
        if self.compressed:
            streams.append(self._stream("/camera/compressed", "sensor_msgs/msg/CompressedImage", 10,
                                        lambda t, ns, r: compressed_image(ns, r.randbytes(200))))
        if self.sim:
            streams.append(self._stream("/clock", "rosgraph_msgs/msg/Clock", 50, lambda t, ns, r: clock(self.sim_ns(t))))
        streams = [self._recorded(s) for s in streams]
        yield from heapq.merge(*streams)

    def sim_ns(self, t: float) -> int:
        return 1000 * SEC + round(self.sim(t) * SEC)

    def _recorded(self, stream):
        for m in stream:
            t = (m[0] - self.start) / SEC
            if m[2] in self.drop or m[2] in self.silent or t > self.stop.get(m[2], math.inf):
                continue
            if self.stall and self.stall[0] <= t < self.stall[1]:
                continue
            yield m

    def _stream(self, topic, typ, hz, make, delay=0.0):
        rng = random.Random(f"{self.seed}{topic}")
        shift, frozen = self.offset.get(topic), self.freeze.get(topic)
        order = zlib.crc32(topic.encode())
        prev = 0
        state = None
        for i in range(int(self.duration * hz)):
            t = i / hz
            capture = self.sim_ns(t) if self.sim else self.start + round(t * SEC)
            stamp = capture + round(shift(t) * SEC if shift else 0)
            if frozen and frozen[0] <= t < frozen[1]:
                state = state or rng.getstate()
                rng.setstate(state)  # same noise, new stamp: a stuck driver
                payload = make(frozen[0], stamp, rng)
            else:
                payload = make(t, stamp, random.Random(7) if self.noiseless else rng)
            if self.sim and self.use_sim_time:
                log = capture
            else:
                log = self.start + round((t + delay) * SEC) + 2 * MS + rng.randrange(MS)
            prev = log = max(log, prev)
            yield log, order, topic, typ, payload

    def _scan(self, t, ns, r):
        return laser_scan(ns, [5.0 + r.gauss(0, 0.01) for _ in range(60)])

    def _image(self, t, ns, r):
        w, h = self.pixels
        return image(ns, _texture(r, w * h), w, h)

    def _points(self, t, ns, r):
        return point_cloud(ns, _texture(r, self.points * 12))

    def _imu(self, t, ns, r):
        return imu(ns, [r.gauss(0, 0.01) for _ in range(3)], [r.gauss(0, 0.05), 0.0, 9.81 + r.gauss(0, 0.05)])

    def _odom(self, t, ns, r):
        v = self.speed(t)
        return odometry(ns, t, v, self.overshoot * math.sin(t) if v else 0.0)

    def _tf(self, t, ns, r):
        return tf([(ns - round(self.tf_stamp_lag * SEC), "odom", "base_link", t)])

    TYPES = {"/scan": "sensor_msgs/msg/LaserScan", "/camera/image_raw": "sensor_msgs/msg/Image",
             "/points": "sensor_msgs/msg/PointCloud2", "/tf_static": "tf2_msgs/msg/TFMessage"}

    def write(self, path, **writer) -> None:
        w = Writer(path, **writer)
        for topic in self.silent:
            w.channel(topic, self.TYPES[topic], latched=topic == "/tf_static")
        for log, _, topic, typ, payload in self.messages():
            w.message(w.channel(topic, typ, latched=topic == "/tf_static"), log, payload)
        w.close()


# -- damage --------------------------------------------------------------------


def _find(data: bytes, op: int, nth: int = 0) -> int:
    pos = 8
    while pos < len(data):
        o, ln = struct.unpack_from("<BQ", data, pos)
        if o == op:
            if nth == 0:
                return pos
            nth -= 1
        pos += 9 + ln
    raise ValueError(f"no record 0x{op:02x}")


def truncate(path, fraction: float) -> None:
    os.truncate(path, int(os.path.getsize(path) * fraction))


def flip_chunk_byte(path, nth: int = 1) -> None:
    """Flip one byte near the end of the nth chunk's data."""
    with open(path, "r+b") as f:
        data = bytearray(f.read())
        at = _find(data, 6, nth)
        data[at + 9 + struct.unpack_from("<Q", data, at + 1)[0] - 8] ^= 0xFF
        f.seek(0)
        f.write(data)


def garbage_length(path) -> None:
    with open(path, "r+b") as f:
        data = f.read()
        f.seek(_find(data, 6, 1) + 1)
        f.write(struct.pack("<Q", 0x7F3A_91C2_0000_1234))


# -- scenarios -----------------------------------------------------------------

HALF = 0.5


def _slow(t: float) -> float:
    return t if t < 5 else 5 + (t - 5) * HALF


# name -> (description, Drive arguments, Writer arguments, damage function)
SCENARIOS: dict[str, tuple] = {
    "clean": ("healthy drive", {}, {}, None),
    "crash_cut": ("(a) recorder killed mid-write", {}, {}, lambda p: truncate(p, 0.7)),
    "crc_error": ("(a) one flipped byte inside a chunk", {}, {}, flip_chunk_byte),
    "garbage_length": ("(a) corrupted record length", {}, {}, garbage_length),
    "unindexed": ("(a) lookalike: complete, but written without an index", {}, {"index": False}, None),
    "crc_zero": ("(a) lookalike: complete, but written without CRCs", {}, {"crc": False}, None),
    "early_topic_stop": ("(b) camera dies halfway", {"stop": {"/camera/image_raw": 9.0}}, {}, None),
    "recorder_stall": ("(b) nothing recorded for 4 s", {"stall": (8.0, 12.0)}, {}, None),
    "short_recording": ("(b) recorder stops cleanly but early", {"duration": 7.0}, {}, None),
    "missing_scan": ("(c) /scan never recorded", {"drop": ("/scan",)}, {}, None),
    "tf_static_dropped": ("(c) /tf_static missed by the recorder", {"drop": ("/tf_static",)}, {}, None),
    "silent_scan": ("(c) /scan registered, no messages", {"silent": ("/scan",)}, {}, None),
    "frozen_camera": ("(d) image repeats with fresh stamps while driving", {"freeze": {"/camera/image_raw": (5.0, 13.0)}}, {}, None),
    "parked": ("(d) lookalike: robot parked, real sensor noise", {"stationary": True}, {}, None),
    "parked_noiseless": ("(d) lookalike: parked in a noise-free simulator", {"stationary": True, "noiseless": True}, {}, None),
    "clock_step": ("(e) scan clock steps by 300 ms", {"offset": {"/scan": lambda t: -0.3 if t > 10 else 0.0}}, {}, None),
    "clock_drift": ("(e) IMU clock drifts 2000 ppm", {"duration": 40.0, "offset": {"/imu": lambda t: -0.002 * t}}, {}, None),
    "sensor_skew": ("(e) camera constantly 150 ms behind scan", {"offset": {"/camera/image_raw": lambda t: -0.15}}, {}, None),
    "future_stamps": ("(e) scan stamps 200 ms in the future", {"offset": {"/scan": lambda t: 0.2}}, {}, None),
    "backward_stamps": ("(e) scan stamps jump back 2 s once", {"offset": {"/scan": lambda t: -2.0 if 10 <= t < 10.1 else 0.0}}, {}, None),
    "tf_lag": ("(e) odom transform 250 ms older than scans", {"tf_stamp_lag": 0.25}, {}, None),
    "tf_late_arrival": ("(e) lookalike: fresh transforms that arrive 30 ms late", {"tf_log_delay": 0.03}, {}, None),
    "sim_realtime": ("(f) lookalike: simulation at 1.0x", {"sim": lambda t: t}, {}, None),
    "sim_slow": ("(f) simulation drops to 0.5x", {"sim": _slow, "duration": 25.0}, {}, None),
    "sim_time_trap": ("(f) lookalike: slow simulation recorded with --use-sim-time",
                      {"sim": _slow, "duration": 25.0, "use_sim_time": True}, {}, None),
    "sim_paused": ("(f) /clock stands still for 4 s",
                   {"sim": lambda t: t if t < 8 else max(8.0, t - 4)}, {}, None),
    "baseline": ("diff: baseline run", {}, {}, None),
    "candidate_ok": ("diff lookalike: same behaviour, starts 4 s later",
                     {"seed": 2, "start": T0 + 86_400 * SEC, "go": 7.0, "brake": 16.0, "duration": 24.0}, {}, None),
    "candidate_slow_stop": ("diff: brakes at half the deceleration",
                            {"seed": 3, "start": T0 + 90_000 * SEC, "go": 5.0, "brake": 14.0, "decel": 0.5, "duration": 24.0}, {}, None),
    "candidate_no_stop": ("diff: never comes to rest", {"seed": 4, "decel": 0.05}, {}, None),
}


def make(name: str, path, compression: str = "", **drive) -> None:
    _, args, writer, damage = SCENARIOS[name]
    Drive(**{**args, **drive}).write(path, **{"compression": compression, "chunk_size": 64 * 1024, **writer})
    if damage:
        damage(path)


def main() -> int:
    p = argparse.ArgumentParser(description="Generate synthetic ROS 2 MCAP recordings, healthy and faulty.")
    p.add_argument("scenario", nargs="?", choices=sorted(SCENARIOS), metavar="SCENARIO")
    p.add_argument("output", nargs="?")
    p.add_argument("--compression", choices=("none", "zstd", "lz4"), default="none")
    p.add_argument("--list", action="store_true", help="list scenarios")
    p.add_argument("--all", metavar="DIR", help="write every scenario into DIR")
    a = p.parse_args()
    comp = "" if a.compression == "none" else a.compression
    if a.list:
        for name, spec in SCENARIOS.items():
            print(f"{name:<20} {spec[0]}")
    elif a.all:
        os.makedirs(a.all, exist_ok=True)
        for name in SCENARIOS:
            make(name, os.path.join(a.all, f"{name}.mcap"), comp)
        print(f"wrote {len(SCENARIOS)} recordings to {a.all}")
    elif a.scenario and a.output:
        make(a.scenario, a.output, comp)
    else:
        p.error("give SCENARIO and OUTPUT, or --list, or --all DIR")
    return 0


if __name__ == "__main__":
    sys.exit(main())
