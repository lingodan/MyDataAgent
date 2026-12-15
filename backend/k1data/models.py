from __future__ import annotations

import re
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def to_camel(value: str) -> str:
    parts = value.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
        str_strip_whitespace=False,
    )


class ColumnType(str, Enum):
    TEXT = "text"
    INTEGER = "integer"
    DECIMAL = "decimal"
    DATE = "date"

    @property
    def duckdb_type(self) -> str:
        return {
            ColumnType.TEXT: "VARCHAR",
            ColumnType.INTEGER: "BIGINT",
            ColumnType.DECIMAL: "DECIMAL(38,8)",
            ColumnType.DATE: "DATE",
        }[self]

    @property
    def label(self) -> str:
        return {
            ColumnType.TEXT: "文本",
            ColumnType.INTEGER: "整数",
            ColumnType.DECIMAL: "金额",
            ColumnType.DATE: "日期",
        }[self]

    @classmethod
    def parse(cls, value: object) -> ColumnType:
        if isinstance(value, cls):
            return value
        if not isinstance(value, str) or not value.strip():
            raise ValueError("字段类型不能为空")
        normalized = value.strip().lower()
        aliases = {
            "text": cls.TEXT,
            "string": cls.TEXT,
            "varchar": cls.TEXT,
            "integer": cls.INTEGER,
            "int": cls.INTEGER,
            "bigint": cls.INTEGER,
            "decimal": cls.DECIMAL,
            "amount": cls.DECIMAL,
            "number": cls.DECIMAL,
            "date": cls.DATE,
        }
        try:
            return aliases[normalized]
        except KeyError as exc:
            raise ValueError(f"不支持的字段类型: {value}") from exc


class ColumnSpec(ApiModel):
    name: str
    type: ColumnType


class ColumnInfo(ApiModel):
    name: str
    type: str


class SheetInfo(ApiModel):
    name: str
    row_count: int | None
    headers: list[str]
    inferred_types: dict[str, str] = Field(default_factory=dict)


class UploadResponse(ApiModel):
    upload_id: str
    file_name: str
    size: int
    sheets: list[SheetInfo]


