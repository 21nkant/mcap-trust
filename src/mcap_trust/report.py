"""JSON (source of truth), Markdown and terminal rendering."""

from __future__ import annotations

import math
import re
from dataclasses import asdict

from . import __version__, links
from .diff import Row, RunSummary
from .facts import SEC, ScanFacts
from .results import FAIL, NOT_EVALUABLE, PASS, WARN, Check

SCHEMA_VERSION = "1.0"
MAX_TOPICS = 500
MARK = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL", NOT_EVALUABLE: "----"}


def jsonable(v, key: str = ""):
    """Nanoseconds become strings (JavaScript loses precision above 2^53); NaN and infinity become null."""
    if isinstance(v, dict):
        return {str(k): jsonable(x, str(k)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x, key) for x in v]
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if key.endswith("_ns"):
        return str(int(v))
    return v


def recording(facts: ScanFacts) -> dict:
    i = facts.integrity
    topics = list(facts.topics.values())
    structural = not facts.partial and not facts.damaged
    content = not facts.orphan_messages and not any(t.decode_errors or t.conflict for t in topics)
    return {
        "path": facts.path,
        "size_bytes": i.size,
        "start_ns": facts.start_ns,
        "end_ns": facts.end_ns,
        "duration_ns": facts.duration_ns,
        "messages": facts.messages,
        "integrity": {
            "structure": i.structure,
            "index": i.index_state if i.index_state in ("indexed", "unindexed") else "partial",
            "index_matches_chunks": {"indexed": True, "invalid": False}.get(i.index_state),
            "crc": {k: {"state": t.state, "valid": t.valid, "corrupt": t.corrupt, "unverified": t.unverified}
                    for k, t in i.crc.items()},
            "data_section_complete": i.data_section_complete,
            "last_valid_offset": i.last_valid_offset,
            "last_valid_log_time_ns": i.last_valid_log_time_ns,
            "chunks": i.chunks,
        },
        "coverage": {
            "complete": structural and content,
            "structure_complete": structural,  # every record was read
            "content_complete": content,  # every message was attributed and decoded where a check needed it
            "skipped_by_limits": i.limits_total,
            "damaged_records": i.damage_total + sum(t.corrupt for t in i.crc.values()),
            "undecodable_messages": sum(t.decode_errors for t in topics),
            "orphan_messages": facts.orphan_messages,
            "topics_total": len(topics),
            "topics_omitted": max(0, len(topics) - MAX_TOPICS),
        },
        "topics": [{
            "topic": t.topic, "type": t.type, "messages": t.count, "bytes": t.bytes,
            "rate_hz": round(t.rate_hz, 3) if t.rate_hz else None, "max_gap_ns": t.max_gap_ns,
            "first_ns": t.first_log_ns, "last_ns": t.last_log_ns, "out_of_order": t.out_of_order,
            "latched": t.latched,
        } for t in topics[:MAX_TOPICS]],
    }


def build(command: str, exit_code: int, verdict: str, strict: bool, fingerprint: str | None, checks: list[Check],
          facts: dict[str, ScanFacts], artifact_url: str | None, focus: str,
          rows: list[Row] | None = None, runs: tuple[RunSummary, RunSummary] | None = None,
          baseline_profile: dict | None = None) -> dict:
    """`checks` items may be prefixed by run via Check.title; `focus` names the run findings point into."""
    findings = []
    for side, c in checks:
        ref = facts.get(side)
        for f in c.findings:
            d = asdict(f)
            d["recording"] = side
            d["time"] = links.rfc3339(f.start_ns)
            d["relative_s"] = (round((f.start_ns - ref.start_ns) / SEC, 3)
                               if ref and f.start_ns is not None and ref.start_ns is not None else None)
            d["foxglove_url"] = links.foxglove(artifact_url, f.start_ns) if side == focus else None
            findings.append(d)
    out = {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "mcap-trust", "version": __version__},
        "command": command,
        "verdict": verdict,
        "exit_code": exit_code,
        "strict": strict,
        "config_fingerprint": fingerprint,
        "recordings": {side: recording(f) for side, f in facts.items()},
        "checks": [{"id": c.id, "recording": side, "title": c.title, "status": c.status, "reason": c.reason,
                    "required": c.required, "findings": len(c.findings) + c.suppressed, "suppressed": c.suppressed}
                   for side, c in checks],
        "findings": findings,
        "viewer": {"artifact_url": artifact_url, "local_commands": links.local_commands(facts[focus].path),
                   "rerun_timeline": "message_log_time"},
    }
    if baseline_profile:
        out["baseline_profile"] = baseline_profile
    if rows is not None:
        out["comparison"] = [asdict(r) for r in rows]
    if runs is not None:
        out["events"] = _event_table(*runs)
    return jsonable(out)


