from __future__ import annotations

import math
import posixpath
import re
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from openpyxl import load_workbook

from .errors import bad_request
from .models import SheetInfo

_CELL_REF = re.compile(r"^([A-Za-z]{1,3})(\d+)$")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _format_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, Decimal):
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    if isinstance(value, datetime):
        if value.time() == time(0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value).strip()


def _read_headers(worksheet: Any, max_columns: int) -> list[str]:
    iterator = worksheet.iter_rows(min_row=1, max_row=1)
    try:
        first_row = next(iterator)
    except StopIteration:
        return []
    raw: list[str | None] = []
    for cell in first_row:
        if cell.value is None:
            raw.append(None)
        else:
            raw.append(_format_scalar(cell.value))
    while raw and (raw[-1] is None or not str(raw[-1]).strip()):
        raw.pop()
    if len(raw) > max_columns:
        raise bad_request(
            f"工作表「{worksheet.title}」列数超过 {max_columns} 列限制"
        )
    return [value if value is not None else "" for value in raw]




def _looks_like_date_text(value: str) -> bool:
    text = value.strip()
    if not text or len(text) < 8 or len(text) > 32:
        return False
    if not any(mark in text for mark in ("-", "/", "年")):
        return False
    try:
        datetime.fromisoformat(text)
        return True
    except ValueError:
        pass
    for date_format in (
        "%Y/%m/%d",
        "%Y.%m.%d",
        "%Y年%m月%d日",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ):
        try:
            datetime.strptime(text, date_format)
            return True
        except ValueError:
            continue
    return False


def _infer_sheet_types(
    worksheet: Any,
    headers: list[str],
    max_columns: int,
    sample_rows: int = 20,
) -> dict[str, str]:
    """Infer conservative import types from a bounded sample of data rows."""

    if not headers:
        return {}
    states = [
        {"count": 0, "integer": True, "numeric": True, "date": True, "other": False}
        for _ in headers
    ]
    try:
        for row_index, row in enumerate(
            worksheet.iter_rows(min_row=2, max_row=sample_rows + 1, values_only=True),
            start=0,
        ):
            if row_index >= sample_rows:
                break
            for index in range(min(len(headers), max_columns)):
                value = row[index] if index < len(row) else None
                if value is None:
                    continue
                if isinstance(value, str) and not value.strip():
                    continue
                state = states[index]
                state["count"] += 1
                if isinstance(value, bool):
                    state["integer"] = False
                    state["numeric"] = False
                    state["date"] = False
                    state["other"] = True
                    continue
                if isinstance(value, int):
                    state["numeric"] = True
                    state["date"] = False
                    continue
                if isinstance(value, float):
                    state["integer"] = False
                    if math.isnan(value) or math.isinf(value):
                        state["numeric"] = False
                        state["other"] = True
                    state["date"] = False
                    continue
                if isinstance(value, Decimal):
                    state["integer"] = False
                    if not value.is_finite():
                        state["numeric"] = False
                        state["other"] = True
                    state["date"] = False
                    continue
                if isinstance(value, (datetime, date)):
                    state["integer"] = False
                    state["numeric"] = False
                    continue
                if isinstance(value, str) and _looks_like_date_text(value):
                    state["integer"] = False
                    state["numeric"] = False
                    continue
                state["integer"] = False
                state["numeric"] = False
                state["date"] = False
                state["other"] = True
    except Exception:  # noqa: BLE001  # pragma: no cover - inference is best effort
        return {}
    inferred: dict[str, str] = {}
    for header, state in zip(headers, states, strict=False):
        if not header or not header.strip():
            continue
        if state["count"] == 0 or state["other"]:
            inferred[header] = "text"
        elif state["integer"]:
            inferred[header] = "integer"
        elif state["numeric"]:
            inferred[header] = "decimal"
        elif state["date"]:
            inferred[header] = "date"
        else:
            inferred[header] = "text"
    return inferred


