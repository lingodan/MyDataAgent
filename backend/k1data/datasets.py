from __future__ import annotations

import time

import duckdb

from .config import Settings
from .errors import ApiException
from .models import DatasetDetail, DatasetMetadata
from .result import table_from_cursor
from .sqlutil import sql_literal
from .store import DatasetStore


class DatasetService:
    def __init__(self, store: DatasetStore, settings: Settings) -> None:
        self.store = store
        self.settings = settings

    def list(self) -> list[DatasetMetadata]:
        return self.store.list()

    def detail(self, dataset_id: str) -> DatasetDetail:
        metadata = self.store.get(dataset_id)
        parquet = self.store.parquet_path(dataset_id)
        started = time.monotonic()
        connection = duckdb.connect()
        try:
            connection.execute("SET threads=2")
            cursor = connection.execute(
                f"SELECT * FROM read_parquet({sql_literal(str(parquet))}) "
                f"LIMIT {self.settings.preview_rows + 1}"
            )
            preview = table_from_cursor(
                cursor,
                self.settings.preview_rows,
                started,
            )
        except Exception as exc:
            raise ApiException(500, f"读取数据集预览失败: {exc}") from exc
        finally:
            connection.close()
        return DatasetDetail(dataset=metadata, preview=preview)
