"""Exit codes, outputs, strict config, links."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

import pytest

import synth
from helpers import EXAMPLE, config, write
from mcap_trust import cli
from mcap_trust.config import ConfigError, parse_duration
from mcap_trust.links import foxglove, rfc3339

EX = str(EXAMPLE)


def run(*args) -> int:
    return cli.main([str(a) for a in args])


@pytest.mark.parametrize(("args", "code"), [
    (["audit", "clean"], 0), (["check", "clean"], 0), (["audit", "crash_cut"], 1), (["audit", "frozen_camera"], 0),
    (["audit", "frozen_camera", "--strict"], 1), (["audit", "sim_realtime", "--config", EX], 4),
    (["diff", "baseline", "candidate_ok", "--config", EX], 0), (["diff", "baseline", "candidate_slow_stop", "--config", EX], 3),
    (["diff", "baseline", "candidate_no_stop", "--config", EX], 3), (["diff", "baseline", "crash_cut", "--config", EX], 1),
    (["diff", "crash_cut", "candidate_ok", "--config", EX], 1), (["diff", "baseline", "candidate_ok"], 2),
])
def test_exit_codes(bags, capsys, args, code):
    args = [bags(a) if a in synth.SCENARIOS else a for a in args]
    assert run(*args) == code
    assert f"(exit {code})" in capsys.readouterr().out or code == 2


def test_untrusted_candidate_gets_no_regression_verdict(bags, tmp_path):
    out = tmp_path / "r.json"
    assert run("diff", bags("baseline"), bags("frozen_camera"), "--config", EX, "--json", out) == 1
    r = json.loads(out.read_text())
    assert r["verdict"] == "untrusted" and "comparison" not in r


def test_usage_and_io_errors(bags, tmp_path, capsys):
    clean = bags("clean")
    assert run() == 2 and run("audit") == 2 and run("audit", clean, "--nope") == 2 and run("--version") == 0
    assert run("audit", tmp_path / "absent.mcap") == 5
    assert run("audit", clean, "--config", tmp_path / "absent.toml") == 5
    assert run("audit", clean, "--json", tmp_path / "no" / "dir.json") == 5
    assert run("audit", clean, "--artifact-url", "file:///x") == 2
    assert run("audit", tmp_path) == 2  # directory without a recording
    capsys.readouterr()


def test_never_overwrites_inputs(bags, tmp_path, capsys):
    clean = bags("clean")
    before = os.path.getsize(clean)
    assert run("audit", clean, "--json", clean) == 2
    assert run("audit", clean, "--json", tmp_path / "x", "--md", tmp_path / "x") == 2
    assert os.path.getsize(clean) == before
    capsys.readouterr()


def test_bag_directories(tmp_path, capsys):
    one = tmp_path / "bag"
    one.mkdir()
    write(one / "bag_0.mcap", [("/b", "std_msgs/msg/Bool", synth.T0, synth.boolean(1))])
    (one / "metadata.yaml").write_text("x")
    assert run("audit", one) == 0
    (one / "bag_1.mcap").write_bytes((one / "bag_0.mcap").read_bytes())
    assert run("audit", one) == 2 and "split recordings" in capsys.readouterr().err


@pytest.mark.parametrize(("error", "code"), [(RuntimeError("bug"), 5), (KeyboardInterrupt(), 5), (MemoryError(), 4)])
def test_internal_errors_never_exit_one(bags, monkeypatch, capsys, error, code):
    def boom(*a):
        raise error
    monkeypatch.setattr(cli, "scan", boom)
    assert run("audit", bags("clean")) == code
    capsys.readouterr()


def test_installed_entry_point(bags):
    r = subprocess.run([sys.executable, "-m", "mcap_trust", "audit", bags("crash_cut")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "UNTRUSTED" in r.stdout and not r.stderr


def test_json_report(bags, tmp_path, capsys):
    out = tmp_path / "r.json"
    run("audit", bags("frozen_camera"), "--config", EX, "--json", out, "--artifact-url", "https://x.io/a b.mcap?t=1&u=2")
    r = json.loads(out.read_text())
    assert r["schema_version"] == "1.0" and r["exit_code"] == 1 and r["config_fingerprint"].startswith("sha256:")
    f = r["findings"][0]
    assert f["id"] == "STALE001" and f["start_ns"].isdigit() and f["time"].endswith("Z")
    assert "ds.url=https%3A%2F%2Fx.io%2Fa%20b.mcap%3Ft%3D1%26u%3D2&time=" in f["foxglove_url"]
    assert r["recordings"]["recording"]["coverage"]["complete"] is True

    def walk(v, key=""):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif key.endswith("_ns"):
            assert v is None or isinstance(v, str), key
    walk(r)
    capsys.readouterr()


def test_markdown_escapes_topic_names(tmp_path, capsys):
    evil = "/x|<img src=x>\n[a](b)"
    msgs = [(evil, "std_msgs/msg/Bool", synth.T0 + i * 10**8, synth.boolean(1)) for i in range(60)]
    md = tmp_path / "r.md"
    cfg = tmp_path / "c.toml"
    cfg.write_text('version = 1\n[topics."/x|<img src=x>\\n[a](b)"]\nmin_hz = 50\n')
    assert run("audit", write(tmp_path / "a.mcap", msgs), "--config", cfg, "--md", md) == 1
    row = next(x for x in md.read_text().splitlines() if x.startswith("| FAIL"))
    assert "<img" not in row and "[a](b)" not in row and len(re.findall(r"(?<!\\)\|", row)) == 7
    capsys.readouterr()


def test_diff_reports(bags, tmp_path, capsys):
    md, js = tmp_path / "r.md", tmp_path / "r.json"
    assert run("diff", bags("baseline"), bags("candidate_slow_stop"), "--config", EX, "--md", md, "--json", js) == 3
    assert "REGRESSION" in md.read_text() and "| time\\_to\\_stop | 1 |" in md.read_text()
    r = json.loads(js.read_text())
    assert {c["metric"]: c["status"] for c in r["comparison"]}["time_to_stop"] == "fail"
    assert r["events"][0] == {"event": "motion_start", "occurrence": 1, "baseline_s": 0.0, "candidate_s": 0.0}
    capsys.readouterr()


def test_profile_workflow(bags, tmp_path, capsys):
    p = tmp_path / "base.json"
    assert run("profile", bags("baseline"), "--config", EX, "-o", p) == 0
    assert run("diff", p, bags("candidate_ok")) == 0
    assert run("diff", p, bags("candidate_slow_stop")) == 3
    looser = tmp_path / "loose.toml"
    looser.write_text(EXAMPLE.read_text().replace('abs = "150ms"', 'abs = "5s"'))
    assert run("diff", p, bags("candidate_slow_stop"), "--config", looser) == 0  # tolerances may change
    moved = tmp_path / "moved.toml"
    moved.write_text(EXAMPLE.read_text().replace("threshold = 0.1", "threshold = 0.2"))
    assert run("diff", p, bags("candidate_ok"), "--config", moved) == 2  # definitions may not
    for bad in ("{}", "[]", "nope", p.read_text().replace('"t_ns": "', '"t_ns": "x')):
        broken = tmp_path / "broken.json"
        broken.write_text(bad)
        assert run("diff", broken, bags("candidate_ok")) == 2
    capsys.readouterr()


def test_no_profile_from_an_untrusted_or_eventless_run(bags, tmp_path, capsys):
    p = tmp_path / "p.json"
    assert run("profile", bags("crash_cut"), "--config", EX, "-o", p) == 1 and not p.exists()
    assert run("profile", bags("candidate_no_stop"), "--config", EX, "-o", p) == 0
    assert run("profile", bags("clean"), "-o", p) == 2
    capsys.readouterr()


@pytest.mark.parametrize(("text", "why"), [
    ("nope = 1", "unknown key"), ("[recording]\nmin_duraton = \"1s\"", "min_duraton"), ("[recording]\nmin_duration = 5", "duration"),
    ("[recording]\nmin_duration = \"-5s\"", "duration"), ("[recording]\nmin_duration = \"5 s\"", "duration"),
    ("[recording]\nend_event = \"x\"", "unknown event"), ("[topics.\"/a\"]\nrequired = 1", "true or false"),
    ("[topics.\"/a\"]\nmin_hz = 0", "positive"), ("[topics.\"/a\"]\nmin_hz = nan", "number"), ("[topics.\"/a\"]\nstale = \"maybe\"", "one of"),
    ("[topics.\"/a\"]\nrole = \"tf\"\nrequired_edges = [[\"a\",\"b\"]]", "static transforms"), ("[topics.\"/tf_static\"]\nrequired_edges = [[\"a\"]]", "two different"),
    ("[limits]\nmax_record = 5", "size"), ("[clock]\nwindow = \"10ms\"", "at least 1s"), ("[recording]\nmin_duration = 2020-01-01", "dates"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"above\"\nfield = \"x\"", "threshold"), ("[events.e]\ntopic = \"/a\"\ntrigger = \"above\"\nthreshold = 1", "field"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"rising_edge\"\nfield = \"x\"\nthreshold = 1", "does not take"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"first_message\"\nafter = \"e\"", "circular"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"first_message\"\n[[durations]]\nname = \"d\"\nfrom = \"e\"\nto = \"f\"\ntolerance = { abs = \"1s\", rel = 0 }", "unknown event"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"first_message\"\n[[metrics]]\nname = \"m\"\ntopic = \"/a\"\nreduce = \"count\"\nwindow = { event = \"e\", from = \"0s\", to = \"1s\" }\ntolerance = { rel = 0.1 }", "abs"),
    ("[events.e]\ntopic = \"/a\"\ntrigger = \"first_message\"\n[[metrics]]\nname = \"m\"\ntopic = \"/a\"\nreduce = \"count\"\nwindow = { event = \"e\", from = \"1s\", to = \"0s\" }\ntolerance = { abs = 1, rel = 0.1 }", "later"),
])
def test_config_errors(text, why):
    with pytest.raises(ConfigError, match=why):
        config(text)


def test_config_error_exit_code(bags, tmp_path, capsys):
    c = tmp_path / "c.toml"
    for text in ("version = 2", "", "version = 1\nversion = 1", "not toml"):
        c.write_text(text)
        assert run("audit", bags("clean"), "--config", c) == 2
    capsys.readouterr()


def test_durations_and_timestamps():
    assert [parse_duration(x, "t") for x in ("1.5s", "200ms", "2m", "1h", "7ns", "3us")] == [
        1_500_000_000, 200_000_000, 120 * 10**9, 3600 * 10**9, 7, 3000]
    assert rfc3339(1_760_000_000_123_456_789) == "2025-10-09T08:53:20.123456789Z"
    assert rfc3339(None) is None and rfc3339(-1) is None and rfc3339(2**63 - 1) is not None
    assert foxglove(None, 1) is None and foxglove("https://a/b.mcap", None) is None
