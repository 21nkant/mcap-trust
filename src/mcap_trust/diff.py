"""Event-aligned comparison of two trusted runs, and the compact baseline profile."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field

from . import __version__
from .config import Config, ConfigError, Tolerance, build_config
from .events import blockers, signal_key
from .facts import SEC, Event, MetricValue, ScanFacts
from .results import FAIL, Check

PROFILE_VERSION = 2
MAX_PROFILE_BYTES = 64 << 20


@dataclass(slots=True)
class RunSummary:
    """The part of a run the diff needs. Built from a scan or loaded from a profile."""

    source: str
    events: list[Event]
    metrics: list[MetricValue]
    problems: list[str] = field(default_factory=list)  # nothing in this run can be compared
    blocked: dict[str, str] = field(default_factory=dict)  # event -> why it cannot be relied on
    unavailable: dict[str, str] = field(default_factory=dict)  # signal -> why it cannot be relied on
    provenance: dict | None = None  # where a stored baseline came from


def summarize(facts: ScanFacts, name: str, cfg: Config) -> RunSummary:
    ev = facts.events
    problems = list(ev.problems)
    if facts.partial:
        problems.append("part of the recording was skipped by resource limits")
    return RunSummary(name, ev.events, ev.metrics, problems, blockers(ev, cfg), dict(ev.unavailable))


@dataclass(slots=True)
class Row:
    """One compared number. `status` is pass, fail or not_evaluable."""

    metric: str
    occurrence: int
    unit: str
    baseline: float | None
    candidate: float | None
    allowed: float | None
    status: str
    note: str = ""
    log_ns: int | None = None


def _judge(base: float, cand: float, tol: Tolerance) -> tuple[float, bool]:
    # max() keeps relative budgets meaningful when the baseline is close to zero.
    allowed = max(tol.abs, tol.rel * abs(base))
    d = cand - base
    if tol.direction == "increase":
        d = max(d, 0.0)
    elif tol.direction == "decrease":
        d = max(-d, 0.0)
    slack = 1e-12 * max(abs(base), abs(cand), 1.0)
    return allowed, abs(d) > allowed + slack


def compare(base: RunSummary, cand: RunSummary, cfg: Config) -> tuple[list[Check], list[Row]]:
    """Compare what both runs observed completely.

    Lost evidence blocks every event, duration and metric that depends on it: those can neither
    pass nor fail. A regression elsewhere still counts, because its own evidence is complete.
    """
    events = Check("DIFF001", "Same events, same order", required=True)
    metrics = Check("DIFF002", "Metrics within tolerance", required=True)
    blind: dict[str, str] = {}
    for side, run in (("baseline", base), ("candidate", cand)):
        for p in run.problems:
            events.skip(f"{side}: {p}", True)
        for e in cfg.events:
            why = run.problems[0] if run.problems else run.blocked.get(e.name)
            if why:
                blind.setdefault(e.name, f"{side}: {why}")
                if not run.problems:
                    events.skip(f"{e.name}: {side}: {why}", True)
    if not base.events:
        events.skip("no configured event was detected in the baseline, so nothing can be aligned", True)

    b = {(e.name, e.occurrence): e for e in cand.events}
    unpaired: dict[str, str] = {}
    for rule in cfg.events:
        name = rule.name
        if name in blind:
            continue
        na, nb = (sum(e.name == name for e in r.events) for r in (base, cand))
        if na == nb or (nb > na and rule.ignore_extra):
            continue
        kind = "missing" if nb < na else "extra"
        if max(na, nb) == 1:
            e = b.get((name, 1))
            text = f"event {name} #1 " + ("is missing from the candidate" if e is None else "happens only in the candidate")
            events.add(FAIL, text, start_ns=e.log_ns if e else None, evidence={"kind": kind, "event": name, "occurrence": 1})
        else:
            # Which one is missing is unknown, so numbering beyond this point pairs different moments.
            unpaired[name] = f"{name} happened {na} times in the baseline but {nb} times in the candidate"
            events.add(FAIL, unpaired[name], evidence={"kind": kind, "event": name, "baseline_count": na, "candidate_count": nb})
    off = {**unpaired, **blind}
    shared = [e for e in base.events if (e.name, e.occurrence) in b and e.name not in off]
    # Adjacent pairs suffice: any reordering inverts at least one neighbour.
    for x, y in zip(shared, shared[1:], strict=False):
        bx, by = b[x.name, x.occurrence], b[y.name, y.occurrence]
        if bx.t_ns > by.t_ns and (bx.t_ns - by.t_ns) + (y.t_ns - x.t_ns) > cfg.order_tolerance:
            events.add(FAIL, f"order changed: {x.name} #{x.occurrence} came before {y.name} #{y.occurrence} in the "
                       "baseline, but after it in the candidate", start_ns=by.log_ns,
                       evidence={"kind": "reordered", "events": [x.name, y.name]})

    rows: list[Row] = []

    def undecided(name: str, occ: int, unit: str, x, y, why: str, log=None) -> None:
        metrics.skip(f"{name} #{occ}: {why}", True)
        rows.append(Row(name, occ, unit, x, y, None, "not_evaluable", why, log))

    for d in cfg.durations:
        pa, pb = _durations(base.events, d.start, d.end), _durations(cand.events, d.start, d.end)
        why = off.get(d.start) or off.get(d.end)
        if not pa:
            metrics.skip(f"{d.name}: {why or f'the baseline has no {d.start} followed by {d.end}'}", True)
        for occ, (va, _) in pa.items():
            vb, log = pb.get(occ, (None, None))
            if why or vb is None:
                undecided(d.name, occ, "s", va / SEC, None if vb is None else vb / SEC,
                          why or f"the candidate has no {d.start} followed by {d.end}", log)
                continue
            allowed, bad = _judge(va, vb, d.tolerance)
            rows.append(Row(d.name, occ, "s", va / SEC, vb / SEC, allowed / SEC, "fail" if bad else "pass", "", log))
    ma, mb = ({(m.metric, m.occurrence): m for m in r.metrics} for r in (base, cand))
    for rule in cfg.metrics:
        keys = sorted(k for k in ma if k[0] == rule.name)
        lost = off.get(rule.event)
        for side, run in (("baseline", base), ("candidate", cand)):
            why = run.unavailable.get(signal_key(rule.topic, rule.field))
            lost = lost or (f"{side}: {why}" if why else None)
        if not keys:
            metrics.skip(f"{rule.name}: {lost or f'event {rule.event} did not happen in the baseline'}", True)
        for k in keys:
            x, y = ma[k], mb.get(k)
            why = lost or (f"event {rule.event} is missing from the candidate" if y is None else
                           f"baseline: {x.reason}" if not x.complete else f"candidate: {y.reason}" if not y.complete else "")
            if why:
                undecided(rule.name, k[1], "", x.value, y.value if y else None, why, y.log_ns if y else None)
                continue
            allowed, bad = _judge(x.value, y.value, rule.tolerance)
            rows.append(Row(rule.name, k[1], "", x.value, y.value, allowed, "fail" if bad else "pass", "", y.log_ns))
    for r in rows:
        if r.status == "fail":
            u = f" {r.unit}" if r.unit else ""
            metrics.add(FAIL, f"{r.metric} #{r.occurrence}: {r.baseline:.4g}{u} -> {r.candidate:.4g}{u} "
                        f"({r.candidate - r.baseline:+.4g}{u}, allowed {r.allowed:.4g}{u})", start_ns=r.log_ns,
                        evidence={"baseline": r.baseline, "candidate": r.candidate, "allowed": r.allowed})
    if not cfg.metrics and not cfg.durations:
        metrics.required = False
        metrics.skip("no metrics or durations configured")
    return [events, metrics], rows


def _durations(events: list[Event], start: str, end: str) -> dict[int, tuple[int, int]]:
    """For each start event, the time to the first end event before the next start."""
    out, open_ = {}, None
    for e in events:
        if e.name == start:
            open_ = e
        elif e.name == end and open_ is not None:
            out[open_.occurrence] = (e.t_ns - open_.t_ns, e.log_ns)
            open_ = None
    return out


# -- profiles ------------------------------------------------------------------


def dump_profile(run: RunSummary, cfg: Config, facts: ScanFacts, strict: bool = False) -> str:
    def ns(d: dict) -> dict:
        return {k: str(v) if k.endswith("_ns") and v is not None else v for k, v in d.items()}

    return json.dumps({
        "mcap_trust_profile": PROFILE_VERSION,
        "tool_version": __version__,
        "source": run.source,
        "duration_ns": str(facts.duration_ns),
        "definition_fingerprint": cfg.definition_fingerprint,
        "contract_fingerprint": cfg.contract_fingerprint,
        "strict": strict,
        "config": cfg.raw,
        "events": [ns(asdict(e)) for e in run.events],
        "metrics": [ns(asdict(m)) for m in run.metrics],
    }, indent=1, allow_nan=False) + "\n"


def load_profile(path: str) -> tuple[RunSummary, Config]:
    """Read a profile and check it as strictly as a config: a wrong baseline would silently change verdicts."""
    with open(path, "rb") as f:
        data = f.read(MAX_PROFILE_BYTES + 1)
    if len(data) > MAX_PROFILE_BYTES:
        raise ConfigError(f"{path}: larger than {MAX_PROFILE_BYTES >> 20} MiB; this is not a profile")
    try:
        d = _Fields(json.loads(data, parse_constant=_no_constants), "profile")
        if d.get("mcap_trust_profile", int) != PROFILE_VERSION:
            raise ConfigError(f"{path}: profile version {d.data['mcap_trust_profile']} is not supported; regenerate the profile")
        cfg = build_config(d.get("config", dict))
        for name, want in (("definition_fingerprint", cfg.definition_fingerprint),
                           ("contract_fingerprint", cfg.contract_fingerprint)):
            if d.get(name, str) != want:
                raise ConfigError(f"{path}: profile does not match its embedded config; regenerate it")
        events = []
        for i, x in enumerate(d.get("events", list)):
            e = _Fields(x, f"events[{i}]")
            events.append(Event(e.get("name", str), e.get("occurrence", int), e.ns("t_ns"), e.ns("log_ns")))
        metrics = []
        for i, x in enumerate(d.get("metrics", list)):
            m = _Fields(x, f"metrics[{i}]")
            metrics.append(MetricValue(m.get("metric", str), m.get("occurrence", int), float(m.get("value", int, float)),
                                       m.get("samples", int), m.get("complete", bool), m.get("reason", str), m.ns("log_ns")))
        _check_profile(events, metrics, cfg)
        run = RunSummary(d.get("source", str), events, metrics, provenance={
            "source": d.get("source", str), "tool_version": d.get("tool_version", str), "strict": d.get("strict", bool),
            "definition_fingerprint": cfg.definition_fingerprint, "contract_fingerprint": cfg.contract_fingerprint})
        return run, cfg
    except ConfigError as e:
        raise e if str(e).startswith(path) else ConfigError(f"{path}: {e}") from None
    except (ValueError, OverflowError, RecursionError) as e:
        raise ConfigError(f"{path}: not a valid mcap-trust profile ({type(e).__name__}: {e})") from None


def _no_constants(name: str):
    raise ValueError(f"{name} is not allowed")


class _Fields:
    """Exact-type access to a JSON object: "false" is not a boolean and True is not a number."""

    def __init__(self, data, where: str):
        if type(data) is not dict:
            raise ValueError(f"{where} is not an object")
        self.data, self.where = data, where

    def get(self, key: str, *types):
        v = self.data.get(key)
        if type(v) not in types or (type(v) is float and not math.isfinite(v)):
            raise ValueError(f"{self.where}.{key}: expected {' or '.join(t.__name__ for t in types)}, got {str(v)[:40]!r}")
        return v

    def ns(self, key: str) -> int:
        v = self.get(key, str)
        if not re.fullmatch(r"-?[0-9]{1,20}", v):
            raise ValueError(f"{self.where}.{key}: expected nanoseconds as a decimal string, got {v[:40]!r}")
        return int(v)


def _check_profile(events: list[Event], metrics: list[MetricValue], cfg: Config) -> None:
    """The contents must be something `profile` could have written for this config."""
    seen: dict[str, int] = {e.name: 0 for e in cfg.events}
    if not events:
        raise ValueError("it contains no events")
    if any((x.t_ns, x.name) > (y.t_ns, y.name) for x, y in zip(events, events[1:], strict=False)):
        raise ValueError("events are not in time order")
    for e in events:
        if e.name not in seen:
            raise ValueError(f"event {e.name!r} is not defined in the embedded config")
        seen[e.name] += 1
        if e.occurrence != seen[e.name]:
            raise ValueError(f"event {e.name!r}: occurrences must run 1, 2, 3 without gaps or duplicates")
    want = {(m.name, n) for m in cfg.metrics for n in range(1, seen[m.event] + 1)}
    have = [(m.metric, m.occurrence) for m in metrics]
    if len(have) != len(set(have)) or set(have) != want:
        raise ValueError("metrics do not match the configured metrics and the recorded events")
    if any(not m.complete or m.reason or m.samples < 0 for m in metrics):
        raise ValueError("a baseline metric is marked incomplete")
