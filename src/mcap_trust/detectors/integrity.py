"""(a) Crash-cut files, damaged records, CRC errors, missing index, resource limits."""

from __future__ import annotations

from ..config import Config
from ..facts import ScanFacts
from ..results import FAIL, WARN, Check


def run(facts: ScanFacts, cfg: Config) -> list[Check]:
    i = facts.integrity
    structure = Check("MCAP001", "File structure is complete")
    for d in i.damage:
        structure.add(FAIL, f"{d['kind']}: {d['message']}", offset=d["offset"], start_ns=d.get("start_ns"),
                      end_ns=d.get("end_ns"), evidence={"state": d["kind"], "last_valid_offset": i.last_valid_offset,
                                                        "last_valid_log_time_ns": i.last_valid_log_time_ns})
    structure.suppressed += i.damage_total - len(i.damage)
    lost = facts.definitions_lost
    if facts.orphan_messages and lost:
        structure.skip(f"{facts.orphan_messages} messages could not be attributed: their channel records may be in data that "
                       "was skipped or damaged", True)
    elif facts.orphan_messages:
        structure.add(FAIL, f"corrupt: {facts.orphan_messages} messages refer to channels that were never defined")
    for kind, message in facts.definition_errors:
        if kind == "undefined" and lost:
            structure.skip(f"{message}; it may be in data that was skipped or damaged", True)
        else:  # readers must ignore an invalid schema, but a conflict changes what the messages mean
            structure.add(WARN if kind == "invalid" else FAIL, f"corrupt: {message}")
    structure.suppressed += facts.definition_errors_total - len(facts.definition_errors)

    crc = Check("MCAP002", "CRCs match")
    for e in i.crc_errors:
        crc.add(FAIL, f"{e['section']} CRC mismatch: stored {e['stored']}, computed {e['computed']}",
                offset=e["offset"], start_ns=e.get("start_ns"), end_ns=e.get("end_ns"), evidence={"section": e["section"]})
    crc.suppressed += sum(t.corrupt for t in i.crc.values()) - len(i.crc_errors)
    unverified = [k for k, t in i.crc.items() if t.unverified]
    covered = i.crc["chunk"].valid or i.crc["data_section"].valid
    whole = i.crc["data_section"].valid or (i.chunks and not i.crc["chunk"].unverified and not i.unchunked_messages)
    if not covered or (cfg.require_crc and not whole):
        crc.skip("message data carries no CRC (stored as 0), so its content is unverified", cfg.require_crc)
    elif unverified:
        crc.note(f"no CRC stored for: {', '.join(unverified)}")

    index = Check("MCAP003", "Index is present and correct")
    if not i.footer_present:
        index.skip("the file ends or becomes unreadable before its index")
    elif i.index_state == "unverified":
        index.skip("part of the index was skipped", cfg.require_index)
    elif i.index_state == "invalid" and i.structure == "valid":
        index.add(FAIL, f"corrupt: the {i.chunk_indexes} chunk indexes do not describe the {i.chunks} chunks in the file, so "
                  "seeking readers will miss or misread data", evidence={"index": "invalid"})
    elif i.index_state != "indexed":
        index.add(FAIL if cfg.require_index else WARN,
                  f"file is {'unindexed' if i.index_state == 'unindexed' else 'only partly indexed'} "
                  f"({i.chunk_indexes} chunk indexes for {i.chunks} chunks); readable, but slow to seek",
                  evidence={"index": i.index_state})
    if i.footer_present and not facts.partial and not facts.damaged and i.stats_message_count not in (None, facts.messages):
        structure.add(FAIL, f"corrupt: Statistics record claims {i.stats_message_count} messages, but {facts.messages} are present")

    limit = Check("LIMIT001", "Scan stayed within resource limits")
    if i.limits_total:
        first = i.limits_hit[0]
        limit.skip(f"{i.limits_total} item(s) skipped; first at offset {first['offset']}: {first['message']}", required=True)

    decode = Check("DECODE001", "Known payloads decode")
    for t in facts.topics.values():
        if t.decode_errors:
            decode.add(WARN, f"{t.decode_errors} of {t.count} messages could not be decoded: {t.decode_error}", topic=t.topic)
    for key, why in sorted(facts.events.unavailable.items()):
        decode.note(f"{key}: {why}")
    return [structure, crc, index, limit, decode]
