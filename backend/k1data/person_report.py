from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

import duckdb

from .config import Settings
from .errors import ApiException, bad_request, conflict, not_found, service_unavailable
from .models import (
    AiAnalysisMessage,
    AiAnalysisProvider,
    ColumnType,
    DatasetMetadata,
    PersonReportGenerateResponse,
    PersonReportLocalResponse,
    PersonReportPreviewResponse,
    PersonReportRequest,
    ReportEvidence,
    ReportFieldMissing,
    ReportSignal,
    Strategy,
    StrategyGroup,
    StrategyPayload,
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
from .sqlutil import quote_identifier, sql_literal
from .store import DatasetStore
from .tasks import TaskStore
from .timeutil import utc_now_iso

logger = logging.getLogger("k1data.person_report")

STRATEGIES_FILE = "strategies.json"

REPORT_CAVEAT = (
    "关键词提及只是本地文本信号，不代表事实、诊断或已证实的行为；"
    "提及不等于证明，需结合业务材料人工核验。"
)

REPORT_LIMITATIONS = [
    "报告仅基于本地关键词子串匹配与聚合计数，未进行语义理解、因果推断或身份核验。",
    "关键词提及不代表事实、诊断或已证实行为，提及不等于证明，必须人工核验。",
    "未向模型发送原始数据行、人员标识值、姓名、联系方式或文本字段原文；模型只收到去重后的聚合统计。",
    "人员键为空的行不计入去重人数分母，只在缺失数据中单独报告。",
    "未选择人员键时以数据行作为分母，重复行不会被合并。",
    "模型撰写的中文综合解读仅作参考，不属于可核验的原始证据。",
]

REPORT_SYSTEM_PROMPT = (
    "你是 K1-Data 的人员特征报告助手。你只能看到服务器端本地计算的聚合统计证据："
    "数据集行数、去重人数分母、缺失数据计数、策略关键词组的提及行数、唯一人数和占比。"
    "证据不包含原始数据行、人员标识值、姓名、联系方式、文本字段原文、类别值、数据集名称或 ID。"
    "请仅依据这些证据用中文撰写可核对的人员特征综合解读，先陈述观察，再给出谨慎建议；"
    "必须明确说明关键词提及不代表事实或已证实行为，提及不等于证明，需人工核验。"
    "不要编造证据中没有的信息，不要声称查看过个体记录，不要生成或执行 SQL。"
)


class StrategyStore:
    """Persistent reusable personnel-trait strategies shared across tasks."""

    def __init__(self, settings: Settings) -> None:
        self.path = settings.data_home / STRATEGIES_FILE
        self._strategies: dict[str, Strategy] = {}
        self._lock = threading.RLock()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._reload()

    def _reload(self) -> None:
        loaded: dict[str, Strategy] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for item in raw:
                    strategy = Strategy.model_validate(item)
                    uuid.UUID(strategy.id)
                    loaded[strategy.id] = strategy
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("跳过无法读取的策略目录 %s: %s", self.path, exc)
        with self._lock:
            self._strategies = loaded

    def _persist(self) -> None:
        payload = [
            item.model_dump(mode="json", by_alias=True)
            for item in sorted(
                self._strategies.values(), key=lambda value: value.created_at
            )
        ]
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def list(self) -> list[Strategy]:
        with self._lock:
            items = [item.model_copy(deep=True) for item in self._strategies.values()]
        items.sort(key=lambda item: item.created_at)
        return items

    def get(self, strategy_id: str) -> Strategy:
        with self._lock:
            strategy = self._strategies.get(strategy_id)
            if strategy is None:
                raise not_found(f"策略不存在: {strategy_id}")
            return strategy.model_copy(deep=True)

    def create(self, payload: StrategyPayload) -> Strategy:
        with self._lock:
            self._ensure_unique_name(payload.name)
            now = utc_now_iso()
            strategy = Strategy(
                id=str(uuid.uuid4()),
                name=payload.name,
                groups=payload.groups,
                created_at=now,
                updated_at=now,
            )
            self._strategies[strategy.id] = strategy
            self._persist()
            return strategy.model_copy(deep=True)

    def update(self, strategy_id: str, payload: StrategyPayload) -> Strategy:
        with self._lock:
            existing = self._strategies.get(strategy_id)
            if existing is None:
                raise not_found(f"策略不存在: {strategy_id}")
            self._ensure_unique_name(payload.name, exclude_id=strategy_id)
            updated = existing.model_copy(
                update={
                    "name": payload.name,
                    "groups": payload.groups,
                    "updated_at": utc_now_iso(),
                }
            )
            self._strategies[strategy_id] = updated
            self._persist()
            return updated.model_copy(deep=True)

    def delete(self, strategy_id: str) -> None:
        with self._lock:
            if strategy_id not in self._strategies:
                raise not_found(f"策略不存在: {strategy_id}")
            self._strategies.pop(strategy_id, None)
            self._persist()

    def _ensure_unique_name(self, name: str, exclude_id: str | None = None) -> None:
        for existing in self._strategies.values():
            if existing.id == exclude_id:
                continue
            if existing.name.casefold() == name.casefold():
                raise conflict(f"策略名称已存在: {name}")


def _condition_for_group(
    fields: list[str], group: StrategyGroup
) -> str:
    if not group.keywords:
        return "FALSE"
    parts: list[str] = []
    for field in fields:
        identifier = quote_identifier(field)
        haystack = f"LOWER(CAST(COALESCE({identifier}, '') AS VARCHAR))"
        for keyword in group.keywords:
            parts.append(f"instr({haystack}, LOWER({sql_literal(keyword)})) > 0")
    return "(" + " OR ".join(parts) + ")"


def _interrupt(connection: duckdb.DuckDBPyConnection) -> None:
    try:
        connection.interrupt()
    except Exception:
        logger.debug("中断报告统计失败", exc_info=True)


def _format_share(share: float) -> str:
    return f"{share * 100:.2f}%"


def _markdown_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def build_report_markdown(
    evidence: ReportEvidence,
    *,
    dataset_name: str | None,
    question: str,
    analysis: str | None = None,
) -> str:
    dataset_label = evidence.dataset
    if dataset_name:
        dataset_label = f"{dataset_name}（{evidence.dataset}）"
    person_key_label = evidence.person_key if evidence.person_key_provided else "未选择（按行计数）"
    denominator_label = "去重人数" if evidence.person_key_provided else "数据行数"
    lines = [
        "# 人员特征分析报告",
        "",
        "## 分析设置",
        "",
        f"- 数据集：{dataset_label}",
        f"- 策略：{evidence.strategy_name}",
        f"- 人员键：{person_key_label or '未选择（按行计数）'}",
        f"- 文本字段：{'、'.join(evidence.text_fields)}",
        f"- 业务问题：{question or '（未填写）'}",
        f"- 分母口径：{denominator_label}",
        "",
        "## 汇总统计",
        "",
        f"- 总行数：{evidence.row_count}",
        f"- 分母（{denominator_label}）：{evidence.denominator}",
        f"- 唯一人员数：{evidence.unique_person_count}",
        f"- 缺失人员键行数：{evidence.missing_person_key_rows}",
        f"- 重复行折叠数：{evidence.duplicate_rows_collapsed}",
        "",
        "## 文本字段缺失数据",
        "",
        "| 字段 | 非空行数 | 缺失行数 | 完整度 |",
        "| --- | ---: | ---: | ---: |",
    ]
    for field in evidence.missing_fields:
        completeness = (
            "—" if field.completeness is None else f"{field.completeness * 100:.2f}%"
        )
        lines.append(
            f"| {_markdown_cell(field.field)} | {field.non_null_count} | "
            f"{field.missing_count} | {completeness} |"
        )
    lines.extend(
        [
            "",
            "## 策略信号分布",
            "",
            "| 关键词组 | 关键词 | 提及行数 | 唯一人数 | 占比 | 分母 |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for signal in evidence.groups:
        lines.append(
            f"| {_markdown_cell(signal.group)} | "
            f"{_markdown_cell('、'.join(signal.keywords) or '（无关键词）')} | "
            f"{signal.matched_row_count} | {signal.unique_person_count} | "
            f"{_format_share(signal.share)} | {evidence.denominator} |"
        )
    lines.extend(
        [
            "",
            "## 证据边界与提示",
            "",
            REPORT_CAVEAT,
            "",
            "## 局限性",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in REPORT_LIMITATIONS)
    if analysis:
        lines.extend(
            [
                "",
                "## AI 综合解读",
                "",
                "> 以下为模型基于上述聚合证据生成的文字解读，不属于可核验的原始证据，需人工核验。",
                "",
                analysis,
            ]
        )
    lines.append("")
    return "\n".join(lines)


class ReportService:
    def __init__(
        self,
        store: DatasetStore,
        settings: Settings,
        config: ModelsConfig,
        strategy_store: StrategyStore,
        task_store: TaskStore | None = None,
        transport: Transport = urllib_transport,
        analysis_service: object | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.config = config
        self.strategy_store = strategy_store
        self.task_store = task_store
        self.transport = transport
        self.analysis_service = analysis_service

    # ------------------------------------------------------------------ model
    def status(self) -> dict[str, object]:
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
        return {
            "enabled": bool(available),
            "default_provider": default_provider,
            "providers": providers,
            "message": self._status_message(providers, available),
        }

    def _status_message(
        self, providers: list[AiAnalysisProvider], available: list[AiAnalysisProvider]
    ) -> str | None:
        if self.config.error:
            return self.config.error
        if not providers:
            return DISABLED_MESSAGE
        if not available:
            return (
                "模型配置已载入，但没有可用的 API Key。"
                "请设置 api_key 或 api_key_env 指向的环境变量。"
            )
        return None

    def _target(
        self, provider_id: str | None
    ) -> tuple[ModelProvider, str]:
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
        message = self._status_message(providers, available)
        if not available:
            raise service_unavailable(message or DISABLED_MESSAGE)
        default_provider = self.config.default_provider
        if default_provider and all(
            provider.id != default_provider for provider in available
        ):
            default_provider = available[0].id if available else default_provider
        if default_provider is None:
            default_provider = available[0].id
        provider = self.config.get(provider_id or default_provider)
        if provider is None:
            raise bad_request("未知的模型提供方")
        key = provider.resolve_key()
        if key is None:
            raise service_unavailable("该模型提供方未配置可用的 API Key")
        return provider, key

    # ---------------------------------------------------------------- inputs
    def _dataset(self, request: PersonReportRequest) -> DatasetMetadata:
        if request.task_id is not None and self.task_store is not None:
            self.task_store.validate_reference(request.task_id)
        dataset = self.store.get(request.dataset_id)
        if request.task_id is not None:
            links = getattr(self.task_store, "links", None)
            visible = (
                links.is_visible(dataset, request.task_id)
                if links is not None
                else dataset.task_id in {None, request.task_id}
            )
            if not visible:
                raise not_found(f"数据集不存在: {request.dataset_id}")
        columns = {column.name: column for column in dataset.columns}
        if request.person_key is not None and request.person_key not in columns:
            raise bad_request(f"人员键字段不存在: {request.person_key}")
        for field_name in request.text_fields:
            column = columns.get(field_name)
            if column is None:
                raise bad_request(f"文本字段不存在: {field_name}")
            if column.type is not ColumnType.TEXT:
                raise bad_request(f"字段不是文本类型: {field_name}")
        return dataset

    def _strategy(self, request: PersonReportRequest) -> StrategyPayload:
        if request.strategy is not None:
            return StrategyPayload.model_validate(
                request.strategy.model_dump(by_alias=True)
            )
        if request.strategy_id:
            saved = self.strategy_store.get(request.strategy_id)
            return StrategyPayload(name=saved.name, groups=saved.groups)
        raise bad_request("请选择已保存策略或提供策略配置")

    # ------------------------------------------------------------- evidence
    def _compute(
        self, request: PersonReportRequest
    ) -> tuple[DatasetMetadata, StrategyPayload, ReportEvidence]:
        dataset = self._dataset(request)
        strategy = self._strategy(request)
        parquet = self.store.parquet_path(dataset.id)
        person_key = request.person_key
        key_expr = (
            f"NULLIF(TRIM(CAST({quote_identifier(person_key)} AS VARCHAR)), '')"
            if person_key
            else None
        )
        select_items = ["COUNT(*)"]
        if key_expr is not None:
            select_items.extend(
                [
                    f"COUNT(*) FILTER (WHERE {key_expr} IS NULL)",
                    f"COUNT(DISTINCT {key_expr})",
                ]
            )
        for field_name in request.text_fields:
            identifier = quote_identifier(field_name)
            missing = (
                f"({identifier} IS NULL OR "
                f"TRIM(CAST({identifier} AS VARCHAR)) = '')"
            )
            select_items.append(f"SUM(CASE WHEN {missing} THEN 1 ELSE 0 END)")
        for group in strategy.groups:
            condition = _condition_for_group(request.text_fields, group)
            select_items.append(f"COUNT(*) FILTER (WHERE {condition})")
            if key_expr is not None:
                select_items.append(
                    f"COUNT(DISTINCT CASE WHEN {condition} THEN {key_expr} END)"
                )
        sql = (
            f"SELECT {', '.join(select_items)} "
            f"FROM read_parquet({sql_literal(str(parquet))})"
        )
        timeout_seconds = max(1, self.settings.query_timeout_seconds)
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
            raise ApiException(504, f"报告统计超过 {timeout_seconds} 秒，已中止") from exc
        except duckdb.Error as exc:
            if "interrupt" in str(exc).lower():
                raise ApiException(504, f"报告统计超过 {timeout_seconds} 秒，已中止") from exc
            logger.warning(
                "计算人员特征报告失败 dataset=%s type=%s", dataset.id, type(exc).__name__
            )
            raise ApiException(500, "计算人员特征报告失败，请检查数据集与字段配置") from exc
        finally:
            if timer is not None:
                timer.cancel()
            try:
                connection.close()
            except Exception:
                logger.debug("关闭报告统计连接失败", exc_info=True)

        if row is None:
            raise ApiException(500, "计算人员特征报告失败：没有返回结果")
        values = list(row)
        cursor = 0
        row_count = int(values[cursor] or 0)
        cursor += 1
        if key_expr is not None:
            missing_person_rows = int(values[cursor] or 0)
            denominator = int(values[cursor + 1] or 0)
            cursor += 2
        else:
            missing_person_rows = 0
            denominator = row_count
        missing_fields: list[ReportFieldMissing] = []
        for field_name in request.text_fields:
            missing_count = int(values[cursor] or 0)
            cursor += 1
            non_null = max(0, row_count - missing_count)
            missing_fields.append(
                ReportFieldMissing(
                    field=field_name,
                    missing_count=missing_count,
                    non_null_count=non_null,
                    completeness=(
                        round(non_null / row_count, 4) if row_count > 0 else None
                    ),
                )
            )
        groups: list[ReportSignal] = []
        for group in strategy.groups:
            matched_rows = int(values[cursor] or 0)
            cursor += 1
            if key_expr is not None:
                unique_persons = int(values[cursor] or 0)
                cursor += 1
            else:
                unique_persons = matched_rows
            share = (
                round(unique_persons / denominator, 6) if denominator > 0 else 0.0
            )
            groups.append(
                ReportSignal(
                    group=group.name,
                    keywords=list(group.keywords),
                    matched_row_count=matched_rows,
                    unique_person_count=unique_persons,
                    share=share,
                )
            )
        if key_expr is not None:
            valid_rows = max(0, row_count - missing_person_rows)
            collapsed = max(0, valid_rows - denominator)
        else:
            collapsed = 0
        evidence = ReportEvidence(
            dataset="dataset_0",
            strategy_name=strategy.name,
            row_count=row_count,
            denominator=denominator,
            unique_person_count=denominator,
            person_key_provided=person_key is not None,
            person_key=person_key,
            text_fields=list(request.text_fields),
            missing_person_key_rows=missing_person_rows,
            duplicate_rows_collapsed=collapsed,
            missing_fields=missing_fields,
            groups=groups,
        )
        return dataset, strategy, evidence

    # ------------------------------------------------------------- messages
    @staticmethod
    def _build_messages(
        evidence: ReportEvidence,
        strategy: StrategyPayload,
        question: str,
    ) -> list[dict[str, str]]:
        strategy_payload = strategy.model_dump(mode="json", by_alias=True)
        evidence_payload = evidence.model_dump(mode="json", by_alias=True)
        user_message = (
            "业务问题：\n"
            f"{question or '请分析该策略信号分布与人员特征，并说明局限。'}\n\n"
            "本地计算的策略与聚合证据（无原始行、人员标识值、姓名、联系方式或文本原文）：\n"
            f"{json.dumps({'strategy': strategy_payload, 'evidence': evidence_payload}, ensure_ascii=False, indent=2)}\n\n"
            f"重要提示：{REPORT_CAVEAT}\n"
            "请用中文输出：1) 证据支持的观察；2) 谨慎解释或建议；3) 局限与无法判断；"
            "并明确说明关键词提及不代表事实或已证实行为，需人工核验。不要输出 SQL。"
        )
        return [
            {"role": "system", "content": REPORT_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ]

    # --------------------------------------------------------------- public
    def local(self, request: PersonReportRequest) -> PersonReportLocalResponse:
        dataset, _strategy, evidence = self._compute(request)
        return PersonReportLocalResponse(
            evidence=evidence,
            caveat=REPORT_CAVEAT,
            limitations=list(REPORT_LIMITATIONS),
            markdown=build_report_markdown(
                evidence,
                dataset_name=dataset.name,
                question=request.question,
            ),
        )

    def preview(self, request: PersonReportRequest) -> PersonReportPreviewResponse:
        provider, _key = self._target(request.provider)
        _dataset, strategy, evidence = self._compute(request)
        messages = self._build_messages(evidence, strategy, request.question)
        return PersonReportPreviewResponse(
            provider=AiAnalysisProvider(
                id=provider.id,
                label=provider.label,
                model=provider.model,
                available=True,
            ),
            messages=[
                AiAnalysisMessage(role=item["role"], content=item["content"])
                for item in messages
            ],
            evidence=evidence,
            caveat=REPORT_CAVEAT,
            limitations=list(REPORT_LIMITATIONS),
        )

    def generate(self, request: PersonReportRequest) -> PersonReportGenerateResponse:
        provider, key = self._target(request.provider)
        dataset, strategy, evidence = self._compute(request)
        messages = self._build_messages(evidence, strategy, request.question)
        content = self._complete(provider, key, messages)
        return PersonReportGenerateResponse(
            analysis=content,
            provider=provider.id,
            model=provider.model,
            evidence=evidence,
            caveat=REPORT_CAVEAT,
            limitations=list(REPORT_LIMITATIONS),
            markdown=build_report_markdown(
                evidence,
                dataset_name=dataset.name,
                question=request.question,
                analysis=content,
            ),
            question=request.question,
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
        transport = self.transport
        if transport is urllib_transport and self.analysis_service is not None:
            candidate = getattr(self.analysis_service, "transport", None)
            if callable(candidate):
                transport = candidate
        try:
            response = transport(request)
        except Nl2SqlTransportError as exc:
            logger.warning("报告模型请求失败 provider=%s kind=%s", provider.id, exc.kind)
            if exc.kind == "timeout":
                raise ApiException(504, "AI 综合解读超时，请稍后重试") from exc
            if exc.kind == "too_large":
                raise ApiException(502, "模型响应过大，已拒绝") from exc
            raise ApiException(502, "无法连接模型服务") from exc
        except Exception as exc:
            logger.warning(
                "报告模型请求异常 provider=%s type=%s", provider.id, type(exc).__name__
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
