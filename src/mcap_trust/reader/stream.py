"""Bounded, sequential MCAP reader.

Never loads an index. At any moment it holds one read window (at least 4 MiB, or
one chunk record) plus one decompressed chunk. It keeps going past a chunk that is
damaged but correctly framed, and stops with an exact offset when framing is lost.
"""

from __future__ import annotations

import os
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field

import lz4.frame
import zstandard

from . import records as R
from .records import MAGIC, REC, Limits, MalformedRecord, chunk_key

BLOCK = 4 * R.MiB
MAX_EXAMPLES = 20
_RUN_OPS = frozenset((R.HEADER, R.SCHEMA, R.CHANNEL, R.MESSAGE, R.MESSAGE_INDEX, R.METADATA))
_CONTAINER_OPS = frozenset((R.CHUNK, R.ATTACHMENT))


@dataclass(slots=True)
class CrcTally:
    """How many CRCs of one kind matched, mismatched, or were absent (stored as 0)."""

    valid: int = 0
    corrupt: int = 0
    unverified: int = 0

    @property
    def state(self) -> str:
        if self.corrupt:
            return "corrupt"
        if self.unverified:
            return "unverified"
        return "valid" if self.valid else "absent"


@dataclass(slots=True)
class IntegrityFacts:
    size: int = 0
    structure: str = "valid"  # valid | truncated | corrupt
    damage: list[dict] = field(default_factory=list)
    damage_total: int = 0
    limits_hit: list[dict] = field(default_factory=list)
    limits_total: int = 0
    crc: dict[str, CrcTally] = field(
        default_factory=lambda: {k: CrcTally() for k in ("chunk", "attachment", "data_section", "summary")}
    )
    crc_errors: list[dict] = field(default_factory=list)
    data_section_complete: bool = False
    footer_present: bool = False
    last_valid_offset: int = 0
    last_valid_log_time_ns: int | None = None
    chunks: int = 0
    chunks_lost: int = 0  # present but damaged, so their messages were not read
    chunk_indexes: int = 0
    # Order-independent sums over (offset, length, times, sizes), so an index can be checked
    # against the real chunks without retaining either.
    chunk_digest: int = 0
    index_digest: int = 0
    index_unread: int = 0  # chunk indexes skipped by a cap
    skipped_records: int = 0  # not read because of a cap; their definitions may be missing
    unchunked_messages: int = 0
    attachments: int = 0
    unknown_records: int = 0
    stats_message_count: int | None = None
    stats_chunk_count: int | None = None

    @property
    def index_state(self) -> str:
        if self.index_unread:
            return "unverified"
        if self.chunk_indexes > self.chunks or (self.chunk_indexes == self.chunks and self.chunk_digest != self.index_digest):
            return "invalid"
        if self.chunks and self.chunk_indexes == self.chunks and not self.unchunked_messages:
            return "indexed"
        return "partial" if self.chunk_indexes else "unindexed"

    def add_damage(self, kind: str, offset: int, message: str, **extra) -> None:
        self.damage_total += 1
        if kind == "corrupt" or self.structure == "valid":
            self.structure = kind
        if len(self.damage) < MAX_EXAMPLES:
            self.damage.append({"kind": kind, "offset": offset, "message": message, **extra})

    def add_crc_error(self, section: str, offset: int, stored: int, computed: int, **extra) -> None:
        self.crc[section].corrupt += 1
        if len(self.crc_errors) < MAX_EXAMPLES:
            self.crc_errors.append(
                {"section": section, "offset": offset, "stored": f"{stored:08x}", "computed": f"{computed:08x}", **extra}
            )

    def add_limit(self, limit: str, offset: int, message: str, skipped: bool = True, **extra) -> None:
        self.limits_total += 1
        self.skipped_records += skipped
        if len(self.limits_hit) < MAX_EXAMPLES:
            self.limits_hit.append({"limit": limit, "offset": offset, "message": message, **extra})


