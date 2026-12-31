"""Streaming benchmark: throughput and peak memory for `mcap-trust audit`.

    python bench/benchmark.py                  # about 75 MB per codec, plus a 4x file
    python bench/benchmark.py --mb 100 --json bench/out/results.json
    python bench/benchmark.py --file big.mcap  # measure a recording you already have

Each scan runs in its own process. Memory is sampled from outside by psutil; on Windows
the kernel's own peak-working-set counter is used as well, so short peaks are not missed.
Files are read once before timing, so throughput reflects CPU cost, not disk speed.
Exits non-zero if peak memory grows with file size.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import synth  # noqa: E402

MiB = 1 << 20
CHILD = """
import json, sys, time
from mcap_trust.config import Config
from mcap_trust.scan import scan
from mcap_trust.detectors import run_all
t = time.perf_counter()
f = scan(sys.argv[1], Config())
checks = run_all(f, Config())
s = time.perf_counter() - t
print(json.dumps({"seconds": s, "messages": f.messages, "bytes": f.integrity.size, "structure": f.integrity.structure,
                  "payload": sum(t.bytes for t in f.topics.values()), "chunks": f.integrity.chunks}))
"""


def generate(path: Path, mb: float, codec: str) -> None:
    """A camera, lidar and 200 Hz IMU drive, sized so the file itself is about `mb` MB."""
    if codec == "small":  # worst case: almost nothing but 330-byte IMU messages
        duration, args, codec = mb / 0.8, {"imu_hz": 2000}, ""
    else:
        duration, args = mb * (1.9 if codec else 1) / 4.2, {"pixels": (480, 360), "points": 20_000, "imu_hz": 200}
    synth.Drive(duration=duration, brake=duration - 5, **args).write(path, compression=codec, chunk_size=4 * MiB)


def measure(path: Path, repeat: int = 3) -> dict:
    """Best time and worst peak memory over `repeat` runs."""
    with open(path, "rb") as f:  # warm the page cache
        while f.read(16 * MiB):
            pass
    best: dict = {}
    peak = 0
    for _ in range(repeat):
        p = subprocess.Popen([sys.executable, "-c", CHILD, str(path)], stdout=subprocess.PIPE, text=True)
        # A venv launcher on Windows runs the interpreter as a child, so watch the whole tree.
        root = psutil.Process(p.pid)
        while p.poll() is None:
            try:
                for proc in (root, *root.children(recursive=True)):
                    m = proc.memory_info()
                    peak = max(peak, getattr(m, "peak_wset", m.rss), m.rss)
            except psutil.NoSuchProcess:
                pass
            time.sleep(0.005)
        r = json.loads(p.stdout.read())
        if p.returncode:
            raise SystemExit(f"scan of {path} failed")
        if not best or r["seconds"] < best["seconds"]:
            best = r
    return {**best, "file_mb": best["bytes"] / 1e6, "mb_per_s": best["bytes"] / 1e6 / best["seconds"],
            "payload_mb_per_s": best["payload"] / 1e6 / best["seconds"],
            "msg_per_s": best["messages"] / best["seconds"], "peak_rss_mib": peak / MiB}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mb", type=float, default=75, help="approximate size of each file in MB (default 75)")
    ap.add_argument("--scale", type=float, default=4, help="size ratio for the flat-memory check (default 4)")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--json", metavar="FILE", help="also write results as JSON")
    ap.add_argument("--file", action="append", help="measure an existing recording instead")
    a = ap.parse_args()

    rows = []
    with tempfile.TemporaryDirectory(prefix="mcap-trust-bench-") as tmp:
        if a.file:
            jobs = [(Path(f).name, Path(f)) for f in a.file]
        else:
            plan = [("uncompressed", "", 1), ("zstd", "zstd", 1), ("lz4", "lz4", 1), (f"uncompressed x{a.scale:g}", "", a.scale),
                    (f"zstd x{a.scale:g}", "zstd", a.scale), ("small messages", "small", 1)]
            jobs = [(name, Path(tmp) / f"{i}.mcap") for i, (name, *_) in enumerate(plan)]
            script = [[sys.executable, __file__, "--generate", str(p), str(a.mb * k), codec or "none"]
                      for (_, p), (_, codec, k) in zip(jobs, plan, strict=True)]
            with ThreadPoolExecutor(min(len(script), max(1, (os.cpu_count() or 2) // 2))) as ex:
                for r in ex.map(lambda c: subprocess.run(c, check=False).returncode, script):
                    if r:
                        raise SystemExit("could not generate the benchmark files")
        for name, path in jobs:  # one at a time, so scans never compete with each other
            rows.append({"name": name, **measure(path, a.repeat)})

    print(f"{platform.platform()}, Python {platform.python_version()}, {platform.processor()}\n")
    print("| Recording | File MB | Messages | File MB/s | Payload MB/s | Messages/s | Peak RSS MiB |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        print(f"| {r['name']} | {r['file_mb']:.0f} | {r['messages']:,} | {r['mb_per_s']:,.0f} | {r['payload_mb_per_s']:,.0f} "
              f"| {r['msg_per_s']:,.0f} | {r['peak_rss_mib']:.0f} |")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({"platform": platform.platform(), "python": platform.python_version(),
                                            "results": rows}, indent=2) + "\n", encoding="utf-8")
    if a.file:
        return 0
    ok = all(r["structure"] == "valid" for r in rows)
    print()
    for small, big in ((rows[0], rows[3]), (rows[1], rows[4])):
        growth = big["peak_rss_mib"] - small["peak_rss_mib"]
        extra = big["file_mb"] - small["file_mb"]
        flat = growth < 8 and growth < 0.05 * extra
        ok = ok and flat
        print(f"{'OK  ' if flat else 'FAIL'} {small['name']}: {extra:+.0f} MB of file changed peak memory by {growth:+.1f} MiB")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--generate":
        generate(Path(sys.argv[2]), float(sys.argv[3]), "" if sys.argv[4] == "none" else sys.argv[4])
        sys.exit(0)
    sys.exit(main())
