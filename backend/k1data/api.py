from __future__ import annotations

import hashlib
import logging
import uuid

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import __version__
from .errors import ApiException, bad_request
from .models import (
    AiAnalysisConfigResponse,
    AiAnalysisPreviewResponse,
    AiAnalysisRequest,
    AiAnalysisResponse,
    DatasetAssignRequest,
    DatasetDetail,
    DatasetLinkInfo,
    DatasetMetadata,
    HealthLimits,
    HealthResponse,
    ImportRequest,
    ImportStatusResponse,
    Nl2SqlConfigResponse,
    Nl2SqlGenerateResponse,
    Nl2SqlPreviewResponse,
    Nl2SqlRequest,
    PersonReportGenerateResponse,
    PersonReportLocalResponse,
    PersonReportPreviewResponse,
    PersonReportRequest,
    QueryRequest,
    SaveQueryRequest,
    Strategy,
    StrategyPayload,
    TableResult,
    TaskCreateRequest,
    TaskInfo,
    UploadResponse,
)
from .timeutil import utc_now_iso
from .workbook import inspect_workbook

logger = logging.getLogger("k1data.api")
router = APIRouter(prefix="/api")


@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    store = request.app.state.store
    return HealthResponse(
        status="ok",
        version=__version__,
        datasets=store.count(),
        time=utc_now_iso(),
        limits=HealthLimits(
            query_max_rows=settings.query_max_rows,
            query_timeout_seconds=settings.query_timeout_seconds,
            preview_rows=settings.preview_rows,
            max_upload_mb=max(1, settings.max_upload_bytes // (1024 * 1024)),
            max_datasets_per_query=settings.max_datasets_per_query,
            query_max_page_size=settings.query_max_page_size,
        ),
    )


@router.get("/tasks", response_model=list[TaskInfo])
def list_tasks(request: Request) -> list[TaskInfo]:
    return request.app.state.task_store.list()


@router.post("/tasks", response_model=TaskInfo)
def create_task(payload: TaskCreateRequest, request: Request) -> TaskInfo:
    return request.app.state.task_store.create(payload)


@router.post("/uploads", response_model=UploadResponse)
async def upload(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008
) -> UploadResponse:
    settings = request.app.state.settings
    store = request.app.state.store
    raw_name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not raw_name:
        raise bad_request("请选择 .xlsx 文件")
    if not raw_name.lower().endswith(".xlsx"):
        raise bad_request("仅支持 .xlsx 文件")

    upload_id = str(uuid.uuid4())
    directory = store.upload_dir(upload_id)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "source.xlsx"
    total = 0
    digest = hashlib.sha256()
    try:
        with destination.open("wb") as output:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > settings.max_upload_bytes:
                    raise ApiException(
                        413,
                        f"文件超过上传大小限制（{settings.max_upload_bytes // (1024 * 1024)} MB）",
                    )
                digest.update(chunk)
                output.write(chunk)
        if total == 0:
            raise bad_request("请选择非空 .xlsx 文件")
        store.write_upload_name(upload_id, raw_name)
        store.write_upload_sha256(upload_id, digest.hexdigest())
        sheets = await run_in_threadpool(
            inspect_workbook,
            destination,
            settings.max_columns,
            settings.max_sheets,
        )
        return UploadResponse(
            upload_id=upload_id,
            file_name=raw_name,
            size=total,
            sheets=sheets,
        )
    except ApiException:
        store.delete_upload(upload_id)
        raise
    except Exception as exc:
        store.delete_upload(upload_id)
        logger.exception("上传处理失败")
        raise ApiException(500, f"上传文件保存失败: {exc}") from exc
    finally:
        await file.close()


@router.post("/imports", response_model=ImportStatusResponse, status_code=202)
def submit_import(payload: ImportRequest, request: Request) -> ImportStatusResponse:
    return request.app.state.import_service.submit(payload)


@router.get("/imports/{job_id}", response_model=ImportStatusResponse)
def import_status(job_id: str, request: Request) -> ImportStatusResponse:
    return request.app.state.import_service.status(job_id)


def _link_store(request: Request):
    return request.app.state.task_store.links


def _enrich(request: Request, metadata: DatasetMetadata) -> DatasetMetadata:
    return _link_store(request).enrich(metadata)


@router.get("/datasets", response_model=list[DatasetMetadata])
def list_datasets(
    request: Request,
    taskId: str | None = None,
    scope: str | None = None,
) -> list[DatasetMetadata]:
    task_store = request.app.state.task_store
    task_id = task_store.validate_reference(taskId)
    links = task_store.links
    items = request.app.state.store.list()
    if scope == "public" or (task_id is None and scope is not None):
        visible = [item for item in items if links.is_visible(item, None)]
    elif task_id is None:
        visible = items
    else:
        visible = [item for item in items if links.is_visible(item, task_id)]
    return [links.enrich(item) for item in visible]


@router.get("/datasets/{dataset_id}", response_model=DatasetDetail)
def dataset_detail(dataset_id: str, request: Request) -> DatasetDetail:
    detail = request.app.state.dataset_service.detail(dataset_id)
    return detail.model_copy(
        update={"dataset": _enrich(request, detail.dataset)}
    )


@router.patch("/datasets/{dataset_id}/task", response_model=DatasetMetadata)
def assign_dataset_task(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    task_id = request.app.state.task_store.validate_reference(payload.task_id)
    updated = request.app.state.store.assign_task(dataset_id, task_id)
    return _enrich(request, updated)


@router.patch("/datasets/{dataset_id}", response_model=DatasetMetadata)
def update_dataset_scope(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    task_id = request.app.state.task_store.validate_reference(payload.task_id)
    updated = request.app.state.store.assign_task(dataset_id, task_id)
    return _enrich(request, updated)


def _require_dataset(request: Request, dataset_id: str) -> None:
    request.app.state.store.get(dataset_id)


@router.get("/datasets/{dataset_id}/links", response_model=list[DatasetLinkInfo])
def list_dataset_links(
    dataset_id: str, request: Request
) -> list[DatasetLinkInfo]:
    _require_dataset(request, dataset_id)
    return [
        DatasetLinkInfo(
            dataset_id=link.dataset_id,
            task_id=link.task_id,
            created_at=link.created_at,
        )
        for link in _link_store(request).links_for(dataset_id)
    ]


def _create_link(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    _require_dataset(request, dataset_id)
    task_id = request.app.state.task_store.validate_reference(payload.task_id)
    _link_store(request).add(dataset_id, task_id)
    return _enrich(request, request.app.state.store.get(dataset_id))


@router.post("/datasets/{dataset_id}/links", response_model=DatasetMetadata)
def create_dataset_link(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    return _create_link(dataset_id, payload, request)


@router.post("/datasets/{dataset_id}/references", response_model=DatasetMetadata)
def create_dataset_reference(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    return _create_link(dataset_id, payload, request)


@router.post("/datasets/{dataset_id}/pin", response_model=DatasetMetadata)
def pin_dataset(
    dataset_id: str, payload: DatasetAssignRequest, request: Request
) -> DatasetMetadata:
    return _create_link(dataset_id, payload, request)


def _delete_link(
    dataset_id: str, raw_task_id: str | None, request: Request
) -> DatasetMetadata:
    _require_dataset(request, dataset_id)
    task_id = request.app.state.task_store.validate_reference(raw_task_id)
    _link_store(request).remove(dataset_id, task_id)
    return _enrich(request, request.app.state.store.get(dataset_id))


def _scope_key_task_id(scope_key: str, request: Request) -> str | None:
    if scope_key.strip().lower() in {"public", "none", "null"}:
        return None
    return request.app.state.task_store.validate_reference(scope_key)


@router.delete("/datasets/{dataset_id}/links/{scope_key}", response_model=DatasetMetadata)
def delete_dataset_link(
    dataset_id: str, scope_key: str, request: Request
) -> DatasetMetadata:
    return _delete_link(dataset_id, _scope_key_task_id(scope_key, request), request)


@router.delete(
    "/datasets/{dataset_id}/references/{scope_key}", response_model=DatasetMetadata
)
def delete_dataset_reference(
    dataset_id: str, scope_key: str, request: Request
) -> DatasetMetadata:
    return _delete_link(dataset_id, _scope_key_task_id(scope_key, request), request)


@router.delete("/datasets/{dataset_id}/pin/{scope_key}", response_model=DatasetMetadata)
def unpin_dataset(
    dataset_id: str, scope_key: str, request: Request
) -> DatasetMetadata:
    return _delete_link(dataset_id, _scope_key_task_id(scope_key, request), request)


@router.delete("/datasets/{dataset_id}/links", response_model=DatasetMetadata)
def delete_dataset_link_query(
    dataset_id: str,
    request: Request,
    taskId: str | None = None,
    scope: str | None = None,
    payload: DatasetAssignRequest | None = None,
) -> DatasetMetadata:
    if scope is not None and scope.strip().lower() in {"public", "none", "null"}:
        raw_task_id: str | None = None
    elif payload is not None:
        raw_task_id = payload.task_id
    elif taskId is not None:
        raw_task_id = taskId.strip() or None
    else:
        raw_task_id = None
    return _delete_link(dataset_id, raw_task_id, request)


@router.post("/queries", response_model=TableResult)
def run_query(payload: QueryRequest, request: Request) -> TableResult:
    return request.app.state.query_service.execute(payload)


@router.post("/queries/save", response_model=DatasetMetadata)
def save_query_result(
    payload: SaveQueryRequest, request: Request
) -> DatasetMetadata:
    saved = request.app.state.query_service.save_result(payload)
    return _enrich(request, saved)


@router.get("/analysis/config", response_model=AiAnalysisConfigResponse)
def analysis_config(request: Request) -> AiAnalysisConfigResponse:
    return request.app.state.analysis_service.status()


@router.post("/analysis/preview", response_model=AiAnalysisPreviewResponse)
def analysis_preview(
    payload: AiAnalysisRequest, request: Request
) -> AiAnalysisPreviewResponse:
    return request.app.state.analysis_service.preview(payload)


@router.post("/analysis/generate", response_model=AiAnalysisResponse)
def analysis_generate(
    payload: AiAnalysisRequest, request: Request
) -> AiAnalysisResponse:
    return request.app.state.analysis_service.generate(payload)


@router.get("/analysis/strategies", response_model=list[Strategy])
def list_strategies(request: Request) -> list[Strategy]:
    return request.app.state.strategy_store.list()


@router.post("/analysis/strategies", response_model=Strategy)
def create_strategy(payload: StrategyPayload, request: Request) -> Strategy:
    return request.app.state.strategy_store.create(payload)


@router.put("/analysis/strategies/{strategy_id}", response_model=Strategy)
def update_strategy(
    strategy_id: str, payload: StrategyPayload, request: Request
) -> Strategy:
    return request.app.state.strategy_store.update(strategy_id, payload)


@router.delete("/analysis/strategies/{strategy_id}")
def delete_strategy(strategy_id: str, request: Request) -> dict[str, bool]:
    request.app.state.strategy_store.delete(strategy_id)
    return {"deleted": True}


@router.post("/analysis/report/local", response_model=PersonReportLocalResponse)
def report_local(
    payload: PersonReportRequest, request: Request
) -> PersonReportLocalResponse:
    return request.app.state.report_service.local(payload)


@router.post("/analysis/report/preview", response_model=PersonReportPreviewResponse)
def report_preview(
    payload: PersonReportRequest, request: Request
) -> PersonReportPreviewResponse:
    return request.app.state.report_service.preview(payload)


@router.post("/analysis/report/generate", response_model=PersonReportGenerateResponse)
def report_generate(
    payload: PersonReportRequest, request: Request
) -> PersonReportGenerateResponse:
    return request.app.state.report_service.generate(payload)


@router.get("/nl2sql/config", response_model=Nl2SqlConfigResponse)
def nl2sql_config(request: Request) -> Nl2SqlConfigResponse:
    return request.app.state.nl2sql_service.status()


@router.post("/nl2sql/preview", response_model=Nl2SqlPreviewResponse)
def nl2sql_preview(
    payload: Nl2SqlRequest, request: Request
) -> Nl2SqlPreviewResponse:
    return request.app.state.nl2sql_service.preview(payload)


@router.post("/nl2sql/generate", response_model=Nl2SqlGenerateResponse)
def nl2sql_generate(
    payload: Nl2SqlRequest, request: Request
) -> Nl2SqlGenerateResponse:
    return request.app.state.nl2sql_service.generate(payload)


def register_exception_handlers(app: object) -> None:
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
    from starlette.exceptions import HTTPException as StarletteHTTPException

    assert isinstance(app, FastAPI)

    @app.exception_handler(ApiException)
    async def handle_api_exception(_request: Request, exc: ApiException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.as_body())

    @app.exception_handler(RequestValidationError)
    async def handle_validation(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        if not errors:
            message = "请求参数不合法"
        else:
            first = errors[0]
            location = ".".join(
                str(part) for part in first.get("loc", ()) if part not in {"body", "query", "path"}
            )
            detail = str(first.get("msg", "请求参数不合法"))
            detail = detail.removeprefix("Value error, ")
            message = f"{location} {detail}".strip() if location else detail
        body = ApiException(400, message).as_body()
        return JSONResponse(status_code=400, content=body)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if exc.status_code == 404:
            message = "接口不存在"
        elif exc.status_code == 405:
            message = "请求方法不允许"
        else:
            message = str(exc.detail) if exc.detail else "请求失败"
        return JSONResponse(
            status_code=exc.status_code,
            content=ApiException(exc.status_code, message).as_body(),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未处理的请求异常", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content=ApiException(500, "服务器处理失败，请查看后端日志").as_body(),
        )
