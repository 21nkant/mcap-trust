"""(b) Silent recorder stops: whole recording, single topics, and recorder-wide stalls."""

from __future__ import annotations

from ..config import Config, TopicRule
from ..events import blockers
from ..facts import SEC, ScanFacts
from ..results import FAIL, WARN, Check

TAIL_FLOOR = 2 * SEC


def _s(ns: float) -> str:
    return f"{ns / SEC:.2f}s"


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    whole = Check("REC001", "Recording covers the expected run")
    if cfg.min_duration is None and cfg.end_event is None:
        whole.skip("a cleanly closed file cannot show it ended early; set recording.min_duration or recording.end_event")
    elif facts.partial:
        whole.skip("part of the file was skipped", True)
    else:
        if cfg.min_duration is not None and facts.duration_ns < cfg.min_duration:
            whole.add(FAIL, f"recording lasts {_s(facts.duration_ns)}, expected at least {_s(cfg.min_duration)}",
                      start_ns=facts.end_ns, evidence={"duration_ns": facts.duration_ns, "threshold_ns": cfg.min_duration})
        if cfg.end_event is not None and not any(e.name == cfg.end_event for e in facts.events.events):
            why = blockers(facts.events, cfg).get(cfg.end_event)
            if why:
                whole.skip(f"end event {cfg.end_event!r} could not be evaluated: {why}", True)
            else:
                whole.add(FAIL, f"required end event {cfg.end_event!r} never happened", start_ns=facts.end_ns)

    tail = Check("REC002", "No topic stops early")
    judged = 0
    for t in facts.topics.values():
        rule = cfg.topics.get(t.topic, TopicRule())
        if not t.count:
            continue
        declared = rule.max_tail_gap is not None or rule.min_hz is not None
        if not declared and not t.periodic:
            continue
        judged += 1
        gap = facts.end_ns - t.last_log_ns
        if rule.max_tail_gap is not None:
            limit = rule.max_tail_gap
        else:
            period = SEC / rule.min_hz if rule.min_hz else t.intervals.quantile(0.95)
            limit = max(TAIL_FLOOR, 5 * period)
            if not declared:
                limit = max(limit, 2 * t.max_gap_ns)  # a topic that already pauses this long is not stopping
        if gap > limit:
            if facts.partial:
                tail.skip(f"{t.topic} looks short, but part of the file was skipped", declared)
                continue
            tail.add(FAIL if declared else WARN,
                     f"stops {_s(gap)} before the recording ends (limit {_s(limit)})",
                     topic=t.topic, start_ns=t.last_log_ns, end_ns=facts.end_ns,
                     evidence={"tail_gap_ns": gap, "threshold_ns": int(limit)})
    if not judged and not tail.findings:
        tail.skip("no periodic topics to judge")

    stall = Check("REC003", "Recorder never stalls")
    periodic = [t.intervals.quantile(0.5) for t in facts.topics.values() if t.periodic]
    fastest = min(periodic, default=None)
    limit = cfg.max_stall
    if limit is None and fastest is not None:
        limit = max(SEC, 20 * fastest)
    if limit is None:
        stall.skip("no periodic topics to judge")
    elif facts.stalls.largest[0] > limit:
        length, a = facts.stalls.largest
        exact = facts.stalls.exact
        # Chunks we dropped as damaged explain the hole; MCAP001/002 already report those.
        if facts.partial or facts.integrity.chunks_lost or not exact:
            stall.skip("largest gap is not reliable (skipped, damaged or heavily reordered data)", cfg.max_stall is not None)
        else:
            stall.add(FAIL if cfg.max_stall is not None else WARN,
                      f"every topic is silent for {_s(length)} (limit {_s(limit)}): recorder or disk stall",
                      start_ns=a, end_ns=a + length,
                      evidence={"stall_ns": length, "threshold_ns": limit})
    return [whole, tail, stall]
