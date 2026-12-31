"""Viewer links and copyable timestamps. Nothing is uploaded or opened."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from .config import ConfigError


def rfc3339(ns: int | None) -> str | None:
    """Nanosecond-precision UTC timestamp, or None if outside the representable range."""
    if ns is None or ns < 0:
        return None
    sec, frac = divmod(ns, 1_000_000_000)
    try:
        return datetime.fromtimestamp(sec, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"
    except (OverflowError, OSError, ValueError):
        return None


def check_artifact_url(url: str | None) -> str | None:
    if url is None:
        return None
    try:
        parts = urlsplit(url)
        ok = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        ok = False
    if not ok:
        raise ConfigError(f"--artifact-url: expected an http(s) URL, got {url!r}")
    return url


def foxglove(url: str | None, ns: int | None) -> str | None:
    """Documented remote-file deep link; needs a hosted copy that Foxglove can fetch."""
    t = rfc3339(ns)
    if not url or not t:
        return None
    return f"https://app.foxglove.dev/~/view?ds=remote-file&ds.url={quote(url, safe='')}&time={quote(t, safe='')}"


def local_commands(path: str) -> dict[str, str]:
    full = os.path.abspath(path)
    if sys.platform == "win32":
        opener = f'start "" "{full}"'
    else:
        opener = f"{'open' if sys.platform == 'darwin' else 'foxglove-studio'} '" + full.replace("'", "'\\''") + "'"
    return {"foxglove": opener, "rerun": "rerun " + (f'"{full}"' if sys.platform == "win32" else opener.split(" ", 1)[1])}
