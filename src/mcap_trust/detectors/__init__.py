"""Recording-trust detectors: pure functions from (ScanFacts, Config) to Check results.

Policy: what the file proves, or what the config declares, can fail. What we merely
infer from an unconfigured recording only warns.
"""

from __future__ import annotations

from ..config import Config
from ..facts import ScanFacts
from ..results import Check
from . import clock, integrity, recording, stale, timing, topics


def run_all(facts: ScanFacts, cfg: Config) -> list[Check]:
    out: list[Check] = []
    for module in (integrity, recording, topics, stale, timing, clock):
        out += module.run(facts, cfg)
    return out