def inspect_workbook(path: Path, max_columns: int = 512, max_sheets: int = 200) -> list[SheetInfo]:
    """Read sheet names, headers and estimated row counts with openpyxl read-only mode."""

    if not path.is_file():
        raise bad_request("上传文件不存在或已清理，请重新上传")
    if not zipfile.is_zipfile(path):
        raise bad_request("无法读取 .xlsx 文件：文件可能受密码保护或不是有效的 xlsx")
    try:
        workbook = load_workbook(
            filename=path,
            read_only=True,
            data_only=True,
            keep_links=False,
        )
    except Exception as exc:  # openpyxl wraps several zip/XML failures
        message = str(exc).lower()
        if "encrypt" in message or "password" in message:
            raise bad_request("文件受密码保护，无法读取") from exc
        raise bad_request(f"无法读取 .xlsx 文件: {exc}") from exc

    try:
        names = list(workbook.sheetnames)
        if not names:
            raise bad_request("工作簿中没有工作表")
        if len(names) > max_sheets:
            raise bad_request(f"工作簿工作表数量超过 {max_sheets} 个限制")
        sheets: list[SheetInfo] = []
        for name in names:
            worksheet = workbook[name]
            headers = _read_headers(worksheet, max_columns)
            max_row = worksheet.max_row
            row_count = None if max_row is None else max(0, int(max_row) - 1)
            inferred_types = _infer_sheet_types(worksheet, headers, max_columns)
            sheets.append(
                SheetInfo(
                    name=name,
                    row_count=row_count,
                    headers=headers,
                    inferred_types=inferred_types,
                )
            )
        return sheets
    except Exception as exc:
        if getattr(exc, "status_code", None) == 400:
            raise
        raise bad_request(f"无法读取 .xlsx 文件: {exc}") from exc
    finally:
        workbook.close()


def _worksheet_targets(archive: zipfile.ZipFile) -> dict[str, str]:
    """Map sheet display name to worksheet XML path inside the xlsx package."""

    try:
        workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
        rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError):
        return {}

    relationships: dict[str, str] = {}
    for relationship in rels_root:
        if _local_name(relationship.tag) != "Relationship":
            continue
        rel_id = relationship.get("Id")
        target = relationship.get("Target")
        rel_type = relationship.get("Type") or ""
        if rel_id and target and rel_type.endswith("/worksheet"):
            relationships[rel_id] = target

    result: dict[str, str] = {}
    for sheet in workbook_root.iter():
        if _local_name(sheet.tag) != "sheet":
            continue
        name = sheet.get("name")
        rel_id = sheet.get(
            "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        )
        if not name or not rel_id:
            continue
        target = relationships.get(rel_id)
        if not target:
            continue
        if target.startswith("/"):
            normalized = target.lstrip("/")
        else:
            normalized = posixpath.normpath(posixpath.join("xl", target))
        result[name] = normalized
    return result


def find_uncached_formula(
    path: Path, sheet_name: str
) -> tuple[str, int, int] | None:
    """Find the first formula cell whose cached result is absent.

    openpyxl's data_only mode cannot distinguish a blank cell from a formula
    without a cached value. xlsx stores the cached value in a sibling <v>
    element, so a small streaming XML pass closes that gap while keeping the
    importer memory-bounded.
    """

    try:
        with zipfile.ZipFile(path) as archive:
            target = _worksheet_targets(archive).get(sheet_name)
            if not target or target not in archive.namelist():
                return None
            with archive.open(target) as stream:
                for _event, element in ET.iterparse(stream, events=("end",)):
                    tag = _local_name(element.tag)
                    if tag == "row":
                        element.clear()
                        continue
                    if tag != "c":
                        continue
                    has_formula = False
                    cached = False
                    for child in element:
                        child_tag = _local_name(child.tag)
                        if child_tag == "f":
                            has_formula = True
                        elif child_tag == "v" and child.text not in (None, ""):
                            cached = True
                    if has_formula and not cached:
                        reference = element.get("r") or "?"
                        match = _CELL_REF.match(reference)
                        if match:
                            column = _column_number(match.group(1))
                            row = int(match.group(2))
                        else:
                            column, row = 0, 0
                        return reference, row, column
                    element.clear()
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return None
    return None


def _column_number(letters: str) -> int:
    value = 0
    for char in letters.upper():
        value = value * 26 + (ord(char) - ord("A") + 1)
    return value
