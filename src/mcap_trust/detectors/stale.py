"""(d) Sensors that keep publishing while their measurements never change."""

from __future__ import annotations

from ..cdr import SENSOR_TYPES
from ..config import Config, TopicRule
from ..facts import SEC, ScanFacts
from ..results import FAIL, WARN, Check


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    c = Check("STALE001", "Sensor data keeps changing")
    judged = 0
    for name, rule in cfg.topics.items():
        t = facts.topics.get(name)
        if not rule.stale_after and rule.stale not in ("warn", "error"):
            continue
        if t is None or not t.count:
            if not rule.required:
                c.skip(f"{name} has no messages", True)
        elif not t.fingerprinted:
            c.skip(t.undecodable or f"{name} has no ros2msg schema, so its content cannot be told from its stamp", True)
    for t in facts.topics.values():
        if not t.fingerprinted or t.count < 2:
            if t.type in SENSOR_TYPES and t.undecodable and t.topic not in cfg.topics:
                c.skip(t.undecodable)
            continue
        if t.undecodable:
            c.skip(t.undecodable, t.topic in cfg.topics and bool(cfg.topics[t.topic].stale_after))
            continue
        judged += 1
        rule = cfg.topics.get(t.topic, TopicRule())
        if rule.motion_source:
            src = facts.topics.get(rule.motion_source)
            if src is None or not src.count or src.type != "nav_msgs/Odometry" or src.undecodable:
                c.skip(f"{t.topic}: motion_source {rule.motion_source} has no readable nav_msgs/Odometry messages", True)
        if not t.frozen:
            continue
        declared = rule.stale_after is not None or rule.stale == "error"
        after, _ = cfg.stale_policy(t.topic)
        # The scanner kept the longest qualifying run for each kind of motion evidence.
        # Without a declared limit, one while parked explains itself, so look at the others first.
        suspicious = [r for m, r in t.frozen.items() if m is not False or declared or rule.stale is not None]
        run_ = max(suspicious, key=lambda r: (r.moving is True, r.span_ns)) if suspicious else t.frozen[False]
        span = run_.end_ns - run_.start_ns
        severity = {"warn": WARN, "error": FAIL}.get(rule.stale, FAIL if declared else WARN)
        if run_.moving is False and not declared and rule.stale is None:
            c.skip(f"{t.topic} is identical for {span / SEC:.1f}s while odometry reports the robot stationary; "
                   "a noise-free simulator does this too. Set stale_after to enforce")
            continue
        state = {True: " while the robot was moving", False: " while the robot was stationary", None: ""}[run_.moving]
        hint = "" if declared or t.type != "sensor_msgs/PointCloud2" else (
            ". If this is a computed cloud such as a map or trajectory, set stale = \"off\" for it")
        c.add(severity, f"measurement content is identical in {run_.count} consecutive messages over {span / SEC:.1f}s"
              f"{state}, although publishing continued{hint}", topic=t.topic, start_ns=run_.start_ns, end_ns=run_.end_ns,
              evidence={"repeated_messages": run_.count, "duration_ns": span, "threshold_ns": after,
                        "robot_moving": run_.moving, "qualifying_runs": t.frozen_runs})
    if not judged and not c.findings and not c.notes:
        c.skip("no known sensor types to fingerprint")
    return [c]
