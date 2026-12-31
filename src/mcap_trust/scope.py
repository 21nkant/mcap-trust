"""Match topics that belong to the same robot, using namespaces only.

`/robot1/scan` belongs with `/robot1/tf`, never with `/robot2/tf`. A root topic such as
`/tf` serves every namespace that has nothing closer. No frame or robot names are assumed.
"""

from __future__ import annotations

from collections.abc import Iterable


def namespace(topic: str) -> tuple[str, ...]:
    return tuple(topic.strip("/").split("/")[:-1])


def basename(topic: str) -> str:
    return topic.rsplit("/", 1)[-1]


def sibling(topic: str, name: str) -> str:
    return "/" + "/".join((*namespace(topic), name))


def nearest(topic: str, candidates: Iterable[str]) -> list[str]:
    """Candidates sharing the longest namespace prefix with `topic`.

    A candidate in an unrelated namespace is accepted only when `topic` sits at the root
    and there is no other candidate, so one robot can never vouch for another.
    """
    ns = namespace(topic)
    names = list(candidates)
    scored = []
    for name in names:
        other = namespace(name)
        common = 0
        for a, b in zip(ns, other, strict=False):
            if a != b:
                break
            common += 1
        if other and not common and (ns or len(names) > 1):
            continue
        scored.append((common, name))
    top = max((s for s, _ in scored), default=0)
    return sorted(n for s, n in scored if s == top)


def nearest_one(topic: str, candidates: Iterable[str]) -> str | None:
    """The single best candidate, or None if there is none or the choice is ambiguous."""
    best = nearest(topic, candidates)
    depth = min((len(namespace(b)) for b in best), default=0)
    best = [b for b in best if len(namespace(b)) == depth]
    return best[0] if len(best) == 1 else None