def _event_table(a: RunSummary, b: RunSummary) -> list[dict]:
    """Event times relative to the first event both runs share, so start-time offsets cancel."""
    ta = {(e.name, e.occurrence): e.t_ns for e in a.events}
    tb = {(e.name, e.occurrence): e.t_ns for e in b.events}
    anchor = next((k for k in ta if k in tb), None)
    keys = list(ta) + [k for k in tb if k not in ta]
    rel = lambda t, k: round((t[k] - t[anchor]) / SEC, 4) if anchor and k in t else None  # noqa: E731
    return [{"event": k[0], "occurrence": k[1], "baseline_s": rel(ta, k), "candidate_s": rel(tb, k)} for k in keys]


# -- Markdown ------------------------------------------------------------------


def _md(v) -> str:
    """Escape untrusted text (topic names come from the file) for a Markdown table cell."""
    s = re.sub(r"[\x00-\x1f]+", " ", str(v))
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]|#!~@])", r"\\\1", s)


def _num(v) -> str:
    return "n/a" if v is None else f"{v:.4g}"


def markdown(r: dict) -> str:
    out = [f"## mcap-trust {r['command']}: {r['verdict'].upper()}", ""]
    for side, rec in r["recordings"].items():
        i = rec["integrity"]
        out.append(f"- **{side}**: {_md(rec['path'])}, {rec['size_bytes'] / 1e6:.1f} MB, "
                   f"{int(rec['duration_ns']) / SEC:.1f} s, {rec['messages']} messages, "
                   f"structure {i['structure']}, index {i['index']}, chunk CRC {i['crc']['chunk']['state']}")
    if p := r.get("baseline_profile"):
        out.append(f"- **baseline**: profile of {_md(p['source'])}, made by mcap-trust {_md(p['tool_version'])}"
                   f"{' --strict' if p['strict'] else ''}, trust contract {p['contract_fingerprint']}")
    out.append("")
    if r["findings"]:
        out += ["### Findings", "", "| Severity | ID | Run | Topic | Time | What happened |", "|---|---|---|---|---|---|"]
        for f in r["findings"]:
            when = f"{f['relative_s']:.3f} s" if f["relative_s"] is not None else ""
            if f["foxglove_url"]:
                when = f"[{when or 'open'}]({f['foxglove_url']})"
            elif f["offset"] is not None and not when:
                when = f"byte {f['offset']}"
            out.append(f"| {f['severity'].upper()} | {f['id']} | {f['recording']} | {_md(f['topic'] or '')} | {when} "
                       f"| {_md(f['message'])} |")
        out.append("")
        hidden = sum(c["suppressed"] for c in r["checks"])
        if hidden:
            out += [f"{hidden} further findings suppressed.", ""]
    if r.get("comparison"):
        out += ["### Baseline and candidate", "", "| Metric | # | Baseline | Candidate | Allowed change | Result |",
                "|---|---:|---:|---:|---:|---|"]
        for c in r["comparison"]:
            res = c["status"].upper() + (f": {_md(c['note'])}" if c["note"] else "")
            unit = f" {c['unit']}" if c["unit"] else ""
            out.append(f"| {_md(c['metric'])} | {c['occurrence']} | {_num(c['baseline'])}{unit} | "
                       f"{_num(c['candidate'])}{unit} | {_num(c['allowed'])}{unit} | {res} |")
        out.append("")
    if r.get("events"):
        out += ["### Events, relative to the first shared event", "", "| Event | # | Baseline | Candidate |", "|---|---:|---:|---:|"]
        out += [f"| {_md(e['event'])} | {e['occurrence']} | {_num(e['baseline_s'])} s | {_num(e['candidate_s'])} s |"
                for e in r["events"][:100]]
        out.append("")
    skipped = [c for c in r["checks"] if c["status"] == NOT_EVALUABLE]
    blocked = [c for c in skipped if c["required"]]
    if blocked:
        out += ["### Required checks that could not run", ""]
        out += [f"- **{c['id']}** ({c['recording']}): {_md(c['reason'])}" for c in blocked] + [""]
    out += ["<details><summary>All checks</summary>", "", "| ID | Run | Check | Status | Note |", "|---|---|---|---|---|"]
    out += [f"| {c['id']} | {c['recording']} | {c['title']} | {c['status']} | {_md(c['reason'])} |" for c in r["checks"]]
    out += ["", "</details>", ""]
    stamps = [f for f in r["findings"] if f["time"]]
    if stamps:
        cmd = r["viewer"]["local_commands"]
        out += ["<details><summary>Open in a viewer</summary>", "", "```text", f"Foxglove: {cmd['foxglove']}",
                f"Rerun:    {cmd['rerun']}   (then select the {r['viewer']['rerun_timeline']} timeline)"]
        out += [f"{f['id']:<9} {f['recording']:<9} {f['time']}" for f in stamps[:20]] + ["```", "", "</details>", ""]
    return "\n".join(out)


