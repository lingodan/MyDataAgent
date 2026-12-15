from __future__ import annotations

import json
import logging
import math
import threading
import time
from typing import Any

import duckdb

from .config import Settings
from .errors import ApiException, bad_request, not_found, service_unavailable
from .models import (
    AiAnalysisConfigResponse,
    AiAnalysisEvidence,
    AiAnalysisMessage,
    AiAnalysisPreviewResponse,
    AiAnalysisProvider,
    AiAnalysisRequest,
    AiAnalysisResponse,
    ColumnAnalysis,
    ColumnType,
    DatasetAnalysis,
    DatasetMetadata,
)
from .nl2sql import (
    DEFAULT_TIMEOUT_SECONDS,
    DISABLED_MESSAGE,
    ModelHttpRequest,
    ModelProvider,
    ModelsConfig,
    Nl2SqlTransportError,
    Transport,
    urllib_transport,
)
from .result import json_safe
from .sqlutil import quote_identifier, sql_literal
from .store import DatasetStore

logger = logging.getLogger("k1data.analysis")

SYSTEM_PROMPT = (
    "你是 K1-Data 的中文数据分析助手。你只能看到服务器端本地计算的聚合统计证据："
    "数据集行数、每列完整度、去重计数、数值摘要，以及日期列的边界。"
    "证据不包含原始数据行、ID/标识符、长文本/健康内容或类别值。"
    "请仅依据这些证据用中文撰写业务分析：先列出可核对的观察，再给出谨慎的解释或建议，"
    "并明确列出局限与无法判断的内容。不要编造证据中没有的信息，不要声称查看过个体记录。"
    "文字叙述和个别结论不属于 MVP 证据，必须提示需要人工核验。"
    "不要生成、改写或请求执行 SQL，也不要建议系统自动执行未受限查询。"
)

LIMITATIONS = [
    "MVP 证据仅包含本地计算的聚合统计（行数、完整度、去重计数、数值摘要和日期边界）。",
    "模型撰写的中文文字叙述和个别结论不属于 MVP 证据，必须人工核验。",
    "未向模型发送原始数据行、ID/标识符、长文本/健康内容或类别值，模型无法看到个体记录。",
    "模型不生成也不执行 SQL；分析结果不来自自动查询，不会访问本地文件或外部数据。",
]


def _build_messages(
    evidence: AiAnalysisEvidence, question: str
) -> list[dict[str, str]]:
    evidence_json = json.dumps(
        evidence.model_dump(mode="json", by_alias=True, exclude_none=True),
        ensure_ascii=False,
        indent=2,
    )
    user_message = (
        "业务问题：\n"
        f"{question}\n\n"
        "本地计算的聚合统计证据（无原始行、ID/标识符、长文本/健康内容或类别值）：\n"
        f"{evidence_json}\n\n"
        "请用中文输出分析，区分“证据支持的观察”“推测或建议”“局限与无法判断”，"
        "并明确说明文字叙述和个别结论不属于 MVP 证据，需要人工核验。"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]