class _Window:
    """Forward-only view of the file with an optional running CRC of consumed bytes.

    One buffer is reused for the whole scan, because allocating megabytes per chunk costs
    more than reading them. Only [pos, end) holds file data; anything past `end` is stale.
    """

    __slots__ = ("_f", "size", "buf", "pos", "end", "base", "crc", "crc_on", "ceiling")

    def __init__(self, f, size: int, ceiling: int):
        self._f, self.size, self.ceiling = f, size, ceiling
        self.buf = memoryview(bytearray(max(1, min(size, BLOCK))))
        self.pos, self.end, self.base = 0, 0, 0
        self.crc, self.crc_on = 0, True

    @property
    def offset(self) -> int:
        return self.base + self.pos

    def fill(self, n: int) -> bool:
        """Make n unread bytes available. If the file ends first, make the rest available and return False."""
        have = self.end - self.pos
        if have >= n:
            return True
        if n > self.ceiling:  # callers check their caps first; this is the backstop
            raise RuntimeError(f"refusing to buffer {n} bytes (ceiling {self.ceiling})")
        need = min(n, self.size - self.offset)
        rest = self.buf[self.pos : self.end]
        if need > len(self.buf):
            self.buf = memoryview(bytearray(min(need + BLOCK, self.size - self.offset)))
        self.buf[:have] = rest
        self.base, self.pos, self.end = self.offset, 0, have
        limit = min(len(self.buf), self.size - self.base)
        while self.end < limit:
            got = self._f.readinto(self.buf[self.end : limit])
            if not got:
                break
            self.end += got
        return self.end >= n

    def peek(self, n: int) -> bytes:
        return bytes(self.buf[self.pos : min(self.pos + n, self.end)])

    def advance(self, n: int) -> None:
        if self.crc_on:
            self.crc = zlib.crc32(self.buf[self.pos : self.pos + n], self.crc)
        self.pos += n

    def stream(self, n: int, crc: int = 0) -> int:
        """Consume n bytes in blocks, returning their CRC. Used for records we never retain."""
        while n > 0:
            if self.pos >= self.end and not self.fill(min(n, BLOCK)):
                raise OSError(f"file shrank while reading at offset {self.offset}")
            take = min(n, self.end - self.pos)
            crc = zlib.crc32(self.buf[self.pos : self.pos + take], crc)
            self.advance(take)
            n -= take
        return crc


def _check_zstd_frames(data) -> None:
    """Walk frame and block headers to prove that every frame is complete.

    The decoder hands out all bytes of a frame whose tail (last block or checksum) is
    missing without complaint, so a matching output size does not prove an intact input.
    """
    pos, end = 0, len(data)
    while pos < end:
        if end - pos < 5:
            raise ValueError("zstd data ends inside a frame header")
        magic = R.U32.unpack_from(data, pos)[0]
        if magic & 0xFFFFFFF0 == 0x184D2A50:  # skippable frame
            if end - pos < 8:
                raise ValueError("zstd data ends inside a frame header")
            pos += 8 + R.U32.unpack_from(data, pos + 4)[0]
        elif magic == 0xFD2FB528:
            flags = data[pos + 4]
            single = flags >> 5 & 1
            pos += 5 + (not single) + (0, 1, 2, 4)[flags & 3] + ((1 if single else 0), 2, 4, 8)[flags >> 6]
            last = False
            while not last:
                if pos + 3 > end:
                    raise ValueError("zstd frame is cut before its last block")
                head = data[pos] | data[pos + 1] << 8 | data[pos + 2] << 16
                last, kind = bool(head & 1), head >> 1 & 3
                if kind == 3:
                    raise ValueError("zstd frame has a reserved block type")
                pos += 3 + (1 if kind == 1 else head >> 3)
            pos += 4 if flags & 4 else 0
        else:
            raise ValueError("data does not start with a zstd frame")
        if pos > end:
            raise ValueError("zstd frame is incomplete")


