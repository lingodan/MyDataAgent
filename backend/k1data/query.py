from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from pathlib import Path

import duckdb

from .config import Settings
from .errors import ApiException, bad_request, not_found
from .models import (
    ColumnSpec,
    ColumnType,
    DatasetMetadata,
    QueryRequest,
    QueryTable,
    SaveQueryRequest,
    TableResult,
)
from .result import table_from_cursor
from .sqlutil import quote_identifier, sql_literal
from .store import DatasetStore
from .tasks import TaskStore
from .timeutil import utc_now_iso

logger = logging.getLogger("k1data.query")

READ_ONLY_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
FORBIDDEN = re.compile(
    r"(?i)\b("
    r"insert|update|delete|merge|drop|alter|truncate|create|copy|export|import|"
    r"attach|detach|install|load|pragma|call|set|reset|vacuum|checkpoint|begin|"
    r"commit|rollback|grant|revoke|"
    r"read_csv|read_csv_auto|read_json|read_json_auto|read_ndjson|read_ndjson_auto|"
    r"read_parquet|read_text|read_blob|read_xlsx|parquet_scan|csv_scan|json_scan|"
    r"ndjson_scan|excel_scan|sniff_csv|glob|"
    r"httpfs|http_get|http_post|http_put|http_head|"
    r"sqlite_scan|postgres_scan|mysql_scan|iceberg_scan|delta_scan|"
    r"load_extension|install_extension|current_setting|getenv|which_secret|"
    r"query|query_table|system|shell|"
    r"duckdb_\w+"
    r")\b"
)


def validate_sql(raw: str, max_length: int = 20_000) -> str:
    if raw is None:
        raise bad_request("SQL 不能为空")
    sql = raw.strip()
    if not sql:
        raise bad_request("SQL 不能为空")
    if len(sql) > max_length:
        raise bad_request("SQL 过长")
    if "\x00" in sql:
        raise bad_request("SQL 包含非法字符")
    while sql.endswith(";"):
        sql = sql[:-1].strip()
    if not sql:
        raise bad_request("SQL 不能为空")
    if ";" in sql:
        raise bad_request("只允许执行单条查询语句")
    if "--" in sql or "/*" in sql or "*/" in sql:
        raise bad_request("查询中不允许使用 SQL 注释")
    if not READ_ONLY_START.search(sql):
        raise bad_request("只允许执行 SELECT 或 WITH 查询")
    match = FORBIDDEN.search(sql)
    if match:
        raise bad_request(f"查询包含被禁止的关键字: {match.group(1).lower()}")
    return sql


def _column_type_from_duckdb(type_name: str) -> ColumnType:
    upper = type_name.upper()
    if upper.startswith(("BIGINT", "INTEGER", "SMALLINT", "TINYINT", "HUGEINT")) or upper.startswith(
        ("UBIGINT", "UINTEGER", "USMALLINT", "UTINYINT")
    ):
        return ColumnType.INTEGER
    if upper.startswith(("DECIMAL", "DOUBLE", "FLOAT", "REAL")):
        return ColumnType.DECIMAL
    if upper.startswith(("DATE", "TIMESTAMP")):
        return ColumnType.DATE
    return ColumnType.TEXT


