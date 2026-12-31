"""Framing, CRCs, damage classification and resource caps."""

from __future__ import annotations

import os
import struct
import zlib

import pytest
import zstandard
from mcap.reader import make_reader
from mcap.writer import CompressionType
from mcap.writer import Writer as OfficialWriter

import synth
from helpers import audit, config, find, patch, record, write
from mcap_trust.config import Config
from mcap_trust.reader import Limits, McapReader
from mcap_trust.scan import scan

T0 = synth.T0
SMALL = [("/flag", "std_msgs/msg/Bool", T0 + i * 10**8, synth.boolean(i % 2)) for i in range(12)]
CODECS = ["", "zstd", "lz4"]


@pytest.mark.parametrize("codec", CODECS)
@pytest.mark.parametrize("chunked", [True, False])
def test_agrees_with_official_reader(tmp_path, codec, chunked):
    path = tmp_path / "a.mcap"
    synth.Drive(duration=4).write(path, compression=codec, chunked=chunked, data_crc=True, chunk_size=20_000)
    facts = scan(str(path), Config())
    with open(path, "rb") as f:
        counts: dict = {}
        for _, ch, m in make_reader(f, validate_crcs=True).iter_messages():
            counts.setdefault(ch.topic, []).append(m.log_time)
    assert {t: f.count for t, f in facts.topics.items()} == {t: len(v) for t, v in counts.items()}
    assert {t: (f.first_log_ns, f.last_log_ns) for t, f in facts.topics.items()} == {
        t: (min(v), max(v)) for t, v in counts.items()}
    i = facts.integrity
    assert i.structure == "valid" and not facts.damaged
    assert i.crc["data_section"].state == "valid" and i.crc["summary"].state == "valid"
    assert i.last_valid_offset == i.size


@pytest.mark.parametrize("codec", [CompressionType.NONE, CompressionType.ZSTD, CompressionType.LZ4])
def test_reads_official_writer_output(tmp_path, codec):
    path = tmp_path / "o.mcap"
    with open(path, "wb") as f:
        w = OfficialWriter(f, compression=codec, chunk_size=500, enable_data_crcs=True)
        w.start()
        sid = w.register_schema("std_msgs/msg/Bool", "ros2msg", b"bool data")
        cid = w.register_channel("/flag", "cdr", sid)
        for i in range(100):
            w.add_message(cid, T0 + i, synth.boolean(True), T0 + i)
        w.add_attachment(T0, T0, "notes.txt", "text/plain", b"hello")
        w.add_metadata("m", {"a": "b"})
        w.finish()
    code, checks, facts = audit(path)
    assert code == 0 and facts.messages == 100
    crc = facts.integrity.crc
    assert crc["chunk"].valid == facts.integrity.chunks > 1
    assert [crc[k].state for k in ("data_section", "attachment", "summary")] == ["valid"] * 3
    assert checks["MCAP003"].status == "pass"


@pytest.mark.parametrize("shard", range(3))  # shards cover every offset between them
@pytest.mark.parametrize("codec", CODECS)
def test_every_truncation_offset_fails_without_crashing(tmp_path, codec, shard):
    cut = write(tmp_path / "cut.mcap", SMALL, compression=codec, chunk_size=200)
    size = cut.stat().st_size
    assert audit(cut)[0] == 0
    seen = len(SMALL)
    for n in range(size - 1 - shard, -1, -3):  # shrink in place
        os.truncate(cut, n)
        code, checks, facts = audit(cut)
        i = facts.integrity
        assert code == 1 and checks["MCAP001"].status == "fail", n
        assert i.structure == "truncated", (n, i.damage)
        assert i.last_valid_offset <= n
        assert facts.messages <= seen  # a shorter prefix never yields more
        seen = facts.messages
    assert seen == 0


@pytest.mark.parametrize("shard", range(4))
def test_every_single_byte_flip_is_caught(tmp_path, shard):
    bad = write(tmp_path / "bad.mcap", SMALL, chunk_size=200, data_crc=True)
    whole = bad.read_bytes()
    for n in range(shard, len(whole), 4):
        original = whole[n]
        patch(bad, n, bytes([original ^ 0x55]))
        code, _, _ = audit(bad)
        patch(bad, n, bytes([original]))
        # Every byte is covered by the data CRC, the summary CRC, the footer checks or the magic.
        assert code in (1, 4), n


def test_truncated_file_reports_prefix(bags):
    code, checks, facts = audit(bags("crash_cut"))
    i = facts.integrity
    assert code == 1 and i.structure == "truncated" and facts.messages > 1000
    f = checks["MCAP001"].findings[0]
    assert f.evidence["last_valid_offset"] == i.last_valid_offset == f.offset
    assert i.last_valid_log_time_ns == facts.end_ns