def _decompress(kind: str, data: memoryview, size: int, scratch):
    """Decompress whole frames to exactly `size` bytes without ever producing more than size + 1."""
    if not len(data):
        if size:
            raise ValueError(f"no data, expected {size} bytes")
        return data
    if kind == "zstd":
        _check_zstd_frames(data)
        view, got = scratch(size + 1), 0
        dctx = zstandard.ZstdDecompressor(max_window_size=1 << 27)
        with dctx.stream_reader(data, read_across_frames=True) as r:
            while got <= size:
                n = r.readinto(view[got:])
                if not n:
                    break
                got += n
        if got != size:
            raise ValueError(f"decompressed to {'more than ' if got > size else ''}{min(got, size)} bytes, expected {size}")
        return view[:size]
    out, rest = [], data
    left = size + 1
    complete = False
    while len(rest) and left > 0:
        d = lz4.frame.LZ4FrameDecompressor()
        piece = d.decompress(rest, max_length=left)
        out.append(piece)
        left -= len(piece)
        complete = d.eof
        if not complete:
            break
        rest = d.unused_data or b""
    result = out[0] if len(out) == 1 else b"".join(out)
    if len(result) != size:
        raise ValueError(f"lz4 data does not decompress to the declared {size} bytes")
    if not complete:
        raise ValueError("lz4 frame is incomplete")
    return result


