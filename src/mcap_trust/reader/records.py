"""MCAP record constants, resource limits and small record parsers."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from xxhash import xxh3_128_intdigest

MAGIC = b"\x89MCAP0\r\n"

HEADER, FOOTER, SCHEMA, CHANNEL, MESSAGE = 0x01, 0x02, 0x03, 0x04, 0x05
CHUNK, MESSAGE_INDEX, CHUNK_INDEX, ATTACHMENT = 0x06, 0x07, 0x08, 0x09
ATTACHMENT_INDEX, STATISTICS, METADATA = 0x0A, 0x0B, 0x0C
METADATA_INDEX, SUMMARY_OFFSET, DATA_END = 0x0D, 0x0E, 0x0F

REC = struct.Struct("<BQ")
MSG = struct.Struct("<HIQQ")
U16 = struct.Struct("<H")
U32 = struct.Struct("<I")
U64 = struct.Struct("<Q")
CHUNK_FIXED = struct.Struct("<QQQII")  # start, end, uncompressed_size, crc, len(compression)
FOOTER_BODY = struct.Struct("<QQI")
INDEX_FIXED = struct.Struct("<QQQQI")  # start, end, chunk offset, chunk length, len(message index map)
STATS_FIXED = struct.Struct("<QHIIII")

MiB = 1024 * 1024


class MalformedRecord(ValueError):
    """A record's content contradicts its own lengths."""


@dataclass(frozen=True, slots=True)
class Limits:
    """Independent caps. Exceeding one makes the result inconclusive, never a pass."""

    max_compressed_chunk: int = 256 * MiB
    max_decompressed_chunk: int = 512 * MiB
    max_record: int = 256 * MiB
    max_schema_bytes: int = 64 * MiB
    max_tf_edges: int = 4096
    max_events: int = 10_000
    max_signal_samples: int = 200_000


def read_string(buf, pos: int, end: int) -> tuple[str, int]:
    if pos + 4 > end:
        raise MalformedRecord("string length runs past the record")
    n = U32.unpack_from(buf, pos)[0]
    pos += 4
    if pos + n > end:
        raise MalformedRecord("string runs past the record")
    return bytes(buf[pos : pos + n]).decode("utf-8", "replace"), pos + n


@dataclass(frozen=True, slots=True)
class Schema:
    id: int
    name: str
    encoding: str
    data: bytes

    @property
    def digest(self) -> int:
        return _digest((self.name.encode(), self.encoding.encode(), self.data))


@dataclass(frozen=True, slots=True)
class Channel:
    id: int
    schema_id: int
    topic: str
    encoding: str
    metadata: dict = field(hash=False)

    @property
    def digest(self) -> int:
        """Two records for one ID must be identical; key order in the metadata map does not matter."""
        parts = [str(self.schema_id), self.topic, self.encoding]
        for k in sorted(self.metadata):
            parts += [k, self.metadata[k]]
        return _digest(p.encode() for p in parts)


def _digest(parts) -> int:
    return xxh3_128_intdigest(b"".join(U32.pack(len(p)) + p for p in parts))


def chunk_key(offset: int, length: int, start: int, end: int, compression: str, compressed: int, size: int) -> int:
    return _digest((struct.pack("<QQQQQQ", offset, length, start, end, compressed, size), compression.encode()))


def parse_chunk_index(buf, pos: int, end: int) -> int:
    """Return the chunk_key this index record claims."""
    if pos + INDEX_FIXED.size > end:
        raise MalformedRecord("record too short")
    t0, t1, offset, length, n = INDEX_FIXED.unpack_from(buf, pos)
    pos += INDEX_FIXED.size + n + 8
    if pos > end or n % 10:
        raise MalformedRecord("message index map is malformed")
    comp, pos = read_string(buf, pos, end)
    if pos + 16 > end:
        raise MalformedRecord("record too short")
    return chunk_key(offset, length, t0, t1, comp, U64.unpack_from(buf, pos)[0], U64.unpack_from(buf, pos + 8)[0])


def parse_schema(buf, pos: int, end: int) -> Schema:
    if pos + 2 > end:
        raise MalformedRecord("schema record too short")
    sid = U16.unpack_from(buf, pos)[0]
    name, pos = read_string(buf, pos + 2, end)
    enc, pos = read_string(buf, pos, end)
    if pos + 4 > end:
        raise MalformedRecord("schema record too short")
    n = U32.unpack_from(buf, pos)[0]
    if pos + 4 + n > end:
        raise MalformedRecord("schema data runs past the record")
    return Schema(sid, name, enc, bytes(buf[pos + 4 : pos + 4 + n]))


def parse_channel(buf, pos: int, end: int) -> Channel:
    if pos + 4 > end:
        raise MalformedRecord("channel record too short")
    cid, sid = U16.unpack_from(buf, pos)[0], U16.unpack_from(buf, pos + 2)[0]
    topic, pos = read_string(buf, pos + 4, end)
    enc, pos = read_string(buf, pos, end)
    if pos + 4 > end:
        raise MalformedRecord("channel record too short")
    stop = pos + 4 + U32.unpack_from(buf, pos)[0]
    if stop > end:
        raise MalformedRecord("channel metadata runs past the record")
    pos += 4
    meta = {}
    while pos < stop:
        k, pos = read_string(buf, pos, stop)
        v, pos = read_string(buf, pos, stop)
        meta[k] = v
    return Channel(cid, sid, topic, enc, meta)
