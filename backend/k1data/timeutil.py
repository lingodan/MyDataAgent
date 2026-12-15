from __future__ import annotations

from datetime import UTC, datetime


def utc_now_iso() -> str:
    """UTC ISO-8601 timestamp with a trailing Z, stable for lexical sorting."""

    return (
        datetime.now(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