class McapReader:
    """Iterate `segments()`; read `integrity` afterwards."""

    def __init__(self, path: str | os.PathLike, limits: Limits | None = None):
        self.path = os.fspath(path)
        self.limits = limits or Limits()
        self.integrity = IntegrityFacts()
        self._out = memoryview(bytearray(0))

    def _scratch(self, n: int) -> memoryview:
        """Reusable decompression buffer, replaced only when a larger chunk needs it."""
        if n > len(self._out):
            self._out = memoryview(bytearray(n))
        return self._out[:n]

    def segments(self) -> Iterator[tuple[object, int, int, int, str]]:
        """Yield (buffer, start, end, file_offset, section) runs of complete records.

        `section` is "data", "chunk" or "summary".

        Buffers are only valid until the next iteration.
        """
        with open(self.path, "rb", buffering=0) as f:
            size = os.fstat(f.fileno()).st_size
            self.integrity.size = size
            ended, data_crc_unset = self._probe_tail(f, size)
            f.seek(0)
            lim = self.limits
            w = _Window(f, size, max(lim.max_compressed_chunk, lim.max_decompressed_chunk, lim.max_record, BLOCK) + 4096)
            w.crc_on = not data_crc_unset
            yield from self._data(w, ended)

    # -- setup -----------------------------------------------------------------

    def _probe_tail(self, f, size: int) -> tuple[bool, bool]:
        """Return (file ends in magic, data_section_crc is known to be 0)."""
        tail_len = 8 + 9 + 20
        if size < 8 + tail_len:
            return False, False
        f.seek(size - tail_len)
        tail = f.read(tail_len)
        if len(tail) != tail_len or tail[-8:] != MAGIC:
            return False, False
        op, ln = REC.unpack_from(tail, 0)
        if op != R.FOOTER or ln != 20:
            return True, False
        summary_start = R.FOOTER_BODY.unpack_from(tail, 9)[0]
        at = (summary_start or size - tail_len) - 13
        if not 8 <= at <= size - tail_len - 13:
            return True, False
        f.seek(at)
        rec = f.read(13)
        if len(rec) != 13 or REC.unpack_from(rec, 0) != (R.DATA_END, 4):
            return True, False
        return True, R.U32.unpack_from(rec, 9)[0] == 0

    # -- data section ----------------------------------------------------------

    def _data(self, w: _Window, ended: bool):
        facts, limits = self.integrity, self.limits
        w.fill(8)
        head = w.peek(8)
        if head != MAGIC:
            if MAGIC.startswith(head):
                facts.add_damage("truncated", 0, f"file is only {len(head)} bytes long")
            else:
                facts.add_damage("corrupt", 0, "missing MCAP magic bytes; this is not an MCAP file or its start is damaged")
            return
        w.advance(8)
        facts.last_valid_offset = 8
        first = True
        while True:
            off = w.offset
            if not w.fill(9):
                facts.add_damage("truncated", off, "file ends without DataEnd and Footer records")
                return
            op, ln = REC.unpack_from(w.buf, w.pos)
            if ln > w.size - off - 9:
                self._overrun(w, op, ln, off, ended)
                return
            if op == 0:
                facts.add_damage("corrupt", off, "invalid opcode 0x00; the rest of the file cannot be framed")
                return
            if first and op != R.HEADER:
                facts.add_damage("corrupt", off, "first record is not a Header")
            first = False
            if op == R.CHUNK:
                yield from self._chunk(w, off, ln)
            elif op == R.ATTACHMENT:
                self._attachment(w, off, ln)
            elif op == R.DATA_END:
                if ln != 4:  # the spec forbids extending DataEnd
                    facts.add_damage("corrupt", off, f"DataEnd record is {ln} bytes long, expected 4")
                    return
                w.fill(13)
                stored = R.U32.unpack_from(w.buf, w.pos + 9)[0]
                self._check_crc("data_section", off, stored, w.crc if w.crc_on else None)
                w.advance(9 + ln)
                facts.data_section_complete = True
                facts.last_valid_offset = w.offset
                yield from self._summary(w)
                return
            elif op == R.FOOTER:
                facts.add_damage("corrupt", off, "Footer found before DataEnd")
                return
            elif op not in _RUN_OPS:
                facts.unknown_records += 1
                w.stream(9 + ln)
            elif ln > limits.max_record:
                facts.add_limit("max_record", off, f"{ln} byte record exceeds the {limits.max_record} byte cap")
                w.stream(9 + ln)
                facts.last_valid_offset = w.offset
            else:
                w.fill(9 + ln)
                buf, start = w.buf, w.pos
                p, n = start + 9 + ln, w.end
                while p + 9 <= n:
                    op, ln = REC.unpack_from(buf, p)
                    if op not in _RUN_OPS or ln > limits.max_record or p + 9 + ln > n:
                        break
                    p += 9 + ln
                yield buf, start, p, off, "data"
                w.advance(p - start)
                facts.last_valid_offset = w.offset

    def _overrun(self, w: _Window, op: int, ln: int, off: int, ended: bool) -> None:
        """A record claims more bytes than the file has: a crash cut, or a garbage length?"""
        left = w.size - off - 9
        reason = None
        if ended:
            reason = "the file is finalized, so the length field is garbage"
        elif not 0 < op <= R.DATA_END:
            reason = f"opcode 0x{op:02x} is not valid here"
        elif op not in _CONTAINER_OPS and ln > 0xFFFFFFFF:
            reason = "the length is implausible for this record type"
        elif op == R.CHUNK:
            w.fill(9 + min(left, 128))
            try:
                head, _, _, _, _, _, comp_len = self._chunk_header(w.buf, w.pos + 9, w.pos + 9 + min(left, 128))
                if head + comp_len > ln or ln - head - comp_len > 4096:
                    reason = "the chunk's inner and outer lengths disagree"
            except MalformedRecord:
                if left >= 128:
                    reason = "the chunk header is malformed"
        kind = "corrupt" if reason else "truncated"
        what = f"record 0x{op:02x} declares {ln} bytes but only {left} remain"
        self.integrity.add_damage(kind, off, f"{what}: {reason or 'the file was cut mid-record'}")

    @staticmethod
    def _chunk_header(buf, pos: int, end: int):
        """Return (header_len, start, end, uncompressed_size, crc, compression, compressed_len)."""
        base = pos
        if pos + R.CHUNK_FIXED.size > end:
            raise MalformedRecord("chunk header too short")
        t0, t1, usize, crc, n = R.CHUNK_FIXED.unpack_from(buf, pos)
        pos += R.CHUNK_FIXED.size
        if n > 32 or pos + n + 8 > end:
            raise MalformedRecord("chunk compression field is malformed")
        comp = bytes(buf[pos : pos + n]).decode("utf-8", "replace")
        pos += n
        return pos + 8 - base, t0, t1, usize, crc, comp, R.U64.unpack_from(buf, pos)[0]

    def _chunk(self, w: _Window, off: int, ln: int):
        facts, limits = self.integrity, self.limits
        facts.chunks += 1
        w.fill(9 + min(ln, 128))
        try:
            head, t0, t1, usize, stored, comp, clen = self._chunk_header(w.buf, w.pos + 9, w.pos + 9 + min(ln, 128))
            if head + clen > ln:
                raise MalformedRecord("chunk data runs past the chunk record")
            if comp == "" and usize != clen:
                raise MalformedRecord("uncompressed chunk sizes disagree")
        except MalformedRecord as e:
            facts.add_damage("corrupt", off, f"damaged chunk skipped: {e}")
            facts.chunks_lost += 1
            w.stream(9 + ln)
            return
        facts.chunk_digest += chunk_key(off, 9 + ln, t0, t1, comp, clen, usize)
        lost = {"start_ns": t0, "end_ns": t1}
        over = None
        if clen > limits.max_compressed_chunk and comp:
            over = ("max_compressed_chunk", clen, limits.max_compressed_chunk)
        elif usize > limits.max_decompressed_chunk:
            over = ("max_decompressed_chunk", usize, limits.max_decompressed_chunk)
        if over:
            if comp == "zstd":
                at = w.pos + 9 + head
                try:
                    real = zstandard.frame_content_size(w.buf[at : at + min(clen, 18)])
                except zstandard.ZstdError:
                    real = -2
                if real == -2 or (real > 0 and real > usize):
                    facts.add_damage("corrupt", off, "damaged chunk skipped: declared size contradicts its zstd frame", **lost)
                    facts.chunks_lost += 1
                    w.stream(9 + ln)
                    return
            facts.add_limit(over[0], off, f"chunk skipped: {over[1]} bytes exceeds the {over[2]} byte cap", **lost)
            w.stream(9 + ln)
            facts.last_valid_offset = w.offset
            return
        if comp not in ("", "zstd", "lz4"):
            facts.add_limit("compression", off, f"chunk skipped: unsupported compression {comp!r}", **lost)
            w.stream(9 + ln)
            facts.last_valid_offset = w.offset
            return
        # Buffer only the validated part. Anything after it is a permitted record extension.
        w.fill(9 + head + clen)
        a = w.pos + 9 + head
        data = w.buf[a : a + clen]
        good = True
        if comp:
            try:
                data = _decompress(comp, data, usize, self._scratch)
            except (ValueError, RuntimeError, EOFError, zstandard.ZstdError) as e:
                facts.add_damage("corrupt", off, f"damaged chunk skipped: {comp} error: {e}", **lost)
                good = False
        if good:
            good = self._check_crc("chunk", off, stored, zlib.crc32(data) if stored else None, **lost)
        if good:
            yield data, 0, len(data), off, "chunk"
        else:
            facts.chunks_lost += 1
        w.advance(9 + head + clen)
        w.stream(ln - head - clen)
        if good:
            facts.last_valid_offset = w.offset

    def _attachment(self, w: _Window, off: int, ln: int) -> None:
        """Check an attachment while streaming it, so neither names nor data are ever retained."""
        facts = self.integrity
        facts.attachments += 1
        w.advance(9)
        left, crc = ln, 0

        def take(n: int) -> None:
            nonlocal left, crc
            if n + 4 > left:  # the CRC must still fit
                raise MalformedRecord("a field runs past the record")
            crc = w.stream(n, crc)
            left -= n

        def length(s) -> int:
            if s.size + 4 > left:
                raise MalformedRecord("record too short")
            w.fill(s.size)
            n = s.unpack_from(w.buf, w.pos)[0]
            take(s.size)
            return n

        try:
            take(16)  # log_time, create_time
            take(length(R.U32))  # name
            take(length(R.U32))  # media_type
            take(length(R.U64))  # data
        except MalformedRecord as e:
            facts.add_damage("corrupt", off, f"damaged attachment skipped: {e}")
            w.stream(left)
            return
        w.fill(4)
        stored = R.U32.unpack_from(w.buf, w.pos)[0]
        w.stream(left)
        if self._check_crc("attachment", off, stored, crc):
            facts.last_valid_offset = w.offset

    def _check_crc(self, section: str, off: int, stored: int, computed: int | None, **extra) -> bool:
        if stored == 0 or computed is None:
            self.integrity.crc[section].unverified += 1
            return True
        if stored == computed:
            self.integrity.crc[section].valid += 1
            return True
        self.integrity.add_crc_error(section, off, stored, computed, **extra)
        return False

    # -- summary section -------------------------------------------------------

    def _summary(self, w: _Window):
        facts, limits = self.integrity, self.limits
        begin = w.offset
        w.crc, w.crc_on = 0, True
        seen = False
        offsets_at = 0  # where the summary offset section really starts
        while True:
            off = w.offset
            if not w.fill(9):
                facts.add_damage("truncated", off, "file ends before the Footer; the data section itself is complete")
                return
            op, ln = REC.unpack_from(w.buf, w.pos)
            if ln > w.size - off - 9:
                kind = "truncated" if 0 < op <= R.DATA_END and ln < 1 << 32 else "corrupt"
                facts.add_damage(kind, off, f"summary record 0x{op:02x} runs past the end of the file")
                return
            if op == R.FOOTER:
                if ln != 20:
                    facts.add_damage("corrupt", off, "Footer has the wrong length")
                    return
                w.fill(29)
                start, offsets, stored = R.FOOTER_BODY.unpack_from(w.buf, w.pos + 9)
                if start != begin and (start or seen):
                    facts.add_damage("corrupt", off, f"Footer says the summary starts at {start}, but it starts at {begin}")
                # Writers may also point an empty section at the Footer itself.
                if offsets != offsets_at and (offsets_at or offsets != off):
                    facts.add_damage("corrupt", off, f"Footer says the summary offset section starts at {offsets}, "
                                     + (f"but it starts at {offsets_at}" if offsets_at else "but there is none"))
                # The bytes covered are known from the layout, so a wrong pointer cannot hide a bad CRC.
                self._check_crc("summary", off, stored, zlib.crc32(w.buf[w.pos : w.pos + 25], w.crc))
                w.advance(29)
                facts.footer_present = True
                break
            seen = True
            if op == 0:
                facts.add_damage("corrupt", off, "invalid opcode 0x00 in the summary section")
                return
            if op == R.SUMMARY_OFFSET:
                offsets_at = offsets_at or off
            elif offsets_at and op < 0x80:
                facts.add_damage("corrupt", off, f"record 0x{op:02x} follows the summary offset section")
            if ln > limits.max_record:
                facts.index_unread += op == R.CHUNK_INDEX
                facts.add_limit("max_record", off, f"{ln} byte summary record exceeds the {limits.max_record} byte cap")
                w.stream(9 + ln)
                continue
            w.fill(9 + ln)
            if op in (R.SCHEMA, R.CHANNEL):
                yield w.buf, w.pos, w.pos + 9 + ln, off, "summary"
            elif op == R.CHUNK_INDEX:
                facts.chunk_indexes += 1
                try:
                    facts.index_digest += R.parse_chunk_index(w.buf, w.pos + 9, w.pos + 9 + ln)
                except MalformedRecord as e:
                    facts.add_damage("corrupt", off, f"malformed chunk index: {e}")
            elif op == R.STATISTICS and ln >= R.STATS_FIXED.size:
                s = R.STATS_FIXED.unpack_from(w.buf, w.pos + 9)
                facts.stats_message_count, facts.stats_chunk_count = s[0], s[5]
            w.advance(9 + ln)
        w.fill(8)
        tail = w.peek(8)
        if tail != MAGIC:
            kind = "truncated" if MAGIC.startswith(tail) else "corrupt"
            facts.add_damage(kind, w.offset, "closing magic bytes are missing or damaged")
            return
        w.advance(8)
        facts.last_valid_offset = w.offset
        if w.offset != w.size:
            facts.add_damage("corrupt", w.offset, f"{w.size - w.offset} unexpected bytes after the closing magic")
