"""Compile dotted field paths such as `twist.twist.linear.x` against a ros2msg schema.

A run of fixed-size fields has a length that depends only on the starting alignment,
so it compiles to an eight-entry table. Skipping a 36-element covariance is one lookup.
"""

from __future__ import annotations

import re

from .cursor import CdrError, Cursor


class PathError(ValueError):
    """The path does not name a numeric field of this schema."""


PRIMITIVES = {
    "bool": "B", "byte": "B", "char": "B", "uint8": "B", "int8": "b", "int16": "h", "uint16": "H",
    "int32": "i", "uint32": "I", "int64": "q", "uint64": "Q", "float32": "f", "float64": "d",
}
_SIZES = {"b": 1, "B": 1, "h": 2, "H": 2, "i": 4, "I": 4, "f": 4, "q": 8, "Q": 8, "d": 8}
_TIME = [("sec", "int32", None), ("nanosec", "uint32", None)]
_BUILTIN = {"builtin_interfaces/Time": _TIME, "builtin_interfaces/Duration": _TIME}
_FIELD = re.compile(r"^([\w/]+)(<=\d+)?(\[(<=)?(\d*)\])?\s+(\w+)(.*)$")
_STEP = re.compile(r"^(\w+)(?:\[(\d+)\])?$")
_MAX_DEPTH = 32
_MAX_STEPS = 20_000  # work allowed per path; nested fixed arrays multiply otherwise


class _Budget:
    __slots__ = ("left",)

    def __init__(self):
        self.left = _MAX_STEPS

    def spend(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise PathError("the schema is too large to index: nested fixed arrays expand to too many fields")


# A definition is [(field, type, count)]; count None = scalar, -1 = sequence, n = fixed array.


def parse_ros2msg(root: str, text: str) -> dict[str, list]:
    """Parse a concatenated ros2msg schema into {type: fields}."""
    defs: dict[str, list] = dict(_BUILTIN)
    current = root
    defs[root] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("====="):
            continue
        if line.startswith("MSG:"):
            parts = line[4:].strip().split("/")
            current = f"{parts[0]}/{parts[-1]}"
            defs[current] = []
            continue
        line = line.split("#", 1)[0].strip() if not re.search(r"[\"'].*#", line) else line
        m = _FIELD.match(line)
        if not m:
            continue
        typ, _, arr, bounded, n, name, rest = m.groups()
        if rest.lstrip().startswith("="):  # constant
            continue
        count = None if arr is None else (int(n) if n and not bounded else -1)
        defs[current].append((name, _qualify(typ, current), count))
    return defs


def _qualify(typ: str, owner: str) -> str:
    if typ in PRIMITIVES or typ in ("string", "wstring"):
        return typ
    if typ == "Header":
        return "std_msgs/Header"
    if typ in ("time", "duration"):
        return "builtin_interfaces/Time"
    parts = typ.split("/")
    return f"{parts[0]}/{parts[-1]}" if len(parts) > 1 else f"{owner.split('/')[0]}/{typ}"


class FieldPath:
    """Compiled path; call with (buf, start, end) to get a float."""

    __slots__ = ("ops", "code")

    def __init__(self, ops: list, code: str):
        self.ops, self.code = ops, code

    def __call__(self, buf, start: int, end: int) -> float:
        c = Cursor(buf, start, end)
        _run(self.ops, c)
        return float(c.read(self.code))


def _run(ops: list, c: Cursor) -> None:
    for kind, arg in ops:
        if kind == "fix":
            c.skip(arg[(c.pos - c.origin) & 7])
        elif kind == "str":
            c.skip(c.u32())
        elif kind == "seq":
            n = c.u32()
            if n:
                size, align = arg
                c.align(align)
                c.skip(n * size)
        elif kind == "len":  # indexing into a sequence
            if arg >= c.u32():
                raise CdrError(f"sequence has no element {arg}")
        else:  # "each": sequence of variable-size elements
            n = c.u32()
            if n > c.end - c.pos:
                raise CdrError("sequence length exceeds the payload")
            for _ in range(n):
                _run(arg, c)


def _fix(ops: list, code: str, n: int) -> None:
    size = _SIZES[code]
    table = tuple((-m % size) + size * n for m in range(8))
    if ops and ops[-1][0] == "fix":
        prev = ops.pop()[1]
        table = tuple(prev[m] + table[(m + prev[m]) & 7] for m in range(8))
    ops.append(("fix", table))


def _skip(ops: list, defs: dict, typ: str, count: int | None, depth: int, budget: _Budget) -> None:
    budget.spend()
    if depth > _MAX_DEPTH:
        raise PathError("schema nests too deeply")
    if count == 0:
        return
    if typ in PRIMITIVES:
        code = PRIMITIVES[typ]
        if count == -1:
            ops.append(("seq", (_SIZES[code], _SIZES[code])))
        else:
            _fix(ops, code, count or 1)
        return
    if typ == "wstring":
        raise PathError("wstring fields before the requested field are not supported")
    if count == -1:
        inner: list = []
        _skip(inner, defs, typ, None, depth + 1, budget)
        ops.append(("each", inner))
        return
    if count and count > 4096:
        raise PathError("fixed array is too large to index")
    for _ in range(count or 1):
        budget.spend()
        if typ == "string":
            ops.append(("str", None))
        else:
            for _, t, n in _fields(defs, typ):
                _skip(ops, defs, t, n, depth + 1, budget)


def _fields(defs: dict, typ: str) -> list:
    if typ not in defs:
        raise PathError(f"type {typ} is not defined in the schema")
    # rosidl gives empty messages one dummy byte.
    return defs[typ] or [("structure_needs_at_least_one_member", "uint8", None)]


def compile_path(defs: dict, root: str, path: str) -> FieldPath:
    ops: list = []
    budget = _Budget()
    typ = root
    steps = path.split(".")
    for i, step in enumerate(steps):
        m = _STEP.match(step)
        if not m:
            raise PathError(f"invalid path step {step!r}")
        name, idx = m.group(1), m.group(2)
        for fname, ftyp, count in _fields(defs, typ):
            if fname == name:
                break
            _skip(ops, defs, ftyp, count, 0, budget)
        else:
            raise PathError(f"{typ} has no field {name!r}")
        if (count is None) != (idx is None):
            raise PathError(f"{name!r} is {'not ' if count is None else ''}an array")
        if idx is not None:
            k = int(idx)
            if k > 4096:
                raise PathError("array index above 4096")
            if count == -1:
                ops.append(("len", k))
            elif k >= count:
                raise PathError(f"{name!r} has only {count} elements")
            if k:
                _skip(ops, defs, ftyp, k, 0, budget)
        typ = ftyp
        if typ in PRIMITIVES or typ in ("string", "wstring"):
            if i != len(steps) - 1:
                raise PathError(f"{name!r} is a {typ} and has no fields")
            if typ not in PRIMITIVES:
                raise PathError(f"{path!r} is a {typ}, not a number")
            return FieldPath(ops, PRIMITIVES[typ])
    raise PathError(f"{path!r} names a message, not a number")