def _compute_dataset_evidence(
    store: DatasetStore,
    settings: Settings,
    dataset: DatasetMetadata,
    index: int,
) -> DatasetAnalysis:
    parquet = store.parquet_path(dataset.id)
    select_items = ["COUNT(*)"]
    column_layout: list[tuple[Any, bool, bool]] = []
    for column in dataset.columns:
        identifier = quote_identifier(column.name)
        numeric = column.type in {ColumnType.INTEGER, ColumnType.DECIMAL}
        dated = column.type == ColumnType.DATE
        select_items.extend(
            [f"COUNT({identifier})", f"COUNT(DISTINCT {identifier})"]
        )
        if numeric:
            select_items.extend(
                [
                    f"MIN({identifier})",
                    f"MAX({identifier})",
                    f"AVG({identifier})",
                    f"SUM({identifier})",
                ]
            )
        elif dated:
            select_items.extend([f"MIN({identifier})", f"MAX({identifier})"])
        column_layout.append((column, numeric, dated))

    sql = (
        f"SELECT {', '.join(select_items)} "
        f"FROM read_parquet({sql_literal(str(parquet))})"
    )
    timeout_seconds = max(1, settings.query_timeout_seconds)
    connection = duckdb.connect()
    timer: threading.Timer | None = None
    try:
        connection.execute("SET threads=2")
        connection.execute(
            f"SET allowed_directories = [{sql_literal(str(parquet.parent))}]"
        )
        connection.execute("SET enable_external_access = false")
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        connection.execute("SET allow_community_extensions = false")
        connection.execute("SET allow_unsigned_extensions = false")
        connection.execute("SET lock_configuration = true")
        timer = threading.Timer(timeout_seconds, _interrupt, args=(connection,))
        timer.daemon = True
        timer.start()
        row = connection.execute(sql).fetchone()
    except duckdb.InterruptException as exc:
        raise ApiException(504, f"聚合统计计算超过 {timeout_seconds} 秒，已中止") from exc
    except duckdb.Error as exc:
        if "interrupt" in str(exc).lower():
            raise ApiException(504, f"聚合统计计算超过 {timeout_seconds} 秒，已中止") from exc
        logger.warning("计算聚合统计失败 dataset=%s type=%s", dataset.id, type(exc).__name__)
        raise ApiException(500, "计算聚合统计失败，请检查数据集") from exc
    finally:
        if timer is not None:
            timer.cancel()
        try:
            connection.close()
        except Exception:
            logger.debug("关闭统计连接失败", exc_info=True)

    if row is None:
        raise ApiException(500, "计算聚合统计失败：没有返回结果")
    values = list(row)
    row_count = int(values[0] or 0)
    cursor = 1
    columns: list[ColumnAnalysis] = []
    for column, numeric, dated in column_layout:
        non_null = int(values[cursor] or 0)
        distinct = int(values[cursor + 1] or 0)
        cursor += 2
        extra: dict[str, Any] = {}
        if numeric:
            average = json_safe(values[cursor + 2])
            if isinstance(average, float) and math.isfinite(average):
                average = f"{average:.6f}".rstrip("0").rstrip(".")
            extra["min"] = json_safe(values[cursor])
            extra["max"] = json_safe(values[cursor + 1])
            extra["average"] = average
            extra["total"] = json_safe(values[cursor + 3])
            cursor += 4
        elif dated:
            extra["min_date"] = json_safe(values[cursor])
            extra["max_date"] = json_safe(values[cursor + 1])
            cursor += 2
        columns.append(
            ColumnAnalysis(
                column=column.name,
                type=column.type.value,
                non_null_count=non_null,
                null_count=row_count - non_null,
                completeness=(
                    round(non_null / row_count, 4) if row_count > 0 else None
                ),
                distinct_count=distinct,
                **extra,
            )
        )
    return DatasetAnalysis(
        dataset=f"dataset_{index}",
        row_count=row_count,
        columns=columns,
    )


def _interrupt(connection: duckdb.DuckDBPyConnection) -> None:
    try:
        connection.interrupt()
    except Exception:
        logger.debug("中断统计计算失败", exc_info=True)


