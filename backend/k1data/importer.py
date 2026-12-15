from __future__ import annotations

import logging
import math
import shutil
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

import duckdb
from openpyxl import load_workbook

from .errors import ImportCellError
from .models import ColumnSpec, ColumnType
from .result import normalize_decimal
from .workbook import _format_scalar, find_uncached_formula

logger = logging.getLogger("k1data.importer")

BATCH_SIZE = 1_000
DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y.%m.%d %H:%M:%S",
    "%Y年%m月%d日 %H:%M:%S",
)


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _column_letter(one_based: int) -> str:
    letters = ""
    number = one_based
    while number > 0:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def _display(value: Any) -> str:
    text = _format_scalar(value)
    if len(text) > 120:
        return text[:117] + "..."
    return text


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _to_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        return None if not value.strip() else value
    if isinstance(value, datetime):
        if value.time() == time(0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return normalize_decimal(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    text = str(value)
    return None if not text.strip() else text


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        return Decimal(1 if value else 0)
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("不是有效数字")
        return Decimal(str(value))
    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, str):
        cleaned = (
            value.replace(",", "")
            .replace(" ", "")
            .replace("\u3000", "")
            .replace("￥", "")
            .replace("¥", "")
            .replace("元", "")
            .strip()
        )
        if not cleaned:
            raise ValueError("值为空")
        negative = cleaned.startswith("(") and cleaned.endswith(")")
        if negative:
            cleaned = "-" + cleaned[1:-1]
        percent = cleaned.endswith("%")
        if percent:
            cleaned = cleaned[:-1]
        try:
            decimal_value = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError("不是有效数字") from exc
        if percent:
            decimal_value = decimal_value / Decimal(100)
    else:
        raise TypeError("不是有效数字")

    if decimal_value.is_nan() or decimal_value.is_infinite():
        raise ValueError("不是有效数字")
    with localcontext() as context:
        context.prec = 60
        normalized = decimal_value.normalize()
        if normalized != 0 and normalized.as_tuple().exponent < -8:
            raise ValueError("金额最多支持 8 位小数")
        if normalized != 0 and normalized.adjusted() > 29:
            raise ValueError("金额超出 DECIMAL(38,8) 范围")
        return decimal_value.quantize(Decimal("0.00000001"))


def _to_integer(value: Any) -> int:
    decimal_value = _to_decimal(value)
    if decimal_value != decimal_value.to_integral_value():
        raise ValueError("必须是整数")
    integer = int(decimal_value)
    if integer < -(2**63) or integer > 2**63 - 1:
        raise ValueError("整数超出 BIGINT 范围")
    return integer


def _to_date(value: Any, epoch: datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool):
        raise TypeError("不是有效日期")
    if isinstance(value, (int, float, Decimal)):
        try:
            return (epoch + timedelta(days=float(value))).date()
        except (OverflowError, ValueError) as exc:
            raise ValueError("不是有效日期") from exc
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("值为空")
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            pass
        for date_format in DATE_FORMATS:
            try:
                return datetime.strptime(text, date_format).date()
            except ValueError:
                continue
        raise ValueError("不支持的日期格式")
    raise TypeError("不是有效日期")


class ExcelParquetImporter:
    """Convert one worksheet to a typed Parquet file using bounded batches."""

    def import_sheet(
        self,
        source: Path,
        sheet_name: str,
        columns: list[ColumnSpec],
        parquet_path: Path,
        staging: Path,
        progress: Callable[[int], None] | None = None,
        max_columns: int = 512,
    ) -> int:
        if not columns:
            raise ImportCellError("工作表没有可用字段", "A1", 1, 1)

        uncached = find_uncached_formula(source, sheet_name)
        if uncached is not None:
            reference, row, column = uncached
            raise ImportCellError(
                "公式没有缓存结果，无法导入",
                reference,
                max(row, 0),
                max(column, 0),
            )

        try:
            workbook = load_workbook(
                filename=source,
                read_only=True,
                data_only=True,
                keep_links=False,
            )
        except Exception as exc:
            raise RuntimeError(f"无法读取 .xlsx 文件: {exc}") from exc

        try:
            if sheet_name not in workbook.sheetnames:
                raise ImportCellError(f"工作表不存在: {sheet_name}", "A1", 1, 1)
            worksheet = workbook[sheet_name]
            max_column = worksheet.max_column
            if max_column is not None and int(max_column) > max_columns:
                raise ImportCellError(
                    f"工作表列数超过 {max_columns} 列限制", "A1", 1, 1
                )
            self._validate_header(worksheet, columns)
            return self._stream_rows(
                worksheet=worksheet,
                columns=columns,
                parquet_path=parquet_path,
                staging=staging,
                progress=progress,
                epoch=workbook.epoch,
            )
        finally:
            workbook.close()

    def _validate_header(self, worksheet: Any, columns: list[ColumnSpec]) -> None:
        iterator = worksheet.iter_rows(min_row=1, max_row=1)
        try:
            header_row = list(next(iterator))
        except StopIteration:
            raise ImportCellError("工作表为空，第一行必须是表头", "A1", 1, 1) from None
        width = max(len(columns), len(header_row))
        for index in range(width):
            actual = ""
            if index < len(header_row):
                value = header_row[index].value
                if value is not None:
                    actual = _format_scalar(value)
            reference = f"{_column_letter(index + 1)}1"
            if index >= len(columns):
                if actual.strip():
                    raise ImportCellError(
                        "表头列数超过导入字段数", reference, 1, index + 1
                    )
                continue
            expected = columns[index].name
            if actual.strip() != expected:
                raise ImportCellError(
                    f"表头不一致：期望「{expected}」，实际「{actual.strip()}」",
                    reference,
                    1,
                    index + 1,
                )

    def _stream_rows(
        self,
        *,
        worksheet: Any,
        columns: list[ColumnSpec],
        parquet_path: Path,
        staging: Path,
        progress: Callable[[int], None] | None,
        epoch: datetime,
    ) -> int:
        parquet_path.parent.mkdir(parents=True, exist_ok=True)
        database_path = staging / "import.duckdb"
        connection: duckdb.DuckDBPyConnection | None = None
        row_count = 0
        batch: list[tuple[Any, ...]] = []
        try:
            connection = duckdb.connect(str(database_path))
            connection.execute("SET threads=2")
            connection.execute(
                f"SET temp_directory = {_sql_literal(str(staging / 'duckdb-tmp'))}"
            )
            definitions = ", ".join(
                f"{_quote_identifier(column.name)} {ColumnType.parse(column.type).duckdb_type}"
                for column in columns
            )
            connection.execute(f"CREATE TABLE data_rows ({definitions})")
            placeholders = ",".join("?" for _ in columns)
            insert_sql = f"INSERT INTO data_rows VALUES ({placeholders})"

            fallback_row = 1
            for row in worksheet.iter_rows(min_row=2):
                fallback_row += 1
                excel_row = fallback_row
                for cell in row:
                    cell_row = getattr(cell, "row", None)
                    if cell_row:
                        excel_row = int(cell_row)
                        break
                if not any(not _is_blank(cell.value) for cell in row):
                    continue
                values: list[Any] = [None] * len(columns)
                for index, cell in enumerate(row):
                    if index >= len(columns):
                        if not _is_blank(cell.value):
                            reference = f"{_column_letter(index + 1)}{excel_row}"
                            raise ImportCellError(
                                "数据超出表头列范围",
                                reference,
                                excel_row,
                                index + 1,
                            )
                        continue
                    values[index] = self._convert_cell(
                        cell=cell,
                        column=columns[index],
                        excel_row=excel_row,
                        index=index,
                        epoch=epoch,
                    )
                batch.append(tuple(values))
                row_count += 1
                if len(batch) >= BATCH_SIZE:
                    connection.executemany(insert_sql, batch)
                    batch.clear()
                    if progress:
                        progress(row_count)
            if batch:
                connection.executemany(insert_sql, batch)
                batch.clear()
            if progress:
                progress(row_count)
            connection.execute(
                f"COPY (SELECT * FROM data_rows) TO {_sql_literal(str(parquet_path))} "
                "(FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            return row_count
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # best-effort cleanup
                    logger.debug("关闭导入连接失败", exc_info=True)
            for suffix in ("", ".wal"):
                candidate = Path(str(database_path) + suffix)
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass
            shutil.rmtree(staging / "duckdb-tmp", ignore_errors=True)

    def _convert_cell(
        self,
        *,
        cell: Any,
        column: ColumnSpec,
        excel_row: int,
        index: int,
        epoch: datetime,
    ) -> Any:
        value = cell.value
        if _is_blank(value):
            return None
        data_type = getattr(cell, "data_type", None)
        if data_type == "e":
            raise ImportCellError(
                f"单元格包含错误值: {value}",
                f"{_column_letter(index + 1)}{excel_row}",
                excel_row,
                index + 1,
            )
        column_type = ColumnType.parse(column.type)
        try:
            if column_type is ColumnType.TEXT:
                return _to_text(value)
            if column_type is ColumnType.INTEGER:
                return _to_integer(value)
            if column_type is ColumnType.DECIMAL:
                return _to_decimal(value)
            return _to_date(value, epoch)
        except ImportCellError:
            raise
        except (ValueError, TypeError, ArithmeticError) as exc:
            reason = str(exc)
            message = (
                f"字段「{column.name}」无法转换为 {column_type.value}："
                f"值「{_display(value)}」"
            )
            if reason and reason not in {"不是有效数字", "不是有效日期"}:
                message += f"（{reason}）"
            raise ImportCellError(
                message,
                f"{_column_letter(index + 1)}{excel_row}",
                excel_row,
                index + 1,
            ) from exc