class ImportRequest(ApiModel):
    upload_id: str
    sheet_name: str
    dataset_name: str
    column_types: dict[str, str] = Field(default_factory=dict)
    task_id: str | None = None

    @field_validator("task_id", mode="before")
    @classmethod
    def valid_task_id(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("任务 ID 必须是文本")
        stripped = value.strip()
        return stripped or None

    @field_validator("upload_id", "sheet_name")
    @classmethod
    def not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("不能为空")
        return stripped

    @field_validator("dataset_name")
    @classmethod
    def valid_dataset_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("数据集名称不能为空")
        if len(stripped) > 120:
            raise ValueError("数据集名称不能超过 120 个字符")
        return stripped

    @field_validator("column_types", mode="before")
    @classmethod
    def valid_column_types(cls, value: object) -> dict[str, str]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("字段类型映射必须是对象")  # noqa: TRY004
        result: dict[str, str] = {}
        for raw_key, raw_type in value.items():
            key = str(raw_key)
            result[key] = ColumnType.parse(raw_type).value
        return result


ImportStatusLiteral = Literal["queued", "running", "succeeded", "failed"]


class ImportStatusResponse(ApiModel):
    id: str
    status: ImportStatusLiteral
    upload_id: str
    dataset_id: str | None
    dataset_name: str
    sheet_name: str
    rows_processed: int
    row_count: int
    message: str | None
    cell: str | None
    row: int | None
    column: int | None
    created_at: str
    updated_at: str
    elapsed_ms: int


class DatasetMetadata(ApiModel):
    id: str
    name: str
    source_file_name: str
    sheet_name: str
    source_sha256: str | None = None
    row_count: int
    imported_at: str
    columns: list[ColumnSpec]
    task_id: str | None = None
    linked_task_ids: list[str] = Field(default_factory=list)
    linked_public: bool = False


class DatasetLinkInfo(ApiModel):
    dataset_id: str
    task_id: str | None = None
    created_at: str


class TaskInfo(ApiModel):
    id: str
    name: str
    created_at: str


class TaskCreateRequest(ApiModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("任务名称不能为空")
        if len(stripped) > 120:
            raise ValueError("任务名称不能超过 120 个字符")
        return stripped


class DatasetAssignRequest(ApiModel):
    task_id: str | None = None

    @field_validator("task_id", mode="before")
    @classmethod
    def valid_task_id(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("任务 ID 必须是文本")
        stripped = value.strip()
        return stripped or None


class TableResult(ApiModel):
    columns: list[ColumnInfo]
    rows: list[list[Any]]
    truncated: bool
    elapsed_ms: int
    tables: list[QueryTable] = Field(default_factory=list)
    page: int | None = None
    page_size: int | None = None
    has_previous: bool = False
    has_next: bool = False


class QueryTable(ApiModel):
    view: str
    dataset_id: str
    name: str


class DatasetDetail(ApiModel):
    dataset: DatasetMetadata
    preview: TableResult


class QueryRequest(ApiModel):
    dataset_ids: list[str] = Field(min_length=1, max_length=5)
    sql: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    page_size: int | None = Field(default=None, ge=1)
    task_id: str | None = None

    @field_validator("task_id", mode="before")
    @classmethod
    def valid_task_id(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("任务 ID 必须是文本")
        stripped = value.strip()
        return stripped or None

    @field_validator("dataset_ids")
    @classmethod
    def valid_dataset_ids(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("数据集 ID 不能为空")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("数据集不能重复选择")
        return cleaned

    @field_validator("sql")
    @classmethod
    def valid_sql(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("SQL 不能为空")
        if len(value) > 20_000:
            raise ValueError("SQL 过长")
        return value


class Nl2SqlProvider(ApiModel):
    id: str
    label: str
    model: str
    available: bool


class Nl2SqlConfigResponse(ApiModel):
    enabled: bool
    default_provider: str | None
    providers: list[Nl2SqlProvider]
    message: str | None


class Nl2SqlRequest(ApiModel):
    dataset_ids: list[str] = Field(min_length=1, max_length=5)
    question: str = Field(min_length=1, max_length=2_000)
    provider: str | None = None
    task_id: str | None = None

    @field_validator("task_id", mode="before")
    @classmethod
    def valid_task_id(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("任务 ID 必须是文本")
        stripped = value.strip()
        return stripped or None

    @field_validator("dataset_ids")
    @classmethod
    def valid_dataset_ids(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("数据集 ID 不能为空")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("数据集不能重复选择")
        return cleaned

    @field_validator("question")
    @classmethod
    def valid_question(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("自然语言问题不能为空")
        if len(stripped) > 2_000:
            raise ValueError("自然语言问题不能超过 2000 个字符")
        return stripped

    @field_validator("provider")
    @classmethod
    def valid_provider(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class Nl2SqlMessage(ApiModel):
    role: str
    content: str


class Nl2SqlPreviewResponse(ApiModel):
    provider: Nl2SqlProvider
    messages: list[Nl2SqlMessage]


class Nl2SqlGenerateResponse(ApiModel):
    sql: str
    provider: str
    model: str


class HealthLimits(ApiModel):
    query_max_rows: int
    query_timeout_seconds: int
    preview_rows: int
    max_upload_mb: int
    max_datasets_per_query: int
    query_max_page_size: int = 1000


class HealthResponse(ApiModel):
    status: str
    version: str
    datasets: int
    time: str
    limits: HealthLimits


_SAFE_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def is_uuid(value: str) -> bool:
    return bool(_SAFE_ID.match(value))


class AiAnalysisProvider(ApiModel):
    id: str
    label: str
    model: str
    available: bool


class AiAnalysisConfigResponse(ApiModel):
    enabled: bool
    default_provider: str | None
    providers: list[AiAnalysisProvider]
    message: str | None


class AiAnalysisRequest(Nl2SqlRequest):
    pass


class AiAnalysisMessage(ApiModel):
    role: str
    content: str


class ColumnAnalysis(ApiModel):
    column: str
    type: str
    non_null_count: int
    null_count: int
    completeness: float | None
    distinct_count: int
    min: Any | None = None
    max: Any | None = None
    average: Any | None = None
    total: Any | None = None
    min_date: str | None = None
    max_date: str | None = None


class DatasetAnalysis(ApiModel):
    dataset: str
    row_count: int
    columns: list[ColumnAnalysis]


class AiAnalysisEvidence(ApiModel):
    datasets: list[DatasetAnalysis]


class AiAnalysisPreviewResponse(ApiModel):
    provider: AiAnalysisProvider
    messages: list[AiAnalysisMessage]


class AiAnalysisResponse(ApiModel):
    analysis: str
    provider: str
    model: str
    evidence: AiAnalysisEvidence
    limitations: list[str]


class SaveQueryRequest(ApiModel):
    dataset_ids: list[str] = Field(min_length=1, max_length=5)
    sql: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=120)
    task_id: str | None = None

    @field_validator("dataset_ids")
    @classmethod
    def valid_dataset_ids(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned):
            raise ValueError("数据集 ID 不能为空")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("数据集不能重复选择")
        return cleaned

    @field_validator("sql")
    @classmethod
    def valid_sql(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("SQL 不能为空")
        if len(value) > 20_000:
            raise ValueError("SQL 过长")
        return value

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("数据集名称不能为空")
        if len(stripped) > 120:
            raise ValueError("数据集名称不能超过 120 个字符")
        return stripped

    @field_validator("task_id", mode="before")
    @classmethod
    def valid_task_id(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("任务 ID 必须是文本")
        stripped = value.strip()
        return stripped or None


class StrategyGroup(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    keywords: list[str] = Field(default_factory=list, max_length=200)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("关键词组名称不能为空")
        if len(stripped) > 120:
            raise ValueError("关键词组名称不能超过 120 个字符")
        return stripped

    @field_validator("keywords", mode="before")
    @classmethod
    def valid_keywords(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("关键词必须是列表")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                raise ValueError("关键词必须是文本")
            keyword = item.strip()
            if not keyword:
                continue
            if len(keyword) > 120:
                raise ValueError("单个关键词不能超过 120 个字符")
            if keyword not in seen:
                seen.add(keyword)
                cleaned.append(keyword)
        if len(cleaned) > 200:
            raise ValueError("单个关键词组最多 200 个关键词")
        return cleaned


class StrategyPayload(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    groups: list[StrategyGroup] = Field(min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("策略名称不能为空")
        if len(stripped) > 120:
            raise ValueError("策略名称不能超过 120 个字符")
        return stripped


class Strategy(StrategyPayload):
    id: str
    created_at: str
    updated_at: str


class PersonReportRequest(ApiModel):
    dataset_id: str = Field(min_length=1)
    person_key: str | None = None
    text_fields: list[str] = Field(min_length=1, max_length=100)
    strategy_id: str | None = None
    strategy: StrategyPayload | None = None
    question: str = Field(default="", max_length=2_000)
    provider: str | None = None
    task_id: str | None = None

    @field_validator("dataset_id")
    @classmethod
    def valid_dataset_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("数据集 ID 不能为空")
        return stripped

    @field_validator("person_key", "strategy_id", "provider", "task_id", mode="before")
    @classmethod
    def optional_text(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("参数必须是文本")
        stripped = value.strip()
        return stripped or None

    @field_validator("text_fields")
    @classmethod
    def valid_text_fields(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            name = item.strip()
            if not name:
                raise ValueError("文本字段不能为空")
            if name not in seen:
                seen.add(name)
                cleaned.append(name)
        if not cleaned:
            raise ValueError("请至少选择一个文本字段")
        return cleaned

    @field_validator("question")
    @classmethod
    def valid_question(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) > 2_000:
            raise ValueError("业务问题不能超过 2000 个字符")
        return stripped


class ReportFieldMissing(ApiModel):
    field: str
    missing_count: int
    non_null_count: int
    completeness: float | None


class ReportSignal(ApiModel):
    group: str
    keywords: list[str]
    matched_row_count: int
    unique_person_count: int
    share: float


class ReportEvidence(ApiModel):
    dataset: str
    strategy_name: str
    row_count: int
    denominator: int
    unique_person_count: int
    person_key_provided: bool
    person_key: str | None = None
    text_fields: list[str]
    missing_person_key_rows: int
    duplicate_rows_collapsed: int
    missing_fields: list[ReportFieldMissing]
    groups: list[ReportSignal]


class PersonReportLocalResponse(ApiModel):
    evidence: ReportEvidence
    caveat: str
    limitations: list[str]
    markdown: str


class PersonReportPreviewResponse(ApiModel):
    provider: AiAnalysisProvider
    messages: list[AiAnalysisMessage]
    evidence: ReportEvidence
    caveat: str
    limitations: list[str]


class PersonReportGenerateResponse(ApiModel):
    analysis: str
    provider: str
    model: str
    evidence: ReportEvidence
    caveat: str
    limitations: list[str]
    markdown: str
    question: str
