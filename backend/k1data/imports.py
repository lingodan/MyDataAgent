from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .errors import (
    ApiException,
    ImportCellError,
    bad_request,
    not_found,
    service_unavailable,
)
from .importer import ExcelParquetImporter
from .models import (
    ColumnSpec,
    ColumnType,
    DatasetMetadata,
    ImportRequest,
    ImportStatusResponse,
    SheetInfo,
)
from .store import DatasetStore
from .tasks import TaskStore
from .timeutil import utc_now_iso
from .workbook import inspect_workbook

logger = logging.getLogger("k1data.imports")


@dataclass
class ImportJob:
    id: str
    upload_id: str
    dataset_name: str
    sheet_name: str
    task_id: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    started_monotonic: float = field(default_factory=time.monotonic)
    status: str = "queued"
    dataset_id: str | None = None
    rows_processed: int = 0
    row_count: int = 0
    message: str | None = None
    cell: str | None = None
    row: int | None = None
    column: int | None = None
    updated_at: str = field(default_factory=utc_now_iso)
    elapsed_ms: int | None = None
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def _elapsed(self) -> int:
        return max(0, int((time.monotonic() - self.started_monotonic) * 1000))

    def running(self) -> None:
        with self._lock:
            self.status = "running"
            self.updated_at = utc_now_iso()

    def progress(self, rows: int) -> None:
        with self._lock:
            self.rows_processed = max(0, rows)
            self.updated_at = utc_now_iso()

    def succeeded(self, dataset_id: str, row_count: int) -> None:
        with self._lock:
            self.dataset_id = dataset_id
            self.rows_processed = row_count
            self.row_count = row_count
            self.status = "succeeded"
            self.elapsed_ms = self._elapsed()
            self.updated_at = utc_now_iso()

    def failed(
        self,
        message: str,
        cell: str | None = None,
        row: int | None = None,
        column: int | None = None,
    ) -> None:
        with self._lock:
            self.message = message
            self.cell = cell
            self.row = row
            self.column = column
            self.status = "failed"
            self.elapsed_ms = self._elapsed()
            self.updated_at = utc_now_iso()

    def snapshot(self) -> ImportStatusResponse:
        with self._lock:
            return ImportStatusResponse(
                id=self.id,
                status=self.status,  # type: ignore[arg-type]
                upload_id=self.upload_id,
                dataset_id=self.dataset_id,
                dataset_name=self.dataset_name,
                sheet_name=self.sheet_name,
                rows_processed=self.rows_processed,
                row_count=self.row_count,
                message=self.message,
                cell=self.cell,
                row=self.row,
                column=self.column,
                created_at=self.created_at,
                updated_at=self.updated_at,
                elapsed_ms=self.elapsed_ms if self.elapsed_ms is not None else self._elapsed(),
            )


