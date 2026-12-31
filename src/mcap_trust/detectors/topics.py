"""(c) Missing topics, dropped /tf_static, and declared rate or gap limits."""

from __future__ import annotations

from ..cdr import SENSOR_TYPES, normalize_type
from ..config import Config
from ..facts import SEC, ScanFacts
from ..results import FAIL, WARN, Check
from ..scope import basename, nearest, sibling

QOS_HINT = ("consistent with a QoS mismatch: the recorder may have subscribed as volatile and missed a "
            "transient_local publisher (check --qos-profile-overrides-path)")


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    prefix = " in the readable part of the file" if facts.damaged else ""

    need = Check("TOP001", "Required topics are recorded")
    rules = {n: r for n, r in cfg.topics.items() if r.required or r.type}
    if not rules:
        need.skip("no required topics configured")
    for name, r in rules.items():
        t = facts.topics.get(name)
        if t is None or not t.count:
            if not r.required:
                continue
            if facts.partial:
                need.skip(f"{name} not seen, but part of the file was skipped", True)
                continue
            hint = f"; {QOS_HINT}" if r.role == "tf_static" or basename(name) == "tf_static" else ""
            what = "was registered but has no messages" if t else "is missing"
            need.add(FAIL, f"required topic {what}{prefix}{hint}", topic=name)
        elif r.type and (wrong := {t.type, *t.other_types} - {normalize_type(r.type)}):
            need.add(FAIL, f"type is {' and '.join(sorted(w or 'unknown' for w in wrong))}, expected {r.type}", topic=name)

    static = _static(facts, cfg, prefix)

    empty = Check("TOP003", "Advertised sensors have data")
    silent = [t for t in facts.topics.values() if not t.count]
    for t in silent:
        if t.type in SENSOR_TYPES:
            empty.add(WARN, f"{t.type} channel was registered but has no messages{prefix}; possible QoS mismatch", topic=t.topic)
    if silent and not empty.findings:
        empty.note(f"{len(silent)} non-sensor topic(s) have no messages, which is often normal")

    rate = Check("RATE001", "Declared rates are met")
    gap = Check("GAP001", "Declared gaps are respected")
    if not any(r.min_hz for r in cfg.topics.values()):
        rate.skip("no min_hz configured")
    if not any(r.max_gap for r in cfg.topics.values()):
        gap.skip("no max_gap configured")
    for name, r in cfg.topics.items():
        t = facts.topics.get(name)
        if t is None or not t.count:
            for chk, on in ((rate, r.min_hz), (gap, r.max_gap)):
                if on and not r.required:
                    chk.skip(f"{name} has no messages", True)
            continue
        if r.min_hz:
            hz = t.rate_hz
            if hz is None:
                rate.add(FAIL, f"only {t.count} message(s), expected {r.min_hz:g} Hz", topic=name)
            elif hz < r.min_hz:
                if facts.partial:
                    rate.skip(f"{name} rate is affected by skipped data", True)
                else:
                    rate.add(FAIL, f"averages {hz:.2f} Hz, expected at least {r.min_hz:g} Hz", topic=name,
                             evidence={"rate_hz": round(hz, 3), "threshold_hz": r.min_hz})
        if r.max_gap and t.max_gap_ns > r.max_gap:
            if facts.partial or facts.integrity.chunks_lost or not t.gaps.exact:
                gap.skip(f"{name}: largest gap is not reliable (skipped, damaged or heavily reordered data)", True)
            else:
                a = t.max_gap_start_ns
                gap.add(FAIL, f"silent for {t.max_gap_ns / SEC:.3f}s (limit {r.max_gap / SEC:.3f}s)", topic=name,
                        start_ns=a, end_ns=a + t.max_gap_ns,
                        evidence={"gap_ns": t.max_gap_ns, "threshold_ns": r.max_gap})
    return [need, static, empty, rate, gap]


def _static(facts: ScanFacts, cfg: Config, prefix: str) -> Check:
    c = Check("TOP002", "Static transforms are recorded")
    judged = False
    for name, r in cfg.topics.items():
        if not r.required_edges:
            continue
        judged = True
        t, tf = facts.topics.get(name), facts.tf_topics.get(name)
        if t and t.count and (t.undecodable or tf is None):
            c.skip(t.undecodable or f"{name} is {t.type or 'untyped'}, not tf2_msgs/TFMessage", True)
            continue
        have = tf.edges if tf else ()
        for parent, child in r.required_edges:
            if (parent.lstrip("/").encode(), child.lstrip("/").encode()) in have:
                continue
            if facts.partial:
                c.skip(f"{parent} -> {child} not seen on {name}, but part of the file was skipped", True)
            else:
                c.add(FAIL, f"static transform {parent} -> {child} is missing{prefix}", topic=name)

    for t in facts.topics.values():
        if t.type == "tf2_msgs/TFMessage" and t.undecodable:
            c.skip(t.undecodable)
    static = [n for n, t in facts.tf_topics.items() if t.static and t.messages]
    for name, t in facts.tf_topics.items():
        if t.static or not t.messages or facts.topics[name].undecodable:
            continue
        judged = True
        if nearest(name, static):
            continue
        want = sibling(name, "tf_static")
        if (rule := cfg.topics.get(want)) and (rule.required_edges or rule.required):
            continue  # reported above or by TOP001
        if (other := facts.topics.get(want)) and other.undecodable:
            continue
        if facts.partial:
            c.skip(f"{want} not seen, but part of the file was skipped")
        else:
            c.add(WARN, f"{name} has {t.messages} messages but {want} has none{prefix}; {QOS_HINT}", topic=want)
    if not judged and not static and not c.notes:
        c.skip("no TF in this recording and no required_edges configured")
    return c