# -- terminal ------------------------------------------------------------------


def _plain(v) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", str(v))


def text(r: dict) -> str:
    out = []
    for side, rec in r["recordings"].items():
        i = rec["integrity"]
        out.append(f"{side}: {_plain(rec['path'])}")
        out.append(f"  {rec['size_bytes'] / 1e6:.1f} MB, {int(rec['duration_ns']) / SEC:.1f} s, {rec['messages']} messages, "
                   f"{rec['coverage']['topics_total']} topics")
        crc = ", ".join(f"{k} {t['state']}" for k, t in i["crc"].items() if t["state"] != "absent")
        out.append(f"  structure {i['structure']}, index {i['index']}, CRC: {crc or 'none'}")
        if not rec["coverage"]["structure_complete"]:
            last = links.rfc3339(int(i["last_valid_log_time_ns"])) if i["last_valid_log_time_ns"] else "none"
            out.append(f"  readable up to byte {i['last_valid_offset']}, last message at {last}")
        out.append("")
    if p := r.get("baseline_profile"):
        out += [f"baseline: profile of {_plain(p['source'])} (mcap-trust {_plain(p['tool_version'])}, "
                f"contract {p['contract_fingerprint']})", ""]
    several = r["command"] == "diff"
    for c in r["checks"]:
        if c["status"] == NOT_EVALUABLE and not c["required"]:
            continue
        if several and c["status"] == PASS and not c["id"].startswith("DIFF"):
            continue
        side = f" [{c['recording']}]" if several else ""
        note = f"  ({_plain(c['reason'])})" if c["reason"] else ""
        out.append(f"{MARK[c['status']]}  {c['id']:<9} {c['title']}{side}{note}")
        for f in r["findings"]:
            if f["id"] == c["id"] and f["recording"] == c["recording"]:
                at = f" @ {f['relative_s']:.3f}s ({f['time']})" if f["relative_s"] is not None and f["time"] else \
                    f" @ byte {f['offset']}" if f["offset"] is not None else ""
                out.append(f"        {_plain(f['topic']) + ': ' if f['topic'] else ''}{_plain(f['message'])}{at}")
                if f["foxglove_url"]:
                    out.append(f"        {f['foxglove_url']}")
        if c["suppressed"]:
            out.append(f"        ... and {c['suppressed']} more")
    idle = [c for c in r["checks"] if c["status"] == NOT_EVALUABLE and not c["required"]]
    if several:
        out += ["", f"{sum(c['status'] == PASS for c in r['checks'])} checks passed, {len(idle)} not evaluated"]
    elif idle:
        out += ["", "Not evaluated:"]
        out += [f"  {c['id']:<9} {_plain(c['reason'])}" for c in idle]
    if r.get("comparison"):
        out.append("")
    for c in r.get("comparison", []):
        unit = f" {c['unit']}" if c["unit"] else ""
        out.append(f"  {c['status']:<13} {c['metric']} #{c['occurrence']}: "
                   f"{_num(c['baseline'])}{unit} -> {_num(c['candidate'])}{unit} (allowed {_num(c['allowed'])}{unit})")
    if any(f["time"] for f in r["findings"]) and not r["viewer"]["artifact_url"]:
        out += ["", f"Open locally: {r['viewer']['local_commands']['foxglove']}",
                f"          or: {r['viewer']['local_commands']['rerun']}  (timeline {r['viewer']['rerun_timeline']})"]
    out += ["", f"Verdict: {r['verdict'].upper()} (exit {r['exit_code']})"]
    return "\n".join(out)