class AnalysisService:
    def __init__(
        self,
        store: DatasetStore,
        settings: Settings,
        config: ModelsConfig,
        transport: Transport = urllib_transport,
        task_store: object | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.config = config
        self.transport = transport
        self.task_store = task_store

    def status(self) -> AiAnalysisConfigResponse:
        providers = [
            AiAnalysisProvider(
                id=provider.id,
                label=provider.label,
                model=provider.model,
                available=provider.resolve_key() is not None,
            )
            for provider in self.config.providers
        ]
        available = [provider for provider in providers if provider.available]
        default_provider = self.config.default_provider
        if default_provider and all(
            provider.id != default_provider for provider in available
        ):
            default_provider = available[0].id if available else default_provider
        if default_provider is None and available:
            default_provider = available[0].id
        if self.config.error:
            message = self.config.error
        elif not providers:
            message = DISABLED_MESSAGE
        elif not available:
            message = (
                "模型配置已载入，但没有可用的 API Key。"
                "请设置 api_key 或 api_key_env 指向的环境变量。"
            )
        else:
            message = None
        return AiAnalysisConfigResponse(
            enabled=bool(available),
            default_provider=default_provider,
            providers=providers,
            message=message,
        )

    def _datasets(self, request: AiAnalysisRequest) -> list[DatasetMetadata]:
        dataset_ids = request.dataset_ids
        if len(set(dataset_ids)) != len(dataset_ids):
            raise bad_request("数据集不能重复选择")
        if len(dataset_ids) > self.settings.max_datasets_per_query:
            raise bad_request(
                f"单次最多关联 {self.settings.max_datasets_per_query} 个数据集"
            )
        task_id = getattr(request, "task_id", None)
        if task_id is not None and self.task_store is not None:
            self.task_store.validate_reference(task_id)  # type: ignore[attr-defined]
        datasets: list[DatasetMetadata] = []
        for dataset_id in dataset_ids:
            metadata = self.store.get(dataset_id)
            if task_id is not None:
                links = getattr(self.task_store, "links", None)
                visible = (
                    links.is_visible(metadata, task_id)
                    if links is not None
                    else metadata.task_id in {None, task_id}
                )
                if not visible:
                    raise not_found(f"数据集不存在: {dataset_id}")
            datasets.append(metadata)
        return datasets

    def _target(self, request: AiAnalysisRequest) -> tuple[ModelProvider, str]:
        status = self.status()
        if not status.enabled:
            raise service_unavailable(status.message or DISABLED_MESSAGE)
        provider = self.config.get(request.provider or status.default_provider)
        if provider is None:
            raise bad_request("未知的模型提供方")
        key = provider.resolve_key()
        if key is None:
            raise service_unavailable("该模型提供方未配置可用的 API Key")
        return provider, key

    def _evidence(
        self, request: AiAnalysisRequest
    ) -> tuple[list[DatasetMetadata], AiAnalysisEvidence]:
        datasets = self._datasets(request)
        evidence = AiAnalysisEvidence(
            datasets=[
                _compute_dataset_evidence(
                    self.store, self.settings, dataset, index
                )
                for index, dataset in enumerate(datasets)
            ]
        )
        return datasets, evidence

    def preview(self, request: AiAnalysisRequest) -> AiAnalysisPreviewResponse:
        provider, _key = self._target(request)
        _datasets, evidence = self._evidence(request)
        messages = _build_messages(evidence, request.question)
        return AiAnalysisPreviewResponse(
            provider=AiAnalysisProvider(
                id=provider.id,
                label=provider.label,
                model=provider.model,
                available=True,
            ),
            messages=[
                AiAnalysisMessage(role=message["role"], content=message["content"])
                for message in messages
            ],
        )

    def generate(self, request: AiAnalysisRequest) -> AiAnalysisResponse:
        provider, key = self._target(request)
        _datasets, evidence = self._evidence(request)
        messages = _build_messages(evidence, request.question)
        content = self._complete(provider, key, messages)
        return AiAnalysisResponse(
            analysis=content,
            provider=provider.id,
            model=provider.model,
            evidence=evidence,
            limitations=LIMITATIONS,
        )

    def _complete(
        self,
        provider: ModelProvider,
        key: str,
        messages: list[dict[str, str]],
    ) -> str:
        payload = {
            "model": provider.model,
            "messages": messages,
            "temperature": 0,
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        request = ModelHttpRequest(
            url=provider.endpoint,
            headers=headers,
            body=body,
            timeout_seconds=float(provider.timeout_seconds or DEFAULT_TIMEOUT_SECONDS),
        )
        try:
            response = self.transport(request)
        except Nl2SqlTransportError as exc:
            logger.warning("模型请求失败 provider=%s kind=%s", provider.id, exc.kind)
            if exc.kind == "timeout":
                raise ApiException(504, "AI 分析超时，请稍后重试") from exc
            if exc.kind == "too_large":
                raise ApiException(502, "模型响应过大，已拒绝") from exc
            raise ApiException(502, "无法连接模型服务") from exc
        except Exception as exc:
            logger.warning(
                "模型请求异常 provider=%s type=%s", provider.id, type(exc).__name__
            )
            raise ApiException(502, "模型请求失败") from exc

        if not 200 <= response.status_code < 300:
            logger.warning(
                "模型服务返回错误 provider=%s status=%s",
                provider.id,
                response.status_code,
            )
            if response.status_code in {401, 403}:
                raise ApiException(502, "模型服务鉴权失败，请检查 API Key 配置")
            if response.status_code == 429:
                raise ApiException(503, "模型服务请求过于频繁，请稍后重试")
            raise ApiException(502, "模型服务返回错误")

        try:
            parsed = json.loads(response.body.decode("utf-8"))
            content = parsed["choices"][0]["message"]["content"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise ApiException(502, "模型服务返回格式异常") from None
        if not isinstance(content, str) or not content.strip():
            raise ApiException(502, "模型没有返回可用的分析")
        return content.strip()
