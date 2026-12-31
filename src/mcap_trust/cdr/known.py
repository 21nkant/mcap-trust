"""Hand-written extractors for the message types the trust detectors understand."""

from __future__ import annotations

from xxhash import xxh3_128_intdigest

from .cursor import Cursor


def normalize_type(name: str) -> str:
    """sensor_msgs/msg/Image -> sensor_msgs/Image."""
    parts = name.replace("::", "/").split("/")
    return f"{parts[0]}/{parts[-1]}" if len(parts) == 3 and parts[1] == "msg" else name


SENSOR_TYPES = frozenset(
    f"sensor_msgs/{t}" for t in ("Image", "CompressedImage", "LaserScan", "PointCloud2", "Imu")
)
HEADER_TYPES = SENSOR_TYPES | {"nav_msgs/Odometry", "geometry_msgs/TwistStamped"}

# Fingerprints take a cursor positioned just after std_msgs/Header and return a
# hashable value covering measurement content only, so a driver that re-stamps an
# old frame still produces the same value.


def _blob(c: Cursor) -> int:
    n = c.u32()
    p = c.pos
    c.skip(n)
    return xxh3_128_intdigest(c.buf[p : p + n])


def _image(c: Cursor):
    height, width = c.u32(), c.u32()
    encoding = c.string()
    c.skip(1)  # is_bigendian
    c.u32()  # step
    return height, width, encoding, _blob(c)


def _compressed_image(c: Cursor):
    return c.string(), _blob(c)


def _laser_scan(c: Cursor):
    c.align(4)
    c.skip(28)  # angles, timing, range limits: seven float32
    n = c.u32()
    p = c.pos
    c.skip(4 * n)
    m = c.u32()
    q = c.pos
    c.skip(4 * m)
    return n, xxh3_128_intdigest(c.buf[p : p + 4 * n]), xxh3_128_intdigest(c.buf[q : q + 4 * m])


def _point_cloud(c: Cursor):
    height, width = c.u32(), c.u32()
    for _ in range(c.u32()):
        c.skip_string()
        c.u32()  # offset
        c.skip(1)  # datatype
        c.u32()  # count
    c.skip(1)  # is_bigendian
    step = c.u32()
    c.u32()  # row_step
    return height, width, step, _blob(c)


def _imu(c: Cursor):
    c.align(8)
    p = c.pos
    c.skip(28 * 8)  # quaternion, covariance, gyro, covariance, acceleration
    b = c.buf
    return bytes(b[p : p + 32]), bytes(b[p + 104 : p + 128]), bytes(b[p + 200 : p + 224])


FINGERPRINTS = {
    "sensor_msgs/Image": _image,
    "sensor_msgs/CompressedImage": _compressed_image,
    "sensor_msgs/LaserScan": _laser_scan,
    "sensor_msgs/PointCloud2": _point_cloud,
    "sensor_msgs/Imu": _imu,
}


def odometry_twist(c: Cursor) -> tuple[float, ...]:
    """Six twist components. Cursor just after the Header."""
    c.skip_string()  # child_frame_id
    c.align(8)
    c.skip((7 + 36) * 8)  # pose and covariance
    return tuple(c.read("d") for _ in range(6))


def tf_transforms(c: Cursor):
    """Yield (stamp_ns, parent, child) for tf2_msgs/TFMessage."""
    for _ in range(c.u32()):
        stamp = c.stamp()
        parent, child = c.string(), c.string()
        c.align(8)
        c.skip(56)
        yield stamp, parent.lstrip(b"/"), child.lstrip(b"/")