def test_chunk_crc_mismatch_skips_only_that_chunk(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL, chunk_size=200)
    total = scan(str(path), Config()).messages
    synth.flip_chunk_byte(path)
    code, checks, facts = audit(path)
    assert code == 1 and checks["MCAP002"].findings[0].evidence["section"] == "chunk"
    assert checks["MCAP001"].status == "pass"
    assert 0 < facts.messages < total and facts.integrity.chunks_lost == 1


@pytest.mark.parametrize("codec", ["zstd", "lz4"])
def test_undecompressable_chunk_is_corrupt(tmp_path, codec):
    path = write(tmp_path / "a.mcap", SMALL, chunk_size=200, compression=codec)
    at = find(path, 6, 1)
    patch(path, at + 9 + 8 * 3 + 4 + 4 + len(codec) + 8, b"\0\0\0\0")  # codec magic number
    code, checks, facts = audit(path)
    assert code == 1 and "error" in checks["MCAP001"].findings[0].message
    assert facts.messages > 0


@pytest.mark.parametrize(("op", "section"), [(15, "data_section"), (2, "summary")])
def test_section_crc_mismatch(tmp_path, op, section):
    path = write(tmp_path / "a.mcap", SMALL, data_crc=True)
    at = find(path, op) + 9 + (16 if op == 2 else 0)
    patch(path, at, b"\x01\x02\x03\x04")
    code, checks, facts = audit(path)
    assert code == 1 and facts.integrity.crc[section].state == "corrupt"
    assert checks["MCAP002"].findings[0].evidence["section"] == section


@pytest.mark.parametrize("bad", [False, True])
def test_attachment_crc(tmp_path, bad):
    path = tmp_path / "a.mcap"
    w = synth.Writer(path)
    w.message(w.channel("/flag", "std_msgs/msg/Bool"), T0, synth.boolean(1))
    w.attachment("big.txt", b"x" * 100_000, bad_crc=bad)
    w.close()
    code, _, facts = audit(path)
    assert code == int(bad) and facts.integrity.crc["attachment"].state == ("corrupt" if bad else "valid")


def test_zero_crc_is_unverified_not_failed(bags):
    code, checks, facts = audit(bags("crc_zero"))
    assert code == 0 and facts.integrity.crc["chunk"].state == "unverified"
    assert checks["MCAP002"].status == "not_evaluable"
    assert audit(bags("crc_zero"), "[recording]\nrequire_crc = true")[0] == 4


def test_unindexed_is_valid(bags):
    code, checks, facts = audit(bags("unindexed"))
    assert code == 0 and facts.integrity.structure == "valid" and facts.integrity.index_state == "unindexed"
    assert checks["MCAP003"].status == "warn"
    assert audit(bags("unindexed"), "[recording]\nrequire_index = true")[0] == 1
    assert audit(bags("unindexed"), strict=True)[0] == 1


def test_garbage_length_is_corrupt_not_a_limit(bags):
    code, checks, facts = audit(bags("garbage_length"))
    assert code == 1 and facts.integrity.structure == "corrupt" and not facts.partial
    assert checks["LIMIT001"].status == "pass"


def test_garbage_length_in_an_unfinished_file_is_corrupt(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL, chunk_size=200)
    synth.garbage_length(path)
    synth.truncate(path, 0.9)
    assert audit(path)[2].integrity.structure == "corrupt"


@pytest.mark.parametrize(("codec", "limit"), [("", "max_decompressed_chunk"), ("zstd", "max_decompressed_chunk"),
                                             ("zstd", "max_compressed_chunk"), ("lz4", "max_decompressed_chunk")])
def test_valid_oversized_chunk_is_inconclusive(tmp_path, codec, limit):
    msgs = SMALL[:3] + [("/s", "std_msgs/msg/String", T0 + 10**9, synth.Cdr().string("ab" * 5000).done())]
    path = tmp_path / "a.mcap"
    w = synth.Writer(path, compression=codec, data_crc=True)
    for t, typ, log, data in msgs[:3]:
        w.message(w.channel(t, typ), log, data)
    w.flush()
    w.message(w.channel(*msgs[3][:2]), msgs[3][2], msgs[3][3])
    w.close()
    cap = "5000B" if limit == "max_decompressed_chunk" else "100B"
    if limit == "max_compressed_chunk":  # only the big chunk may exceed the cap
        patch_cfg = config('[limits]\nmax_compressed_chunk = "1B"')
        code, checks, facts = audit(path, patch_cfg)
        assert facts.integrity.limits_hit[0]["limit"] == limit
    else:
        code, checks, facts = audit(path, f'[limits]\n{limit} = "{cap}"')
        assert facts.messages == 3
    assert code == 4 and checks["LIMIT001"].status == "not_evaluable"
    assert facts.integrity.structure == "valid" and facts.integrity.crc["data_section"].state == "valid"


def test_missing_topic_behind_a_limit_is_inconclusive_not_failed(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL)
    cfg = '[limits]\nmax_decompressed_chunk = "10B"\n[topics."/flag"]\nrequired = true'
    code, checks, _ = audit(path, cfg)
    assert code == 4 and checks["TOP001"].status == "not_evaluable"


