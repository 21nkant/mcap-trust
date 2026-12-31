"""CDR extraction, cross-checked against the independent mcap-ros2-support decoder."""

from __future__ import annotations

import random

import pytest
from mcap.records import Schema
from mcap_ros2.decoder import DecoderFactory

import synth
from mcap_trust.cdr import FINGERPRINTS, CdrError, Cursor, PathError, compile_path, normalize_type, parse_ros2msg
from mcap_trust.cdr.known import odometry_twist, tf_transforms

NS = synth.T0 + 123_456_789


def official(typ: str, data: bytes):
    schema = Schema(id=1, name=typ, encoding="ros2msg", data=synth.SCHEMAS[typ])
    return DecoderFactory().decoder_for("cdr", schema)(data)


def path(typ: str, p: str):
    root = normalize_type(typ)
    return compile_path(parse_ros2msg(root, synth.SCHEMAS[typ].decode()), root, p)


SAMPLES = {
    "sensor_msgs/msg/Image": synth.image(NS, bytes(range(96)), 12, 8),
    "sensor_msgs/msg/CompressedImage": synth.compressed_image(NS, b"jpegdata"),
    "sensor_msgs/msg/LaserScan": synth.laser_scan(NS, [1.0, 2.5, 3.0]),
    "sensor_msgs/msg/PointCloud2": synth.point_cloud(NS, bytes(24)),
    "sensor_msgs/msg/Imu": synth.imu(NS, [0.1, 0.2, 0.3], [1.0, 2.0, 9.8]),
    "nav_msgs/msg/Odometry": synth.odometry(NS, 4.5, 1.25, -0.5),
    "geometry_msgs/msg/Twist": synth.twist(1.5, 0.25),
    "geometry_msgs/msg/TwistStamped": synth.twist_stamped(NS, 1.5),
    "tf2_msgs/msg/TFMessage": synth.tf([(NS, "odom", "base_link", 1.0), (NS + 5, "/base_link", "arm", 2.0)]),
    "rosgraph_msgs/msg/Clock": synth.clock(NS),
    "std_msgs/msg/Bool": synth.boolean(True),
    "std_msgs/msg/Float32": synth.Cdr().put("f", 0.5).done(),
}
PATHS = [
    ("sensor_msgs/msg/Image", "width"), ("sensor_msgs/msg/Image", "step"), ("sensor_msgs/msg/Image", "data[5]"),
    ("sensor_msgs/msg/LaserScan", "range_max"), ("sensor_msgs/msg/LaserScan", "ranges[2]"),
    ("sensor_msgs/msg/LaserScan", "intensities[1]"), ("sensor_msgs/msg/PointCloud2", "is_dense"),
    ("sensor_msgs/msg/PointCloud2", "fields[2].offset"), ("sensor_msgs/msg/PointCloud2", "row_step"),
    ("sensor_msgs/msg/Imu", "linear_acceleration.z"), ("sensor_msgs/msg/Imu", "orientation.w"),
    ("nav_msgs/msg/Odometry", "twist.twist.linear.x"), ("nav_msgs/msg/Odometry", "twist.twist.angular.z"),
    ("nav_msgs/msg/Odometry", "pose.pose.position.x"), ("nav_msgs/msg/Odometry", "header.stamp.nanosec"),
    ("geometry_msgs/msg/Twist", "angular.z"), ("geometry_msgs/msg/TwistStamped", "twist.linear.x"),
    ("tf2_msgs/msg/TFMessage", "transforms[1].transform.translation.x"), ("rosgraph_msgs/msg/Clock", "clock.sec"),
    ("std_msgs/msg/Bool", "data"), ("std_msgs/msg/Float32", "data"),
]


@pytest.mark.parametrize(("typ", "p"), PATHS)
def test_path_matches_official_decoder(typ, p):
    want = official(typ, SAMPLES[typ])
    for step in p.replace("]", "").replace("[", ".").split("."):
        want = want[int(step)] if step.isdigit() else getattr(want, step)
    data = SAMPLES[typ]
    assert path(typ, p)(data, 0, len(data)) == pytest.approx(float(want))


