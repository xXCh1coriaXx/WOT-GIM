"""Lazy-loaded Replay Lab helpers for WOT G.I.M. web API."""

from typing import Any


def _replay_lab() -> Any:
    """Import replay_lab on first use to keep server startup fast."""
    import replay_lab
    return replay_lab
