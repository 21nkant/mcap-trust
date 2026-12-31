"""Command line interface and the exit-code contract."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback

from . import __version__, links, report
from .config import Config, ConfigError, load_config
from .detectors import run_all
from .diff import compare, dump_profile, load_profile, summarize
from .facts import ScanFacts
from .results import (
    EXIT_INCONCLUSIVE,
    EXIT_INTERNAL,
    EXIT_PASS,
    EXIT_REGRESSION,
    EXIT_USAGE,
    FAIL,
    VERDICTS,
    Check,
    trust_exit,
)
from .scan import scan

EPILOG = """exit codes:
  0  pass
  1  recording not trustworthy
  2  usage or configuration error
  3  behavioral regression between trusted recordings
  4  inconclusive: a required check could not run, or a resource limit was hit
  5  I/O or internal error
"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mcap-trust", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=EPILOG,
        description="Check whether a ROS 2 MCAP recording can be trusted, and whether a run regressed.")
    p.add_argument("--version", action="version", version=f"mcap-trust {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="{audit,diff,profile}")

    def command(name: str, summary: str, **kw):
        s = sub.add_parser(name, help=summary, description=summary, epilog=EPILOG,
                           formatter_class=argparse.RawDescriptionHelpFormatter, **kw)
        s.add_argument("--config", metavar="TOML", help="recording contract and event definitions")
        s.add_argument("--strict", action="store_true", help="treat warnings as failures")
        s.add_argument("--json", metavar="FILE", help="write the JSON report")
        s.add_argument("--markdown", "--md", metavar="FILE", help="write the Markdown report")
        s.add_argument("--artifact-url", metavar="URL", help="hosted copy of the (candidate) recording, for Foxglove links")
        return s

    s = command("audit", "check whether a recording can be trusted", aliases=["check"])
    s.add_argument("bag", help="an .mcap file, or a rosbag2 directory holding exactly one")
    s = command("diff", "compare two runs aligned on events")
    s.add_argument("baseline", help="baseline .mcap, or a profile written by 'mcap-trust profile'")
    s.add_argument("candidate", help="candidate .mcap")
    s = command("profile", "save a compact baseline from a trusted recording")
    s.add_argument("bag", help="an .mcap file, or a rosbag2 directory holding exactly one")
    s.add_argument("-o", "--output", required=True, metavar="FILE", help="profile to write")
    return p


def _resolve(path: str) -> str:
    if not os.path.isdir(path):
        return path
    bags = sorted(n for n in os.listdir(path) if n.lower().endswith(".mcap"))
    if len(bags) == 1:
        return os.path.join(path, bags[0])
    if bags:
        raise ConfigError(f"{path}: contains {len(bags)} .mcap files; split recordings are not supported yet, so pass one file")
    raise ConfigError(f"{path}: contains no .mcap file")


def _check_outputs(args, inputs: list[str]) -> None:
    """Never let a report overwrite a recording, a config or another report."""
    outs = [o for o in (args.json, args.markdown, getattr(args, "output", None)) if o]
    def identities(path: str) -> set:
        ids: set = {os.path.normcase(os.path.realpath(path))}
        try:
            st = os.stat(path)
            ids.add((st.st_dev, st.st_ino))  # the same file under another name, such as a hard link
        except OSError:
            pass
        return ids

    seen = set().union(*(identities(i) for i in inputs if i))
    for o in outs:
        ids = identities(o)
        if ids & seen:
            raise ConfigError(f"refusing to overwrite {o}")
        seen |= ids


def _write(path: str, content: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def _emit(args, result: dict) -> None:
    if args.json:
        _write(args.json, json.dumps(result, indent=2, allow_nan=False) + "\n")
    if args.markdown:
        _write(args.markdown, report.markdown(result))
    print(report.text(result))


def _audit(args) -> int:
    bag = _resolve(args.bag)
    _check_outputs(args, [bag, args.config])
    url = links.check_artifact_url(args.artifact_url)
    cfg = load_config(args.config) if args.config else Config()
    facts = scan(bag, cfg)
    checks = run_all(facts, cfg)
    code = trust_exit(checks, args.strict)
    _emit(args, report.build("audit", code, VERDICTS[code], args.strict, cfg.fingerprint if args.config else None,
                             [("recording", c) for c in checks], {"recording": facts}, url, "recording"))
    return code


def _profile(args) -> int:
    bag = _resolve(args.bag)
    _check_outputs(args, [bag, args.config])
    if not args.config:
        raise ConfigError("profile needs --config with at least one event")
    url = links.check_artifact_url(args.artifact_url)
    cfg = load_config(args.config)
    if not cfg.events:
        raise ConfigError(f"{args.config}: a profile needs at least one [events.<name>] table")
    facts = scan(bag, cfg)
    checks = run_all(facts, cfg)
    run = summarize(facts, os.path.basename(bag), cfg)
    usable = Check("PROFILE001", "Events and metrics are usable as a baseline", required=True)
    for p in run.problems + [f"{k}: {why}" for k, why in sorted(run.unavailable.items())]:
        usable.skip(p, True)
    if not run.events:
        usable.skip("no configured event was detected", True)
    for m in run.metrics:
        if not m.complete:
            usable.skip(f"{m.metric} #{m.occurrence}: {m.reason}", True)
    checks.append(usable)
    code = trust_exit(checks, args.strict)
    if code == EXIT_PASS:
        _write(args.output, dump_profile(run, cfg, facts, args.strict))
    _emit(args, report.build("profile", code, VERDICTS[code], args.strict, cfg.fingerprint,
                             [("recording", c) for c in checks], {"recording": facts}, url, "recording"))
    print(f"Wrote {args.output}" if code == EXIT_PASS else f"No profile written: {VERDICTS[code]} recording")
    return code


def _diff(args) -> int:
    candidate = _resolve(args.candidate)
    is_profile = args.baseline.lower().endswith(".json")
    baseline = args.baseline if is_profile else _resolve(args.baseline)
    _check_outputs(args, [baseline, candidate, args.config])
    url = links.check_artifact_url(args.artifact_url)
    cfg = load_config(args.config) if args.config else None
    base = None
    if is_profile:
        base, embedded = load_profile(baseline)
        if cfg is None:
            cfg = embedded
        elif cfg.definition_fingerprint != embedded.definition_fingerprint:
            raise ConfigError(f"{baseline}: events or metric windows in {args.config} differ from the ones this profile "
                              "was made with; regenerate the profile")
    if cfg is None:
        raise ConfigError("diff needs --config (or a baseline profile, which embeds one)")
    if not cfg.events:
        raise ConfigError("diff needs at least one [events.<name>] table to align on")

    facts: dict[str, ScanFacts] = {}
    checks: list[tuple[str, Check]] = []
    if base:
        checks.append(("baseline", _same_contract(base.provenance, cfg, args.strict)))
    for side, path in (("baseline", None if is_profile else baseline), ("candidate", candidate)):
        if path:
            facts[side] = scan(path, cfg)
            checks += [(side, c) for c in run_all(facts[side], cfg)]
    code = trust_exit([c for _, c in checks], args.strict)
    rows = runs = None
    if code == EXIT_PASS:  # an untrusted or partly read run gets no behavioral verdict
        base = base or summarize(facts["baseline"], os.path.basename(baseline), cfg)
        cand = summarize(facts["candidate"], os.path.basename(candidate), cfg)
        results, rows = compare(base, cand, cfg)
        checks += [("candidate", c) for c in results]
        runs = (base, cand)
        if any(c.status == FAIL for c in results):
            code = EXIT_REGRESSION
        elif any(c.blocked for c in results):
            code = EXIT_INCONCLUSIVE
    _emit(args, report.build("diff", code, VERDICTS[code], args.strict, cfg.fingerprint, checks, facts, url,
                             "candidate", rows, runs, base.provenance if is_profile else None))
    return code


def _same_contract(made: dict, cfg: Config, strict: bool) -> Check:
    """A profile proves its bag met the contract of that day, not one written later."""
    c = Check("PROFILE002", "Baseline profile met the same trust contract", required=True)
    if made["contract_fingerprint"] != cfg.contract_fingerprint:
        c.skip("the trust requirements in --config differ from the ones this profile was accepted under, so the baseline was "
               "never checked against them; regenerate the profile, or diff against the original recording")
    if strict and not made["strict"]:
        c.skip("--strict is set, but this profile was accepted without it; regenerate it with --strict")
    return c


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        args = _parser().parse_args(argv)
        return {"audit": _audit, "check": _audit, "diff": _diff, "profile": _profile}[args.command](args)
    except SystemExit as e:  # argparse: 0 for --help and --version, 2 for bad usage
        return e.code if isinstance(e.code, int) else EXIT_USAGE
    except ConfigError as e:
        print(f"mcap-trust: {e}", file=sys.stderr)
        return EXIT_USAGE
    except MemoryError:
        print("mcap-trust: out of memory; lower the [limits] caps", file=sys.stderr)
        return EXIT_INCONCLUSIVE
    except OSError as e:
        print(f"mcap-trust: {e}", file=sys.stderr)
        return EXIT_INTERNAL
    except KeyboardInterrupt:
        print("mcap-trust: interrupted", file=sys.stderr)
        return EXIT_INTERNAL
    except Exception:  # a bug here must never look like "recording not trustworthy" (exit 1)
        traceback.print_exc()
        print("mcap-trust: internal error, please report it", file=sys.stderr)
        return EXIT_INTERNAL


def entrypoint() -> None:
    code = main()
    try:
        sys.stdout.flush()
    except OSError:  # reader closed the pipe
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = EXIT_INTERNAL
    sys.exit(code)