class QueryService:
    def __init__(
        self,
        store: DatasetStore,
        settings: Settings,
        task_store: TaskStore | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.task_store = task_store

    # ---------------------------------------------------------------- helpers
    def _dataset_visible(self, metadata: DatasetMetadata, task_id: str | None) -> bool:
        links = getattr(self.task_store, "links", None)
        if links is not None:
            return bool(links.is_visible(metadata, task_id))
        if metadata.task_id is None:
            return True
        return task_id is not None and metadata.task_id == task_id

    def _scoped_datasets(
        self, dataset_ids: list[str], task_id: str | None
    ) -> list[DatasetMetadata]:
        if len(set(dataset_ids)) != len(dataset_ids):
            raise bad_request("数据集不能重复选择")
        if len(dataset_ids) > self.settings.max_datasets_per_query:
            raise bad_request(
                f"单次最多关联 {self.settings.max_datasets_per_query} 个数据集"
            )
        if task_id is not None and self.task_store is not None:
            self.task_store.validate_reference(task_id)
        datasets: list[DatasetMetadata] = []
        for dataset_id in dataset_ids:
            metadata = self.store.get(dataset_id)
            if task_id is not None and not self._dataset_visible(metadata, task_id):
                raise not_found(f"数据集不存在: {dataset_id}")
            datasets.append(metadata)
        return datasets

    def _connect(
        self,
        datasets: list[DatasetMetadata],
        *,
        extra_directories: list[Path] | None = None,
    ) -> tuple[duckdb.DuckDBPyConnection, list[QueryTable]]:
        connection = duckdb.connect()
        connection.execute("SET threads=2")
        allowed = {str(self.store.parquet_path(item.id).parent) for item in datasets}
        for directory in extra_directories or []:
            allowed.add(str(directory))
        directories = ", ".join(sql_literal(item) for item in sorted(allowed))
        connection.execute(f"SET allowed_directories = [{directories}]")
        connection.execute("SET enable_external_access = false")
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        connection.execute("SET allow_community_extensions = false")
        connection.execute("SET allow_unsigned_extensions = false")
        tables: list[QueryTable] = []
        for index, dataset in enumerate(datasets):
            parquet = self.store.parquet_path(dataset.id)
            view = f"dataset_{index}"
            connection.execute(
                f"CREATE VIEW {view} AS "
                f"SELECT * FROM read_parquet({sql_literal(str(parquet))})"
            )
            tables.append(QueryTable(view=view, dataset_id=dataset.id, name=dataset.name))
        connection.execute("SET lock_configuration = true")
        return connection, tables

    @staticmethod
    def _interrupt(connection: duckdb.DuckDBPyConnection) -> None:
        try:
            connection.interrupt()
        except Exception:
            logger.debug("中断查询失败", exc_info=True)

    def _timeout_message(self, action: str, seconds: int) -> str:
        return f"{action}超过 {seconds} 秒，已中止"

    # ---------------------------------------------------------------- execute
    def execute(self, request: QueryRequest) -> TableResult:
        datasets = self._scoped_datasets(request.dataset_ids, request.task_id)
        sql = validate_sql(request.sql, self.settings.max_sql_length)
        timeout_seconds = max(1, self.settings.query_timeout_seconds)
        paged = request.page is not None or request.page_size is not None
        if paged:
            page = request.page or 1
            page_size = request.page_size or min(50, self.settings.query_max_page_size)
            if page_size > self.settings.query_max_page_size:
                raise bad_request(
                    f"每页最多返回 {self.settings.query_max_page_size} 行"
                )
            offset = (page - 1) * page_size
            wrapped = (
                f"SELECT * FROM ({sql}) AS k1_result "
                f"LIMIT {page_size + 1} OFFSET {offset}"
            )
            max_rows = page_size
        else:
            page = None
            page_size = None
            max_rows = max(1, self.settings.query_max_rows)
            wrapped = f"SELECT * FROM ({sql}) AS k1_result LIMIT {max_rows + 1}"

        connection: duckdb.DuckDBPyConnection | None = None
        timer: threading.Timer | None = None
        try:
            connection, tables = self._connect(datasets)
            started = time.monotonic()
            timer = threading.Timer(
                timeout_seconds, self._interrupt, args=(connection,)
            )
            timer.daemon = True
            timer.start()
            cursor = connection.execute(wrapped)
            result = table_from_cursor(cursor, max_rows, started, tables=tables)
            if paged:
                result = result.model_copy(
                    update={
                        "page": page,
                        "page_size": page_size,
                        "has_previous": bool(page and page > 1),
                        "has_next": result.truncated,
                    }
                )
            return result
        except duckdb.InterruptException as exc:
            raise ApiException(
                504, self._timeout_message("查询", timeout_seconds)
            ) from exc
        except duckdb.Error as exc:
            if "interrupt" in str(exc).lower():
                raise ApiException(
                    504, self._timeout_message("查询", timeout_seconds)
                ) from exc
            raise bad_request(f"查询失败: {exc}") from exc
        finally:
            if timer is not None:
                timer.cancel()
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    logger.debug("关闭查询连接失败", exc_info=True)

    # ------------------------------------------------------------- save result
    def save_result(self, request: SaveQueryRequest) -> DatasetMetadata:
        task_id = request.task_id
        if task_id is not None and self.task_store is not None:
            task_id = self.task_store.validate_reference(task_id)
        datasets = self._scoped_datasets(request.dataset_ids, task_id)
        for dataset in datasets:
            if task_id is None and not self._dataset_visible(dataset, None):
                raise not_found(f"数据集不属于公共范围: {dataset.id}")
        sql = validate_sql(request.sql, self.settings.max_sql_length)
        timeout_seconds = max(1, self.settings.query_timeout_seconds)
        dataset_id = str(uuid.uuid4())
        name_owner = f"sql:{dataset_id}"
        self.store.reserve_dataset_name(request.name, name_owner)
        staging: Path | None = None
        connection: duckdb.DuckDBPyConnection | None = None
        timer: threading.Timer | None = None
        try:
            staging = self.store.create_staging(dataset_id)
            connection, _tables = self._connect(datasets, extra_directories=[staging])
            parquet_path = staging / "data.parquet"
            started = time.monotonic()
            timer = threading.Timer(
                timeout_seconds, self._interrupt, args=(connection,)
            )
            timer.daemon = True
            timer.start()
            connection.execute(
                f"COPY ({sql}) TO {sql_literal(str(parquet_path))} "
                "(FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            cursor = connection.execute(
                f"DESCRIBE SELECT * FROM read_parquet({sql_literal(str(parquet_path))})"
            )
            described = cursor.fetchall()
            columns = [
                ColumnSpec(
                    name=str(row[0]),
                    type=_column_type_from_duckdb(str(row[1])),
                )
                for row in described
            ]
            if not columns:
                raise bad_request("查询结果没有可保存的字段")
            count_row = connection.execute(
                f"SELECT COUNT(*) FROM read_parquet({sql_literal(str(parquet_path))})"
            ).fetchone()
            row_count = int(count_row[0]) if count_row else 0
            elapsed_ms = int((time.monotonic() - started) * 1000)
            metadata = DatasetMetadata(
                id=dataset_id,
                name=request.name,
                source_file_name="SQL 查询结果",
                sheet_name="查询结果",
                row_count=row_count,
                imported_at=utc_now_iso(),
                columns=columns,
                task_id=task_id,
            )
            if timer is not None:
                timer.cancel()
                timer = None
            connection.close()
            connection = None
            published = self.store.publish(
                staging, metadata, name_owner=name_owner
            )
            staging = None
            logger.info(
                "保存查询结果 dataset=%s rows=%d cols=%d elapsed_ms=%d",
                dataset_id,
                row_count,
                len(columns),
                elapsed_ms,
            )
            return published
        except duckdb.InterruptException as exc:
            raise ApiException(
                504, self._timeout_message("保存查询结果", timeout_seconds)
            ) from exc
        except duckdb.Error as exc:
            if "interrupt" in str(exc).lower():
                raise ApiException(
                    504, self._timeout_message("保存查询结果", timeout_seconds)
                ) from exc
            raise bad_request(f"保存查询结果失败: {exc}") from exc
        finally:
            if timer is not None:
                timer.cancel()
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    logger.debug("关闭保存连接失败", exc_info=True)
            if staging is not None:
                self.store.delete_tree(staging)
            self.store.release_dataset_name(name_owner)
