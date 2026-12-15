from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .analysis import AnalysisService
from .api import register_exception_handlers, router
from .config import Settings
from .datasets import DatasetService
from .importer import ExcelParquetImporter
from .imports import ImportService
from .nl2sql import Nl2SqlService, load_models_config
from .person_report import ReportService, StrategyStore
from .query import QueryService
from .settings_api import router as settings_router
from .settings_service import SettingsService
from .store import DatasetStore
from .tasks import TaskStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("k1data.main")

_FALLBACK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>K1-Data</title>
<style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB",sans-serif;
background:#f4f7fb;color:#172033;display:grid;place-items:center;min-height:100vh;margin:0}
main{max-width:680px;padding:40px;background:#fff;border-radius:16px;box-shadow:0 16px 48px rgba(20,40,80,.12)}
code{background:#eef2f8;padding:2px 6px;border-radius:5px}
a{color:#0b63ce}
</style></head>
<body><main>
<h1>K1-Data API 已启动</h1>
<p>前端静态文件尚未构建。请执行：</p>
<pre><code>cd frontend
npm install
npm run build</code></pre>
<p>然后重启 API，访问 <a href="/">http://127.0.0.1:8000/</a>。开发模式可直接运行 <code>npm run dev</code>。</p>
<p>API 文档：<a href="/docs">/docs</a> · 健康检查：<a href="/api/health">/api/health</a></p>
</main></body></html>
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = DatasetStore(resolved)
        store.initialize()
        task_store = TaskStore(resolved)
        task_store.initialize()
        strategy_store = StrategyStore(resolved)
        strategy_store.initialize()
        importer = ExcelParquetImporter()
        import_service = ImportService(store, importer, resolved, task_store)
        query_service = QueryService(store, resolved, task_store)
        dataset_service = DatasetService(store, resolved)
        models_config = load_models_config(resolved.models_config_path)
        settings_service = SettingsService(resolved, store, models_config)
        settings_service.initialize()
        nl2sql_service = Nl2SqlService(
            store, resolved, models_config, task_store=task_store
        )
        analysis_service = AnalysisService(
            store, resolved, models_config, task_store=task_store
        )
        report_service = ReportService(
            store,
            resolved,
            models_config,
            strategy_store,
            task_store=task_store,
            analysis_service=analysis_service,
        )
        app.state.store = store
        app.state.task_store = task_store
        app.state.strategy_store = strategy_store
        app.state.import_service = import_service
        app.state.query_service = query_service
        app.state.dataset_service = dataset_service
        app.state.settings_service = settings_service
        app.state.nl2sql_service = nl2sql_service
        app.state.analysis_service = analysis_service
        app.state.report_service = report_service
        logger.info(
            "K1-Data %s 启动 data_home=%s uploads=%s",
            __version__,
            resolved.data_home,
            resolved.upload_root,
        )
        try:
            yield
        finally:
            import_service.shutdown()
            logger.info("K1-Data 已停止")

    app = FastAPI(
        title="K1-Data",
        description="本地 Excel -> Parquet -> DuckDB 只读分析工作台",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def api_no_store(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.include_router(router)
    app.include_router(settings_router)
    register_exception_handlers(app)
    _configure_frontend(app, resolved.frontend_dist)
    return app


def _configure_frontend(app: FastAPI, dist: Path) -> None:
    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    def index_response() -> FileResponse | HTMLResponse:
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index, media_type="text/html; charset=utf-8")
        return HTMLResponse(_FALLBACK_HTML)

    @app.get("/", include_in_schema=False, response_model=None)
    def root() -> FileResponse | HTMLResponse:
        return index_response()

    @app.get("/index.html", include_in_schema=False, response_model=None)
    def index_html() -> FileResponse | HTMLResponse:
        return index_response()

    favicon = dist / "favicon.svg"
    if favicon.is_file():

        @app.get("/favicon.svg", include_in_schema=False)
        def favicon_response() -> FileResponse:
            return FileResponse(favicon, media_type="image/svg+xml")


app = create_app()


if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(
        "k1data.main:app",
        host=os.environ.get("K1_HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
        reload=False,
    )
