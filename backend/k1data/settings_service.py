from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from .config import REPO_ROOT, Settings, _is_within
from .errors import ApiException, bad_request
from .models import to_camel
from .nl2sql import (
    DEFAULT_TIMEOUT_SECONDS,
    DISABLED_MESSAGE,
    ModelProvider,
    ModelsConfig,
)
from .store import DatasetStore

logger = logging.getLogger("k1data.settings")

PROVIDER_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
PROVIDER_KINDS: dict[str, dict[str, str]] = {
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
    },
    "minimax": {
        "label": "MiniMax",
        "base_url": "https://api.minimax.io/v1",
        "model": "MiniMax-M3.1-Flash",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容服务",
        "base_url": "",
        "model": "",
    },
}
_KIND_ALIASES = {
    "deepseek": "deepseek",
    "minimax": "minimax",
    "custom": "custom",
    "openai": "custom",
    "openai-compatible": "custom",
    "openai_compatible": "custom",
}
LOCAL_HTTP_HOSTS = {"localhost", "127.0.0.1", "::1"}
LOCAL_QA_KEYS = {"deepseek", "minimax"}
MASK = "••••••••"

PRIVACY_NOTES = [
    "自然语言生成 SQL 仅发送问题与 dataset_N 合成别名、字段名及 DuckDB 类型；不发送数据集名称、文件名或行内容。",
    "AI 分析与人员报告仅发送问题及本地计算的聚合统计证据；不发送原始行、ID/标识符、姓名、联系方式或文本原文。",
    "保存设置或停用覆盖不会自动调用任何模型；只有用户主动预览或生成时才会发起网络请求。",
    "同一个模型配置同时供 NL-to-SQL、AI 分析与人员报告使用；停用界面覆盖会立即恢复 TOML 配置且不改写 TOML。",
]


