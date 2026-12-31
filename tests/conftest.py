from __future__ import annotations

import pytest

import synth


@pytest.fixture(scope="session")
def bags(tmp_path_factory):
    """Lazily generated scenario recordings, shared across the session. Do not modify them."""
    root = tmp_path_factory.mktemp("bags")

    def get(name: str, compression: str = "zstd") -> str:
        path = root / f"{name}-{compression or 'none'}.mcap"
        if not path.exists():
            synth.make(name, path, compression)
        return str(path)

    return get