def test_paths_with_every_frame_id_length():
    """Alignment after a string depends on its length, so try all residues."""
    get = path("nav_msgs/msg/Odometry", "twist.twist.linear.x")
    for n in range(20):
        c = synth.Cdr().header(NS, "f" * n).string("c" * (n // 3)).put("d", *([0.0] * 43), 7.25, *([0.0] * 41))
        data = b"\xff" * 3 + c.done()  # absolute offset must not matter either
        assert get(data, 3, len(data)) == 7.25
        cur = Cursor(data, 3, len(data))
        cur.stamp()
        cur.skip_string()
        assert odometry_twist(cur)[0] == 7.25


def test_big_endian():
    data = synth.laser_scan(NS, [1.0, 2.0], little=False)
    assert Cursor(data, 0, len(data)).stamp() == NS
    assert path("sensor_msgs/msg/LaserScan", "ranges[1]")(data, 0, len(data)) == 2.0


def test_tf_extraction():
    data = SAMPLES["tf2_msgs/msg/TFMessage"]
    got = list(tf_transforms(Cursor(data, 0, len(data))))
    assert got == [(NS, b"odom", b"base_link"), (NS + 5, b"base_link", b"arm")]


def _fp(typ, data):
    c = Cursor(data, 0, len(data))
    c.stamp()
    c.skip_string()
    return FINGERPRINTS[normalize_type(typ)](c)


@pytest.mark.parametrize("typ", [t for t in SAMPLES if normalize_type(t) in FINGERPRINTS])
def test_fingerprint_ignores_stamp_but_not_content(typ):
    a = bytearray(SAMPLES[typ])
    b = bytearray(a)
    b[4:12] = b"\1\2\3\4\5\6\7\0"
    assert _fp(typ, bytes(a)) == _fp(typ, bytes(b))
    at = {"sensor_msgs/msg/LaserScan": -20, "sensor_msgs/msg/PointCloud2": -5, "sensor_msgs/msg/Imu": -76}.get(typ, -2)
    b[at] ^= 0xFF
    assert _fp(typ, bytes(a)) != _fp(typ, bytes(b))


@pytest.mark.parametrize("typ", list(SAMPLES))
def test_truncated_and_random_payloads_only_raise_cdr_error(typ):
    data = SAMPLES[typ]
    name = normalize_type(typ)
    getter = next((path(t, p) for t, p in reversed(PATHS) if t == typ), None)
    rng = random.Random(1)
    cases = [data[:n] for n in range(min(len(data), 900))]
    cases += [data[:4] + rng.randbytes(rng.randrange(200)) for _ in range(300)]

    def use(d):
        if getter:
            getter(d, 0, len(d))
        c = Cursor(d, 0, len(d))
        if name in FINGERPRINTS:
            c.stamp()
            c.skip_string()
            FINGERPRINTS[name](c)
        elif name == "tf2_msgs/TFMessage":
            list(tf_transforms(c))

    for d in cases:
        try:
            use(d)
        except CdrError:
            pass


@pytest.mark.parametrize("header", [b"\0\7\0\0", b"\0\3\0\0", b"\1\1\0\0", b"\0\1"])
def test_unsupported_encapsulation(header):
    with pytest.raises(CdrError):
        Cursor(header, 0, len(header))


@pytest.mark.parametrize(("p", "why"), [
    ("nope", "no field"), ("header.frame_id", "not a number"), ("pose", "names a message"), ("pose.covariance", "an array"),
    ("pose.covariance[36]", "only 36"), ("pose.pose[0]", "not an array"), ("twist.twist.linear.x.y", "has no fields"), ("a b", "invalid"),
])
def test_bad_paths(p, why):
    with pytest.raises(PathError, match=why):
        path("nav_msgs/msg/Odometry", p)


def test_schema_parser_handles_constants_defaults_bounds_and_comments():
    text = ("uint8 DEBUG=10\nstring NAME = \"a # b\"\nstring<=5 label \"x # y\"\nint32[<=3] few # note\nfloat64[2] two\nInner[] items\n"
            "int64 last 7\n================\nMSG: pkg/Inner\nuint8 a\nstring b\n")
    defs = parse_ros2msg("pkg/Outer", text)
    assert defs["pkg/Outer"] == [("label", "string", None), ("few", "int32", -1), ("two", "float64", 2),
                                 ("items", "pkg/Inner", -1), ("last", "int64", None)]
    c = synth.Cdr().string("hey").put("I", 2).put("i", 5, 6).put("d", 1.0, 2.0).put("I", 2)
    c.put("B", 1).string("q").put("B", 2).string("zz").put("q", 42)
    data = c.done()
    assert compile_path(defs, "pkg/Outer", "last")(data, 0, len(data)) == 42
    assert compile_path(defs, "pkg/Outer", "items[1].a")(data, 0, len(data)) == 2


def test_recursive_schema_is_rejected():
    defs = parse_ros2msg("p/A", "A a\nint32 x\n")
    with pytest.raises(PathError, match="deeply"):
        compile_path(defs, "p/A", "x")
