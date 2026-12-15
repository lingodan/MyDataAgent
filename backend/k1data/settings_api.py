from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from .errors import ApiException
from .settings_service import (
    AiSettingsResponse,
    ParquetSettingsResponse,
    SystemSettingsResponse,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _origin_tuple(raw: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(raw.strip())
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.netloc:
        return None
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        return None
    return scheme, parts.netloc.lower()


def require_same_origin_write(request: Request) -> None:
    """Reject cross-origin browser writes to local settings endpoints."""

    settings = request.app.state.settings
    allowed_cors = set()
    for item in settings.cors_origins:
        parsed = _origin_tuple(item)
        if parsed is not None:
            allowed_cors.add(parsed)

    host_header = request.headers.get("host") or request.url.netloc
    request_origin = (
        request.url.scheme.lower(),
        host_header.lower(),
    )

    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        raise ApiException(403, "拒绝跨来源的设置写入请求")

    origin_header = request.headers.get("origin")
    referer_header = request.headers.get("referer")
    candidate_origin: tuple[str, str] | None = None
    if origin_header is not None:
        if origin_header.strip().lower() == "null":
            raise ApiException(403, "拒绝跨来源的设置写入请求")
        candidate_origin = _origin_tuple(origin_header)
        if candidate_origin is None:
            raise ApiException(403, "拒绝跨来源的设置写入请求")
    elif referer_header:
        referer_parts = urlsplit(referer_header.strip())
        if referer_parts.scheme and referer_parts.netloc:
            candidate_origin = (
                referer_parts.scheme.lower(),
                referer_parts.netloc.lower(),
            )

    if candidate_origin is not None:
        if candidate_origin not in {request_origin} and candidate_origin not in allowed_cors:
            raise ApiException(403, "拒绝跨来源的设置写入请求")


class ParquetUpdatePayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    directory: str = Field(
        validation_alias=AliasChoices("directory", "path", "parquetDir", "parquet_dir")
    )


class AiSettingsPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    enabled: bool | None = None
    provider: str | None = None
    provider_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("providerId", "provider_id"),
    )
    label: str | None = None
    base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    model: str | None = None
    api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    default_provider: str | None = Field(
        default=None,
        validation_alias=AliasChoices("defaultProvider", "default_provider"),
    )
    clear_api_key: bool = Field(
        default=False,
        validation_alias=AliasChoices("clearApiKey", "clear_api_key"),
    )


@router.get("", response_model=SystemSettingsResponse)
def get_settings(request: Request) -> SystemSettingsResponse:
    return request.app.state.settings_service.describe()


@router.get("/parquet", response_model=ParquetSettingsResponse)
def get_parquet_settings(request: Request) -> ParquetSettingsResponse:
    return request.app.state.settings_service.describe().parquet


@router.put(
    "/parquet",
    response_model=ParquetSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def update_parquet_settings(
    payload: ParquetUpdatePayload, request: Request
) -> ParquetSettingsResponse:
    return request.app.state.settings_service.update_parquet_directory(payload.directory)


@router.post(
    "/parquet",
    response_model=ParquetSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def update_parquet_settings_post(
    payload: ParquetUpdatePayload, request: Request
) -> ParquetSettingsResponse:
    return request.app.state.settings_service.update_parquet_directory(payload.directory)


@router.post(
    "/parquet/reset",
    response_model=ParquetSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def reset_parquet_settings(request: Request) -> ParquetSettingsResponse:
    return request.app.state.settings_service.reset_parquet_directory()


@router.delete(
    "/parquet",
    response_model=ParquetSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def delete_parquet_settings(request: Request) -> ParquetSettingsResponse:
    return request.app.state.settings_service.reset_parquet_directory()


@router.get("/ai", response_model=AiSettingsResponse)
def get_ai_settings(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.describe().ai


@router.put(
    "/ai",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def update_ai_settings(
    payload: AiSettingsPayload, request: Request
) -> AiSettingsResponse:
    return request.app.state.settings_service.update_ai(
        enabled=payload.enabled,
        provider=payload.provider,
        provider_id=payload.provider_id,
        label=payload.label,
        base_url=payload.base_url,
        model=payload.model,
        api_key=payload.api_key,
        default_provider=payload.default_provider,
        clear_api_key=payload.clear_api_key,
    )


@router.post(
    "/ai",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def update_ai_settings_post(
    payload: AiSettingsPayload, request: Request
) -> AiSettingsResponse:
    return update_ai_settings(payload, request)


@router.post(
    "/ai/disable",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def disable_ai_settings(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.disable_ai_override()


@router.post(
    "/ai/reset",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def reset_ai_settings(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.clear_ai_override()


@router.post(
    "/ai/clear",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def clear_ai_settings(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.clear_ai_override()


@router.delete(
    "/ai",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def delete_ai_settings(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.clear_ai_override()


@router.delete(
    "/ai/key",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def delete_ai_key(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.clear_ai_key()


@router.post(
    "/ai/key/clear",
    response_model=AiSettingsResponse,
    dependencies=[Depends(require_same_origin_write)],
)
def clear_ai_key(request: Request) -> AiSettingsResponse:
    return request.app.state.settings_service.clear_ai_key()
