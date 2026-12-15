from __future__ import annotations

import math
import time
from datetime import date, datetime
from datetime import time as time_value
from decimal import Decimal
from typing import Any
from uuid import UUID

from .models import ColumnInfo, TableResult


def normalize_decimal(value: Decimal) -> str:
    """Render a Decimal exactly, without trailing zeros or scientific notation."""

    if value.is_nan() or value.is_infinite():
        return str(value)
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def json_safe(value: Any) -> Any:
    """Convert DuckDB/Python values into JSON-safe values.

    Decimals become exact decimal strings so money never loses precision in
    JSON transport. Date/time values become ISO-8601 strings.
    """

    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Decimal):
        return normalize_decimal(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time_value)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<binary {len(value)} bytes>"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    return str(value)


def table_from_cursor(
    cursor: Any,
    max_rows: int,
    started_monotonic: float,
    *,
    tables: list[Any] | None = None,
) -> TableResult:
    description = cursor.description or []
    columns = [ColumnInfo(name=str(item[0]), type=str(item[1])) for item in description]
    raw_rows = cursor.fetchmany(max_rows + 1)
    truncated = len(raw_rows) > max_rows
    rows = [[json_safe(value) for value in row] for row in raw_rows[:max_rows]]
    elapsed_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
    return TableResult(
        columns=columns,
        rows=rows,
        truncated=truncated,
        elapsed_ms=elapsed_ms,
        tables=tables or [],
    )
