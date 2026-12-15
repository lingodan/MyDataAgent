from __future__ import annotations

import unicodedata

from .errors import ApiException, conflict

MAX_DATASET_NAME_LENGTH = 120


def normalize_dataset_name(name: str) -> str:
    """Canonical comparison key: NFKC, trim surrounding whitespace, casefold."""

    return unicodedata.normalize("NFKC", name).strip().casefold()


def suggest_unique_dataset_name(name: str, taken: set[str]) -> str:
    """Return a display name whose normalized key is not in ``taken``."""

    base = unicodedata.normalize("NFKC", name).strip()
    if not base:
        base = "数据集"
    if normalize_dataset_name(base) not in taken:
        return base

    counter = 2
    while True:
        suffix = f" ({counter})"
        budget = MAX_DATASET_NAME_LENGTH - len(suffix)
        if len(base) > budget:
            stem = base[:budget].rstrip()
        else:
            stem = base
        candidate = f"{stem}{suffix}"
        if normalize_dataset_name(candidate) not in taken:
            return candidate
        counter += 1


def duplicate_dataset_name_error(
    name: str, taken: set[str]
) -> ApiException:
    suggestion = suggest_unique_dataset_name(name, taken)
    message = (
        f"数据集名称「{name}」已存在，请使用其他名称，"
        f"建议名称：「{suggestion}」"
    )
    return conflict(message, suggested_name=suggestion)
