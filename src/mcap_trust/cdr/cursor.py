"""Bounds-checked reader for plain CDR (XCDR1), the encoding rosbag2 stores by default."""

from __future__ import annotations

import struct


class CdrError(ValueError):
    """The payload is not plain CDR, or is shorter than its type requires."""


LE = {c: struct.Struct("<" + c) for c in "bBhHiIqQfd"}
BE = {c: struct.Struct(">" + c) for c in "bBhHiIqQfd"}
STAMP_LE, STAMP_BE = struct.Struct("<iI"), struct.Struct(">iI")


class Cursor:
    """Reads [start, end) of buf. Alignment is relative to the byte after the 4-byte encapsulation."""

    __slots__ = ("buf", "pos", "origin", "end", "fmt", "little")

    def __init__(self, buf, start: int, end: int):
        if end - start < 4:
            raise CdrError("payload is shorter than the CDR header")
        kind = buf[start + 1]
        if buf[start] != 0 or kind > 1:
            raise CdrError(f"unsupported CDR representation 0x{buf[start]:02x}{kind:02x}")
        self.little = kind == 1
        self.fmt = LE if self.little else BE
        self.buf, self.end = buf, end
        self.pos = self.origin = start + 4

    def align(self, n: int) -> None:
        self.pos += -(self.pos - self.origin) % n

    def skip(self, n: int) -> None:
        self.pos += n
        if self.pos > self.end:
            raise CdrError("payload ended early")

    def read(self, code: str):
        s = self.fmt[code]
        n = s.size
        p = self.pos + (-(self.pos - self.origin) % n)
        if p + n > self.end:
            raise CdrError("payload ended early")
        self.pos = p + n
        return s.unpack_from(self.buf, p)[0]

    def u32(self) -> int:
        return self.read("I")

    def stamp(self) -> int:
        """builtin_interfaces/Time as integer nanoseconds."""
        self.align(4)
        p = self.pos
        if p + 8 > self.end:
            raise CdrError("payload ended early")
        sec, nsec = (STAMP_LE if self.little else STAMP_BE).unpack_from(self.buf, p)
        self.pos = p + 8
        return sec * 1_000_000_000 + nsec

    def string(self) -> bytes:
        n = self.u32()
        p = self.pos
        self.skip(n)
        return bytes(self.buf[p : p + n]).rstrip(b"\0")

    def skip_string(self) -> None:
        self.skip(self.u32())