def normalize_ai_base_url(raw: object) -> str:
    """Validate and normalize an OpenAI-compatible base URL.

    Only HTTPS endpoints or loopback HTTP endpoints are accepted. Error
    messages never echo the submitted URL or any credential.
    """

    if not isinstance(raw, str):
        raise bad_request("接口地址格式无效")
    value = raw.strip()
    if not value or len(value) > 2048:
        raise bad_request("接口地址格式无效")
    if "\x00" in value or any(ord(char) < 32 or char.isspace() for char in value):
        raise bad_request("接口地址格式无效")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise bad_request("接口地址格式无效") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise bad_request("模型接口仅支持 https，或本机 localhost 的 http 地址")
    if parts.username is not None or parts.password is not None:
        raise bad_request("接口地址不能包含用户名或密码")
    if parts.query or parts.fragment:
        raise bad_request("接口地址不能包含查询参数或片段")
    if not host:
        raise bad_request("接口地址格式无效")
    host_lower = host.lower()
    if scheme == "http" and host_lower not in LOCAL_HTTP_HOSTS:
        raise bad_request("模型接口仅支持 https，或本机 localhost 的 http 地址")
    if port is not None and not (1 <= port <= 65535):
        raise bad_request("接口地址端口无效")
    host_part = f"[{host_lower}]" if ":" in host_lower else host_lower
    netloc = host_part + (f":{port}" if port is not None else "")
    path = parts.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _normalize_kind(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise bad_request("请选择模型提供方")
    value = raw.strip().lower()
    kind = _KIND_ALIASES.get(value)
    if kind is None:
        raise bad_request("不支持的模型提供方类型")
    return kind


def _infer_kind(provider: ModelProvider) -> str:
    if provider.kind in PROVIDER_KINDS:
        return provider.kind
    if provider.id in LOCAL_QA_KEYS:
        return provider.id
    return "custom"


def _is_writable_target(path: Path) -> bool:
    target = path
    try:
        while not target.exists() and target != target.parent:
            target = target.parent
        if not target.is_dir():
            return False
        return os.access(target, os.W_OK | os.X_OK)
    except OSError:
        return False


def _validate_parquet_base(settings: Settings, raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise bad_request("请输入 Parquet 目录的绝对路径")
    value = raw.strip()
    if "\x00" in value:
        raise bad_request("目录路径包含非法字符")
    try:
        candidate = Path(value).expanduser()
    except OSError as exc:
        raise bad_request("目录路径无效") from exc
    if not candidate.is_absolute():
        raise bad_request("请输入绝对路径")
    try:
        base = candidate.resolve()
    except OSError as exc:
        raise bad_request("目录路径无效") from exc
    if base.exists() and not base.is_dir():
        raise bad_request("所选路径不是目录")
    if base == settings.datasets_root:
        if not _is_writable_target(base):
            raise bad_request("所选目录不可写，请检查路径与权限")
        return base
    dedicated = base / "K1-Data"
    datasets = dedicated / "datasets"
    staging = dedicated / ".staging"
    if (
        dedicated.is_symlink()
        or datasets.is_symlink()
        or staging.is_symlink()
    ):
        raise bad_request("所选目录中的 K1-Data、datasets 或 .staging 不能是符号链接")
    if dedicated.exists() and not dedicated.is_dir():
        raise bad_request("所选目录中的 K1-Data 不是目录")
    probes: list[Path] = []
    try:
        base.mkdir(parents=True, exist_ok=True)
        dedicated.mkdir(exist_ok=True)
        datasets.mkdir(exist_ok=True)
        staging.mkdir(exist_ok=True)
        for target in (datasets, staging):
            probe = target / f".k1-write-probe-{uuid.uuid4().hex}"
            descriptor = os.open(
                probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            os.close(descriptor)
            probes.append(probe)
    except OSError as exc:
        raise bad_request("所选目录不可写或无法创建，请检查路径与权限") from exc
    finally:
        for probe in probes:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
    return base


class SettingsModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
        str_strip_whitespace=False,
    )


class ParquetSettingsResponse(SettingsModel):
    current_dir: str
    default_dir: str
    selected_base_dir: str | None
    using_default: bool
    writable: bool
    message: str | None = None


class AiProviderStatus(SettingsModel):
    id: str
    label: str
    kind: str
    model: str
    base_url: str
    available: bool
    has_api_key: bool
    source: str


class AiOverrideStatus(SettingsModel):
    enabled: bool
    provider: str
    provider_id: str
    label: str
    base_url: str | None
    model: str | None
    has_api_key: bool
    api_key_masked: str | None = None
    default_provider: str | None = None


class AiSettingsResponse(SettingsModel):
    enabled: bool
    default_provider: str | None
    providers: list[AiProviderStatus]
    override_enabled: bool
    override: AiOverrideStatus | None
    toml_configured: bool
    message: str | None
    privacy_notes: list[str]


class SystemSettingsResponse(SettingsModel):
    parquet: ParquetSettingsResponse
    ai: AiSettingsResponse


@dataclass(frozen=True, slots=True)
class AiOverride:
    enabled: bool
    provider: str
    provider_id: str
    label: str
    base_url: str | None
    model: str | None
    api_key: str | None = field(default=None, repr=False)
    default_provider: str | None = None

    def private_document(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "version": 1,
            "enabled": self.enabled,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "label": self.label,
            "base_url": self.base_url,
            "model": self.model,
            "default_provider": self.default_provider,
        }
        if self.api_key is not None:
            payload["api_key"] = self.api_key
        return payload


class SettingsService:
    def __init__(
        self,
        settings: Settings,
        store: DatasetStore,
        models_config: ModelsConfig,
    ) -> None:
        self.settings = settings
        self.store = store
        self.models_config = models_config
        self._base_providers = tuple(models_config.providers)
        self._base_default = models_config.default_provider
        self._base_error = models_config.error
        self._override: AiOverride | None = None
        self._lock = threading.RLock()

    # --------------------------------------------------------------- lifecycle
    def initialize(self) -> None:
        with self._lock:
            self._override = self._load_override()
            self._apply_effective()

    @property
    def private_path(self) -> Path:
        return self.settings.ai_overrides_path

    def _ensure_private_location(self) -> Path:
        path = self.private_path
        parent = path.parent.resolve()
        if _is_within(parent, REPO_ROOT):
            raise ApiException(
                500, "私有配置目录不能位于项目或 iCloud 项目目录内"
            )
        return path

    def _load_override(self) -> AiOverride | None:
        path = self.private_path
        if not path.is_file():
            return None
        if _is_within(path.parent.resolve(), REPO_ROOT):
            logger.warning("拒绝读取位于项目目录内的私有 AI 覆盖配置")
            return None
        try:
            os.chmod(path.parent, 0o700)
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("忽略无法读取的私有 AI 覆盖配置: %s", type(exc).__name__)
            return None
        if not isinstance(raw, dict):
            return None
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            enabled = True
        try:
            provider = _normalize_kind(raw.get("provider"))
        except ApiException:
            logger.warning("忽略包含无效提供方类型的私有 AI 覆盖配置")
            return None
        provider_id_raw = raw.get("provider_id", raw.get("providerId"))
        if provider in LOCAL_QA_KEYS:
            provider_id = provider
        else:
            provider_id = (
                provider_id_raw.strip()
                if isinstance(provider_id_raw, str) and provider_id_raw.strip()
                else "custom"
            )
        if not PROVIDER_ID_PATTERN.match(provider_id):
            logger.warning("忽略包含无效提供方 ID 的私有 AI 覆盖配置")
            return None
        base_url_raw = raw.get("base_url", raw.get("baseUrl"))
        model_raw = raw.get("model")
        if not isinstance(model_raw, str) or not model_raw.strip():
            model_value: str | None = None
        else:
            model_value = model_raw.strip()
        base_url_value: str | None = None
        if isinstance(base_url_raw, str) and base_url_raw.strip():
            try:
                base_url_value = normalize_ai_base_url(base_url_raw)
            except ApiException:
                logger.warning("忽略包含无效接口地址的私有 AI 覆盖配置")
                return None
        if enabled and (base_url_value is None or model_value is None):
            logger.warning("忽略不完整的私有 AI 覆盖配置")
            return None
        label_raw = raw.get("label")
        if isinstance(label_raw, str) and label_raw.strip():
            label = label_raw.strip()[:120]
        else:
            label = PROVIDER_KINDS[provider]["label"]
        api_key_raw = raw.get("api_key", raw.get("apiKey"))
        api_key: str | None = None
        if isinstance(api_key_raw, str) and api_key_raw.strip():
            api_key = api_key_raw.strip()
        default_raw = raw.get("default_provider", raw.get("defaultProvider"))
        default_value = (
            default_raw.strip()
            if isinstance(default_raw, str) and default_raw.strip()
            else None
        )
        return AiOverride(
            enabled=enabled,
            provider=provider,
            provider_id=provider_id,
            label=label,
            base_url=base_url_value,
            model=model_value,
            api_key=api_key,
            default_provider=default_value,
        )

    def _write_override(self, override: AiOverride) -> None:
        path = self._ensure_private_location()
        temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(path.parent, 0o700)
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(override.private_document(), ensure_ascii=False, indent=2)
                    + "\n"
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            logger.warning(
                "无法保存私有 AI 覆盖配置: %s", type(exc).__name__
            )
            raise ApiException(
                500, "保存 AI 配置失败，请检查本地私有配置目录权限"
            ) from exc

    def _remove_override_file(self) -> None:
        try:
            self.private_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("无法删除私有 AI 覆盖配置: %s", type(exc).__name__)
            raise ApiException(500, "清除 AI 配置失败，请检查本地私有配置目录权限") from exc

    # --------------------------------------------------------------- effective
    def _apply_effective(self) -> None:
        providers = list(self._base_providers)
        default_provider = self._base_default
        error = self._base_error
        override = self._override
        if override is not None and override.enabled:
            existing = next(
                (item for item in providers if item.id == override.provider_id), None
            )
            timeout = (
                existing.timeout_seconds
                if existing is not None
                else DEFAULT_TIMEOUT_SECONDS
            )
            provider = ModelProvider(
                id=override.provider_id,
                label=override.label,
                base_url=override.base_url or "",
                model=override.model or "",
                api_key=override.api_key,
                api_key_env=None,
                timeout_seconds=timeout,
                kind=override.provider,
            )
            replaced = False
            merged: list[ModelProvider] = []
            for item in providers:
                if item.id == override.provider_id:
                    merged.append(provider)
                    replaced = True
                else:
                    merged.append(item)
            if not replaced:
                merged.append(provider)
            providers = merged
            error = None
            requested_default = override.default_provider or override.provider_id
            default_provider = requested_default
        provider_ids = {item.id for item in providers}
        if default_provider is not None and default_provider not in provider_ids:
            default_provider = providers[0].id if providers else None
        self.models_config.replace(
            providers=tuple(providers),
            default_provider=default_provider,
            error=error,
        )

    # ------------------------------------------------------------------ public
    def parquet_status(self) -> ParquetSettingsResponse:
        current = self.store.current_datasets_root
        selected = self.store.selected_base_dir
        default = self.settings.datasets_root
        writable = _is_writable_target(current)
        message = None if writable else "当前 Parquet 目录不可写，请重新选择可写目录。"
        return ParquetSettingsResponse(
            current_dir=str(current),
            default_dir=str(default),
            selected_base_dir=str(selected) if selected is not None else None,
            using_default=selected is None,
            writable=writable,
            message=message,
        )

    def ai_status(self) -> AiSettingsResponse:
        providers_out: list[AiProviderStatus] = []
        override = self._override
        for provider in self.models_config.providers:
            has_key = provider.resolve_key() is not None
            source = (
                "ui"
                if override is not None
                and override.enabled
                and provider.id == override.provider_id
                else "toml"
            )
            providers_out.append(
                AiProviderStatus(
                    id=provider.id,
                    label=provider.label,
                    kind=_infer_kind(provider),
                    model=provider.model,
                    base_url=provider.base_url,
                    available=has_key,
                    has_api_key=has_key,
                    source=source,
                )
            )
        available = any(item.available for item in providers_out)
        if self.models_config.error:
            message = self.models_config.error
        elif not providers_out:
            message = DISABLED_MESSAGE
        elif not available:
            message = (
                "已配置模型提供方，但没有可用的 API Key。"
                "请在本地填写 Key，或检查 TOML 配置引用的环境变量。"
            )
        else:
            message = None
        override_status: AiOverrideStatus | None = None
        if override is not None:
            has_override_key = bool(override.api_key and override.api_key.strip())
            override_status = AiOverrideStatus(
                enabled=override.enabled,
                provider=override.provider,
                provider_id=override.provider_id,
                label=override.label,
                base_url=override.base_url,
                model=override.model,
                has_api_key=has_override_key,
                api_key_masked=MASK if has_override_key else None,
                default_provider=override.default_provider,
            )
        return AiSettingsResponse(
            enabled=available,
            default_provider=self.models_config.default_provider,
            providers=providers_out,
            override_enabled=bool(override is not None and override.enabled),
            override=override_status,
            toml_configured=bool(self._base_providers),
            message=message,
            privacy_notes=list(PRIVACY_NOTES),
        )

    def describe(self) -> SystemSettingsResponse:
        with self._lock:
            return SystemSettingsResponse(
                parquet=self.parquet_status(),
                ai=self.ai_status(),
            )

    # ---------------------------------------------------------------- parquet
    def update_parquet_directory(self, directory: object) -> ParquetSettingsResponse:
        base = _validate_parquet_base(self.settings, directory)
        with self._lock:
            if base == self.settings.datasets_root:
                self.store.reset_storage_base()
            else:
                self.store.configure_storage_base(base)
            return self.parquet_status()

    def reset_parquet_directory(self) -> ParquetSettingsResponse:
        with self._lock:
            self.store.reset_storage_base()
            return self.parquet_status()

    # --------------------------------------------------------------------- ai
    def _base_provider(self, provider_id: str) -> ModelProvider | None:
        for provider in self._base_providers:
            if provider.id == provider_id:
                return provider
        return None

    def update_ai(
        self,
        *,
        enabled: bool | None = None,
        provider: object = None,
        provider_id: object = None,
        label: object = None,
        base_url: object = None,
        model: object = None,
        api_key: object = None,
        default_provider: object = None,
        clear_api_key: bool = False,
    ) -> AiSettingsResponse:
        with self._lock:
            existing = self._override
            if enabled is False:
                if existing is not None:
                    updated = replace(existing, enabled=False)
                    self._write_override(updated)
                    self._override = updated
                self._apply_effective()
                return self.ai_status()

            if provider is None and existing is not None:
                kind = existing.provider
            else:
                kind = _normalize_kind(provider)
            if kind in LOCAL_QA_KEYS:
                resolved_id = kind
            else:
                if provider_id is not None:
                    if not isinstance(provider_id, str) or not PROVIDER_ID_PATTERN.match(
                        provider_id.strip()
                    ):
                        raise bad_request("自定义提供方 ID 格式无效")
                    resolved_id = provider_id.strip()
                elif existing is not None and existing.provider == "custom":
                    resolved_id = existing.provider_id
                else:
                    resolved_id = "custom"

            if label is not None:
                if not isinstance(label, str):
                    raise bad_request("提供方名称格式无效")
                resolved_label = label.strip()
                if len(resolved_label) > 120:
                    raise bad_request("提供方名称不能超过 120 个字符")
            elif existing is not None and existing.provider == kind and existing.label:
                resolved_label = existing.label
            else:
                resolved_label = PROVIDER_KINDS[kind]["label"]
            if not resolved_label:
                resolved_label = PROVIDER_KINDS[kind]["label"]

            if base_url is None and existing is not None:
                resolved_base = existing.base_url
            else:
                resolved_base = base_url
            normalized_base = normalize_ai_base_url(resolved_base)

            if model is None and existing is not None:
                resolved_model_raw = existing.model
            else:
                resolved_model_raw = model
            if not isinstance(resolved_model_raw, str) or not resolved_model_raw.strip():
                raise bad_request("模型名称不能为空")
            resolved_model = resolved_model_raw.strip()
            if len(resolved_model) > 256:
                raise bad_request("模型名称过长")

            base_provider = self._base_provider(resolved_id)
            prior_base_url: str | None = None
            prior_key: str | None = None
            if existing is not None and existing.base_url:
                prior_base_url = existing.base_url
                if existing.base_url == normalized_base:
                    prior_key = existing.api_key
            elif base_provider is not None:
                prior_base_url = base_provider.base_url

            supplied_key: str | None = None
            if api_key is not None:
                if not isinstance(api_key, str):
                    raise bad_request("API Key 格式无效")
                stripped_key = api_key.strip()
                if len(stripped_key) > 4096:
                    raise bad_request("API Key 过长")
                if stripped_key:
                    supplied_key = stripped_key

            if clear_api_key:
                if prior_base_url is not None and normalized_base != prior_base_url:
                    raise bad_request("更改接口地址时必须提供新的 API Key")
                stored_key: str | None = None
            elif supplied_key is not None:
                stored_key = supplied_key
            else:
                if prior_base_url is not None and normalized_base != prior_base_url:
                    raise bad_request(
                        "更改接口地址时必须重新输入 API Key，不会沿用旧密钥"
                    )
                stored_key = prior_key

            if default_provider is None:
                if existing is not None and existing.default_provider:
                    candidate_default = existing.default_provider
                else:
                    candidate_default = resolved_id
            else:
                if not isinstance(default_provider, str):
                    raise bad_request("默认提供方格式无效")
                candidate_default = default_provider.strip() or resolved_id

            candidate = AiOverride(
                enabled=True,
                provider=kind,
                provider_id=resolved_id,
                label=resolved_label,
                base_url=normalized_base,
                model=resolved_model,
                api_key=stored_key,
                default_provider=candidate_default,
            )
            effective_ids = {item.id for item in self._base_providers}
            effective_ids.add(resolved_id)
            if candidate_default not in effective_ids:
                raise bad_request("默认模型提供方不存在")

            self._write_override(candidate)
            self._override = candidate
            self._apply_effective()
            return self.ai_status()

    def disable_ai_override(self) -> AiSettingsResponse:
        with self._lock:
            if self._override is not None:
                updated = replace(self._override, enabled=False)
                self._write_override(updated)
                self._override = updated
            self._apply_effective()
            return self.ai_status()

    def clear_ai_override(self) -> AiSettingsResponse:
        with self._lock:
            self._remove_override_file()
            self._override = None
            self._apply_effective()
            return self.ai_status()

    def clear_ai_key(self) -> AiSettingsResponse:
        with self._lock:
            if self._override is not None:
                updated = replace(self._override, api_key=None)
                self._write_override(updated)
                self._override = updated
            self._apply_effective()
            return self.ai_status()
