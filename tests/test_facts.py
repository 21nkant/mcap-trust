"""Bounded accumulators."""

from __future__ import annotations

import random

from mcap_trust.facts import SEC, Envelope, LogHist


def test_loghist_bucket_edges_are_tight():
    values = list(range(5000)) + [random.Random(1).randrange(1 << 60) for _ in range(5000)] + [1 << n for n in range(63)]
    for v in values:
        h = LogHist()
        h.add(v)
        low = h.quantile(0.5)
        assert low <= v and v - low <= v / 32


def test_loghist_quantiles_and_size():
    h, rng = LogHist(), random.Random(2)
    data = [int(rng.lognormvariate(17, 2)) for _ in range(20_000)]
    for v in data:
        h.add(v)
    data.sort()
    for q in (0.01, 0.5, 0.95, 0.99):
        want = data[int(q * (len(data) - 1))]
        assert abs(h.quantile(q) - want) <= want * 0.04
    assert h.max == data[-1] and len(h.buckets) < 1000


def test_envelope_is_bounded_and_keeps_minimum():
    e = Envelope(cap=64)
    for i in range(100_000):
        e.add(i * SEC // 10, 1000 + (i % 7))
    assert len(e.index) <= 64 and set(e.low) == {1000}
    assert e.window > SEC and e.points(e.window * 4)
