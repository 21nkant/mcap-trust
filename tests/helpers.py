"""Shared helpers for the test suite."""

from __future__ import annotations

import struct
import tomllib
from pathlib import Path

import synth
from mcap_trust.config import Config, build_config
from mcap_trust.detectors import run_all
from mcap_trust.results import trust_exit
from mcap_trust.scan import scan

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "trust.toml"


def config(text: str = "") -> Config:
    return build_config(tomllib.loads("version = 1\n" + text))


def audit(path, cfg: Config | str | None = None, strict: bool = False):
    """Return (exit code, {check id: Check}, facts)."""
    cfg = config(cfg) if isinstance(cfg, str) else cfg or Config()
    facts = scan(str(path), cfg)
    checks = run_all(facts, cfg)
    return trust_exit(checks, strict), {c.id: c for c in checks}, facts


def write(path, messages, **writer):
    """messages: (topic, type, log_ns, payload[, publish_ns]) tuples."""
    w = synth.Writer(path, **writer)
    for topic, typ, log, payload, *pub in messages:
        w.message(w.channel(topic, typ), log, payload, *pub)
    w.close()
    return path


def patch(path, offset: int, data: bytes) -> None:
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(data)


def find(path, op: int, nth: int = 0) -> int:
    return synth._find(Path(path).read_bytes(), op, nth)


def record(op: int, body: bytes) -> bytes:
    return struct.pack("<BQ", op, len(body)) + body