class ImportService:
    def __init__(
        self,
        store: DatasetStore,
        importer: ExcelParquetImporter,
        settings: Settings,
        task_store: TaskStore | None = None,
    ) -> None:
        self.store = store
        self.importer = importer
        self.settings = settings
        self.task_store = task_store
        self._jobs: dict[str, ImportJob] = {}
        self._jobs_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=settings.import_concurrency,
            thread_name_prefix="k1-import-",
        )
        self._slots = threading.BoundedSemaphore(
            settings.import_concurrency + settings.import_queue_capacity
        )

    # ------------------------------------------------------------------- public
    def submit(self, request: ImportRequest) -> ImportStatusResponse:
        task_id = request.task_id
        if self.task_store is not None:
            task_id = self.task_store.validate_reference(task_id)
        source = self.store.upload_source_path(request.upload_id)
        if not source.is_file():
            raise not_found("上传文件不存在或已清理，请重新上传")
        sheets = inspect_workbook(
            source,
            max_columns=self.settings.max_columns,
            max_sheets=self.settings.max_sheets,
        )
        sheet = next((item for item in sheets if item.name == request.sheet_name), None)
        if sheet is None:
            raise bad_request(f"工作表不存在: {request.sheet_name}")
        columns = self._build_columns(sheet, request.column_types)

        job_id = str(uuid.uuid4())
        self.store.reserve_dataset_name(request.dataset_name, job_id)
        try:
            job = ImportJob(
                id=job_id,
                upload_id=request.upload_id,
                dataset_name=request.dataset_name,
                sheet_name=sheet.name,
                task_id=task_id,
            )
            with self._jobs_lock:
                self._jobs[job.id] = job

            if not self._slots.acquire(blocking=False):
                with self._jobs_lock:
                    self._jobs.pop(job.id, None)
                raise service_unavailable("导入队列已满，请稍后重试")
            try:
                self._executor.submit(
                    self._run,
                    job,
                    source,
                    sheet.name,
                    columns,
                )
            except Exception as exc:
                self._slots.release()
                with self._jobs_lock:
                    self._jobs.pop(job.id, None)
                logger.exception("无法提交导入任务")
                raise service_unavailable("导入任务提交失败，请稍后重试") from exc
        except BaseException:
            self.store.release_dataset_name(job_id)
            raise
        return job.snapshot()

    def status(self, job_id: str) -> ImportStatusResponse:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise not_found(f"导入任务不存在: {job_id}")
        return job.snapshot()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ worker
    def _run(
        self,
        job: ImportJob,
        source: Path,
        sheet_name: str,
        columns: list[ColumnSpec],
    ) -> None:
        dataset_id = str(uuid.uuid4())
        staging: Path | None = None
        job.running()
        try:
            staging = self.store.create_staging(dataset_id)
            parquet_path = staging / "data.parquet"
            row_count = self.importer.import_sheet(
                source=source,
                sheet_name=sheet_name,
                columns=columns,
                parquet_path=parquet_path,
                staging=staging,
                progress=job.progress,
                max_columns=self.settings.max_columns,
            )
            metadata = DatasetMetadata(
                id=dataset_id,
                name=job.dataset_name,
                source_file_name=self.store.upload_file_name(job.upload_id),
                sheet_name=sheet_name,
                source_sha256=self.store.upload_source_sha256(job.upload_id),
                row_count=row_count,
                imported_at=utc_now_iso(),
                columns=columns,
                task_id=job.task_id,
            )
            self.store.publish(staging, metadata, name_owner=job.id)
            staging = None
            self.store.delete_upload(job.upload_id)
            job.succeeded(dataset_id, row_count)
            logger.info(
                "导入完成 dataset=%s rows=%d upload=%s",
                dataset_id,
                row_count,
                job.upload_id,
            )
        except ImportCellError as exc:
            self.store.delete_tree(staging)
            job.failed(exc.message, exc.cell, exc.row, exc.column)
            logger.warning(
                "导入失败 job=%s cell=%s: %s", job.id, exc.cell, exc.message
            )
        except ApiException as exc:
            self.store.delete_tree(staging)
            job.failed(exc.message)
            logger.warning("导入失败 job=%s: %s", job.id, exc.message)
        except Exception as exc:
            self.store.delete_tree(staging)
            message = str(exc) or exc.__class__.__name__
            job.failed(message)
            logger.exception("导入失败 job=%s: %s", job.id, message)
        finally:
            self.store.release_dataset_name(job.id)
            self._slots.release()
            self._prune_jobs()

    # ----------------------------------------------------------------- helpers
    def _build_columns(
        self, sheet: SheetInfo, requested_types: dict[str, str]
    ) -> list[ColumnSpec]:
        headers = sheet.headers
        if not headers:
            raise bad_request("工作表第一行没有表头")
        seen: set[str] = set()
        for index, header in enumerate(headers):
            if not header or not header.strip():
                raise bad_request(f"第 {index + 1} 列表头为空")
            if len(header) > 256:
                raise bad_request(f"第 {index + 1} 列表头超过 256 个字符")
            if header in seen:
                raise bad_request(f"表头重复: {header}")
            seen.add(header)
        for requested in requested_types:
            if requested not in seen:
                raise bad_request(f"字段类型映射包含未知表头: {requested}")
        columns: list[ColumnSpec] = []
        for header in headers:
            raw_type = requested_types.get(header, ColumnType.TEXT.value)
            columns.append(ColumnSpec(name=header, type=ColumnType.parse(raw_type)))
        return columns

    def _prune_jobs(self) -> None:
        with self._jobs_lock:
            completed = [
                job for job in self._jobs.values() if job.status in {"succeeded", "failed"}
            ]
            if len(completed) <= 200:
                return
            completed.sort(key=lambda item: item.created_at)
            for job in completed[: len(completed) - 200]:
                self._jobs.pop(job.id, None)