def test_oversized_unchunked_record_is_skipped(tmp_path):
    big = ("/s", "std_msgs/msg/String", T0 + 1, synth.Cdr().string("x" * 5000).done())
    path = write(tmp_path / "a.mcap", [SMALL[0], big, SMALL[1]], chunked=False)
    code, _, facts = audit(path, '[limits]\nmax_record = "1KiB"')
    assert code == 4 and facts.messages == 2 and facts.integrity.limits_hit[0]["limit"] == "max_record"


def _chunk(usize: int, comp: str, data: bytes, crc: int = 0) -> bytes:
    return record(6, struct.pack("<QQQI", 0, 0, usize, crc) + synth._str(comp) + struct.pack("<Q", len(data)) + data)


def _file(tmp_path, *records: bytes):
    path = tmp_path / "x.mcap"
    path.write_bytes(synth.MAGIC + record(1, synth._str("ros2") + synth._str("t")) + b"".join(records)
                     + record(15, bytes(4)) + record(2, bytes(20)) + synth.MAGIC)
    return path


def test_decompression_bomb_is_bounded(tmp_path):
    bomb = zstandard.compress(bytes(50_000_000))
    path = _file(tmp_path, _chunk(1000, "zstd", bomb))  # lies about its size
    code, _, facts = audit(path)
    assert code == 1 and "more than 1000" in facts.integrity.damage[0]["message"]


def test_zstd_frame_that_contradicts_declared_size_is_corrupt_even_over_the_cap(tmp_path):
    path = _file(tmp_path, _chunk(1 << 40, "zstd", b"not a zstd frame, just noise"))
    code, _, facts = audit(path)
    assert code == 1 and not facts.partial


def test_unknown_compression_is_inconclusive(tmp_path):
    code, _, facts = audit(_file(tmp_path, _chunk(10, "brotli", b"0123456789")))
    assert code == 4 and facts.integrity.limits_hit[0]["limit"] == "compression"


def test_unknown_opcodes_are_ignored(tmp_path):
    assert audit(_file(tmp_path, record(0x80, b"private"), record(0x20, b"future")))[0] == 0


def test_zero_filled_tail_is_corrupt(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL, chunk_size=200)
    synth.truncate(path, 0.5)
    with open(path, "ab") as f:
        f.write(bytes(4096))
    assert audit(path)[2].integrity.structure in ("corrupt", "truncated")
    assert audit(path)[0] == 1


@pytest.mark.parametrize("data", [b"", b"\x89MC", b"SQLite format 3\0" * 10, b"\x89MCAP1\r\n" + bytes(50)])
def test_not_an_mcap(tmp_path, data):
    path = tmp_path / "a.mcap"
    path.write_bytes(data)
    assert audit(path)[0] == 1


def test_trailing_bytes_are_flagged(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL)
    with open(path, "ab") as f:
        f.write(b"extra")
    assert audit(path)[2].integrity.structure == "corrupt"


def test_statistics_mismatch_is_flagged(tmp_path):
    path = write(tmp_path / "a.mcap", SMALL, crc=False)
    patch(path, find(path, 11) + 9, struct.pack("<Q", 99))
    code, checks, _ = audit(path)
    assert code == 1 and "99" in checks["MCAP001"].findings[0].message


def test_message_for_undefined_channel_is_corrupt(tmp_path):
    raw = record(5, struct.pack("<HIQQ", 9, 0, 1, 1) + b"abcd")
    code, _, facts = audit(_file(tmp_path, _chunk(len(raw), "", raw, zlib.crc32(raw))))
    assert code == 1 and facts.orphan_messages == 1


@pytest.mark.parametrize("codec", CODECS)
def test_chunks_larger_than_the_read_window(tmp_path, codec):
    """The window must grow, slide and be reused without exposing stale bytes."""
    path = tmp_path / "big.mcap"
    w = synth.Writer(path, compression=codec, chunk_size=1, data_crc=True)
    cid = w.channel("/s", "std_msgs/msg/String")
    sizes = [10, 6_000_000, 100, 9_000_000, 3_000_000, 1, 5_000_000]
    for i, n in enumerate(sizes):
        w.message(cid, T0 + i, synth.Cdr().blob(bytes([i]) * n).done())
    w.close()
    _, _, facts = audit(path)
    assert not facts.damaged and facts.messages == len(sizes)
    assert facts.topics["/s"].bytes == sum(sizes) + 8 * len(sizes)
    assert facts.integrity.crc["chunk"].valid == len(sizes) and facts.integrity.crc["data_section"].state == "valid"


def test_reader_never_retains_more_than_its_window(bags):
    """Segments are views of the current window or chunk, not accumulated copies."""
    r = McapReader(bags("clean"), Limits())
    biggest = max(len(buf) for buf, *_ in r.segments())
    assert biggest <= 4 * 1024 * 1024 + 256 * 1024
