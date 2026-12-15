from __future__ import annotations

import json
import logging
import os
import re
import threading
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlsplit

import duckdb

from .config import Settings
from .errors import ApiException, bad_request, service_unavailable
from .models import (
    DatasetMetadata,
    Nl2SqlConfigResponse,
    Nl2SqlGenerateResponse,
    Nl2SqlMessage,
    Nl2SqlPreviewResponse,
    Nl2SqlProvider,
    Nl2SqlRequest,
)
from .query import validate_sql
from .sqlutil import quote_identifier
from .store import DatasetStore

logger = logging.getLogger("k1data.nl2sql")

SYSTEM_PROMPT = (
    "You generate one read-only DuckDB SQL query for a local analytics tool. "
    "Use only the synthetic table aliases and columns in the schema. "
    "Reference selected tables as dataset_0, dataset_1, ... and never invent tables or columns. "
    "Each selected dataset alias represents a set of records, not a predicate or a label. "
    "Never assume a text column (such as 人员画像 or 客户基础画像) encodes membership in a "
    "cohort named by the user. Do not invent LIKE, ILIKE, contains, or other text predicates "
    "to decide whether a record belongs to a business cohort named by the user; a cohort "
    "must come from an explicitly selected list/dataset, not from a guessed string match. "
    "Use literal text matching only for explicit text search requests where the user clearly "
    "asks to find a keyword/substring or describes a text search condition. "
    "Honor explicit user table roles: when the user says one selected dataset is a 名单/list and "
    "another is a profile/画像, use the list as the base and LEFT JOIN the profile to preserve "
    "all list members, then deduplicate (for example with DISTINCT or GROUP BY) when a join can "
    "repeat rows. Do not drop list members by turning a LEFT JOIN into an INNER JOIN. "
    "If the selected schema lacks a necessary list, field, or 统计口径/definition, do not fabricate "
    "predicates, fields, or values; state what is missing and ask for clarification. "
    "Normally return only SELECT or WITH queries, optionally inside one ```sql fenced block, "
    "without explanation. Do not use comments, semicolons, DDL/DML, PRAGMA/SET/CALL, extensions, "
    "external files, or network functions. The only exception to SQL-only output: if required "
    "information is genuinely missing from the schema, return one concise Chinese clarification "
    "starting with '需要澄清：' instead of a false query."
)

PROFILE_TEXT_COLUMNS = frozenset({"人员画像", "客户基础画像"})
EXPLICIT_TEXT_SEARCH = re.compile(
    r"(?:"
    r"包含|含有|包含有|关键词|关键字|搜索|检索|模糊匹配|子串|文本搜索|"
    r"匹配|提到|提及|出现|写着|写有|带有|标有|标注|"
    r"(?<![A-Za-z])i?like(?![A-Za-z])|contains|"
    r"(?:画像|文本)[^。？！?!\n]{0,20}(?:中|里)[^。？！?!\n]{0,6}[“\"‘'「]"
    r")",
    re.IGNORECASE,
)
SQL_TOKEN = re.compile(
    r"""
    (?P<space>\s+)
    | (?P<comment>--[^\n]*|/\*.*?\*/)
    | (?P<string>'(?:[^']|'')*')
    | (?P<quoted>"(?:[^"]|"")*"|`(?:[^`]|``)*`)
    | (?P<number>\d+(?:\.\d+)?)
    | (?P<word>[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_$\u4e00-\u9fff]*)
    | (?P<op><=|>=|<>|!=|\|\||::|[(),.*+\-/=<>])
    | (?P<other>.)
    """,
    re.DOTALL | re.VERBOSE,
)
SQL_OPERAND_BOUNDARY = frozenset(
    {
        "AND",
        "OR",
        "WHERE",
        "ON",
        "HAVING",
        "WHEN",
        "THEN",
        "ELSE",
        "SELECT",
        "FROM",
        "JOIN",
        "LEFT",
        "RIGHT",
        "INNER",
        "OUTER",
        "FULL",
        "CROSS",
        "GROUP",
        "ORDER",
        "BY",
        "LIMIT",
        "OFFSET",
        "UNION",
        "AS",
        "CASE",
        "END",
        "BETWEEN",
        "IN",
        "IS",
        "NULL",
        "USING",
    }
)

PROVIDER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FENCE = re.compile(r"```(?:sql)?[ \t]*\r?\n?(.*?)```", re.IGNORECASE | re.DOTALL)
MAX_RESPONSE_BYTES = 512 * 1024
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 120
DISABLED_MESSAGE = (
    "自然语言生成 SQL 未启用：请创建 config/models.local.toml，"
    "或用 K1_MODELS_CONFIG 指向 iCloud 之外的私有配置文件。"
)


class Nl2SqlTransportError(Exception):
    """Sanitized transport failure. Never carries upstream bodies or secrets."""

    def __init__(self, kind: str, status_code: int | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ModelHttpRequest:
    url: str
    headers: dict[str, str]
    body: bytes
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class ModelHttpResponse:
    status_code: int
    body: bytes


Transport = Callable[[ModelHttpRequest], ModelHttpResponse]


@dataclass(frozen=True, slots=True)
class ModelProvider:
    id: str
    label: str
    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    api_key_env: str | None = None
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    kind: str | None = None

    @property
    def endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def resolve_key(self, environ: Mapping[str, str] | None = None) -> str | None:
        if self.api_key and self.api_key.strip():
            return self.api_key.strip()
        if self.api_key_env:
            value = (environ or os.environ).get(self.api_key_env)
            if value and value.strip():
                return value.strip()
        return None


class ModelsConfig:
    """Mutable model configuration shared by all AI services.

    ``load_models_config`` builds the file-backed baseline; the settings
    service updates this same object in place so NL-to-SQL, AI analysis and
    person reports pick up local UI overrides immediately without a restart.
    """

    __slots__ = ("_lock", "_providers", "_default_provider", "_error")

    def __init__(
        self,
        providers: tuple[ModelProvider, ...] = (),
        default_provider: str | None = None,
        error: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._providers = tuple(providers)
        self._default_provider = default_provider
        self._error = error

    @property
    def providers(self) -> tuple[ModelProvider, ...]:
        with self._lock:
            return self._providers

    @property
    def default_provider(self) -> str | None:
        with self._lock:
            return self._default_provider

    @property
    def error(self) -> str | None:
        with self._lock:
            return self._error

    def replace(
        self,
        *,
        providers: tuple[ModelProvider, ...],
        default_provider: str | None,
        error: str | None,
    ) -> None:
        with self._lock:
            self._providers = tuple(providers)
            self._default_provider = default_provider
            self._error = error

    def get(self, provider_id: str | None) -> ModelProvider | None:
        with self._lock:
            wanted = provider_id or self._default_provider
            if not wanted:
                return None
            for provider in self._providers:
                if provider.id == wanted:
                    return provider
        return None


class _NoRedirectHandler(urlrequest.HTTPRedirectHandler):
    def redirect_request(  # type: ignore[no-untyped-def]
        self, req, fp, code, msg, headers, newurl
    ):
        # Returning None makes urllib surface the 3xx as an HTTPError instead
        # of following it, so API keys are never sent to another host.
        return None


def urllib_transport(request: ModelHttpRequest) -> ModelHttpResponse:
    """Default non-streaming HTTP transport, with redirects disabled."""

    http_request = urlrequest.Request(
        request.url,
        data=request.body,
        headers=request.headers,
        method="POST",
    )
    opener = urlrequest.build_opener(_NoRedirectHandler)
    try:
        with opener.open(http_request, timeout=request.timeout_seconds) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise Nl2SqlTransportError("too_large")
            return ModelHttpResponse(status_code=response.status, body=body)
    except urlerror.HTTPError as exc:
        code = exc.code
        exc.close()
        return ModelHttpResponse(status_code=code, body=b"")
    except TimeoutError as exc:
        raise Nl2SqlTransportError("timeout") from exc
    except urlerror.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise Nl2SqlTransportError("timeout") from exc
        raise Nl2SqlTransportError("network") from exc
    except OSError as exc:
        raise Nl2SqlTransportError("network") from exc


def _normalize_base_url(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    value = raw.strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.query or parts.fragment:
        return None
    return value


def _positive_timeout(raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return DEFAULT_TIMEOUT_SECONDS
    value = int(raw)
    if value < 1:
        return 1
    return min(value, MAX_TIMEOUT_SECONDS)


def load_models_config(path: Path | str) -> ModelsConfig:
    """Load models.local.toml. A missing file simply disables the optional feature."""

    path = Path(path)
    if not path.is_file():
        return ModelsConfig()
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        logger.warning("模型配置无法读取 %s: %s", path, type(exc).__name__)
        return ModelsConfig(error="模型配置无法读取或解析，自然语言生成 SQL 已禁用。")

    if not isinstance(raw, dict):
        return ModelsConfig(error="模型配置格式无效，自然语言生成 SQL 已禁用。")
    providers_raw = raw.get("providers")
    if not isinstance(providers_raw, dict) or not providers_raw:
        return ModelsConfig(error="模型配置缺少 [providers.*]，自然语言生成 SQL 已禁用。")

    providers: list[ModelProvider] = []
    for raw_id, value in providers_raw.items():
        provider_id = str(raw_id).strip()
        if not PROVIDER_ID.match(provider_id):
            logger.warning("忽略模型配置中无效的提供方 ID")
            continue
        if not isinstance(value, dict):
            logger.warning("忽略模型配置中无效的提供方 %s", provider_id)
            continue
        base_url = _normalize_base_url(value.get("base_url"))
        model = value.get("model")
        if not base_url or not isinstance(model, str) or not model.strip():
            logger.warning("忽略缺少 base_url/model 的模型提供方 %s", provider_id)
            continue
        api_key = value.get("api_key")
        api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        api_key_env = value.get("api_key_env")
        api_key_env = (
            api_key_env.strip()
            if isinstance(api_key_env, str) and api_key_env.strip()
            else None
        )
        label = value.get("label")
        label = label.strip() if isinstance(label, str) and label.strip() else provider_id
        providers.append(
            ModelProvider(
                id=provider_id,
                label=label,
                base_url=base_url,
                model=model.strip(),
                api_key=api_key,
                api_key_env=api_key_env,
                timeout_seconds=_positive_timeout(value.get("timeout_seconds")),
            )
        )

    if not providers:
        return ModelsConfig(error="模型配置中没有可用的提供方，自然语言生成 SQL 已禁用。")

    requested_default = raw.get("default_provider")
    default_provider = (
        requested_default.strip()
        if isinstance(requested_default, str) and requested_default.strip()
        else None
    )
    if default_provider is None:
        default_provider = providers[0].id
    elif all(provider.id != default_provider for provider in providers):
        logger.warning("默认模型提供方不存在，回退到 %s", providers[0].id)
        default_provider = providers[0].id

    logger.info(
        "模型配置已载入 %d 个提供方，默认 %s", len(providers), default_provider
    )
    return ModelsConfig(
        providers=tuple(providers),
        default_provider=default_provider,
    )


def build_messages(datasets: list[DatasetMetadata], question: str) -> list[dict[str, str]]:
    """Build the exact payload sent upstream.

    Only the question and synthetic aliases with column names/DuckDB types are
    included. Dataset names, source file names, sheet names, row counts and row
    contents are deliberately excluded.
    """

    schema_lines: list[str] = []
    for index, dataset in enumerate(datasets):
        schema_lines.append(f"dataset_{index}:")
        for column in dataset.columns:
            schema_lines.append(
                f"  {quote_identifier(column.name)} {column.type.duckdb_type}"
            )
    user_message = (
        "Question:\n"
        f"{question}\n\n"
        "Schema (synthetic table aliases; column names and types only):\n"
        + "\n".join(schema_lines)
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]


def extract_sql(content: str) -> str:
    text = content.lstrip("\ufeff").strip()
    match = FENCE.search(text)
    if match:
        text = match.group(1).strip()
    elif "```" in text:
        text = text.replace("```sql", "").replace("```", "").strip()
    if text.lower().startswith("sql:"):
        text = text[4:].strip()
    return text.strip()


def _sql_identifier_value(kind: str, value: str) -> str:
    if kind == "quoted":
        quote = value[0]
        return value[1:-1].replace(quote * 2, quote)
    return value


def _profile_text_predicates(sql: str) -> set[str]:
    """Find LIKE/ILIKE/contains predicates applied to profile text columns."""

    tokens = [
        (match.lastgroup, match.group())
        for match in SQL_TOKEN.finditer(sql)
        if match.lastgroup not in {"space", "comment"}
    ]
    matched: set[str] = set()
    for index, (kind, value) in enumerate(tokens):
        if kind == "word" and value.upper() in {"LIKE", "ILIKE"}:
            cursor = index - 1
            depth = 0
            while cursor >= 0:
                previous_kind, previous_value = tokens[cursor]
                if previous_kind == "op" and previous_value == ")":
                    depth += 1
                elif previous_kind == "op" and previous_value == "(":
                    if depth == 0:
                        break
                    depth -= 1
                if depth == 0:
                    if previous_kind == "op" and previous_value in {",", ";"}:
                        break
                    if (
                        previous_kind == "word"
                        and previous_value.upper() in SQL_OPERAND_BOUNDARY
                    ):
                        break
                if previous_kind in {"word", "quoted"}:
                    identifier = _sql_identifier_value(previous_kind, previous_value)
                    if identifier in PROFILE_TEXT_COLUMNS:
                        matched.add(identifier)
                cursor -= 1

        if kind != "word" or value.lower() != "contains":
            continue
        if index + 1 >= len(tokens) or tokens[index + 1] != ("op", "("):
            continue
        cursor = index + 2
        depth = 0
        while cursor < len(tokens):
            arg_kind, arg_value = tokens[cursor]
            if arg_kind == "op" and arg_value == "(":
                depth += 1
            elif arg_kind == "op" and arg_value == ")":
                if depth == 0:
                    break
                depth -= 1
            elif arg_kind == "op" and arg_value == "," and depth == 0:
                break
            if arg_kind in {"word", "quoted"}:
                identifier = _sql_identifier_value(arg_kind, arg_value)
                if identifier in PROFILE_TEXT_COLUMNS:
                    matched.add(identifier)
            cursor += 1
    return matched


def _guard_profile_text_predicates(sql: str, question: str) -> None:
    matched = _profile_text_predicates(sql)
    if not matched or EXPLICIT_TEXT_SEARCH.search(question):
        return
    names = "、".join(f"“{name}”" for name in sorted(matched))
    raise bad_request(
        f"生成的 SQL 对{names}使用了文本匹配来推断人群归属，但问题没有明确要求按文本关键词搜索。"
        "请确认同时选择名单数据集与画像数据集（例如客户名单 + 客户基础画像），"
        "以名单为主表 LEFT JOIN 画像并按客户键去重、保留全部名单成员，"
        "并明确统计口径（去重键、分母与统计范围）后重试；"
        "如确实要按画像文本关键词查找，请在问题中明确说明关键词或文本搜索条件。"
    )


def _interrupt_connection(connection: duckdb.DuckDBPyConnection) -> None:
    try:
        connection.interrupt()
    except Exception:
        logger.debug("中断 SQL 结构校验失败", exc_info=True)


def _check_sql_binding(
    sql: str,
    datasets: list[DatasetMetadata],
    timeout_seconds: int,
) -> None:
    """Bind generated SQL with EXPLAIN against empty synthetic schema tables only."""

    connection = duckdb.connect()
    timer: threading.Timer | None = None
    try:
        connection.execute("SET threads=2")
        connection.execute("SET allowed_directories = []")
        connection.execute("SET enable_external_access = false")
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        connection.execute("SET allow_community_extensions = false")
        connection.execute("SET allow_unsigned_extensions = false")
        for index, dataset in enumerate(datasets):
            definitions = [
                f"{quote_identifier(column.name)} {column.type.duckdb_type}"
                for column in dataset.columns
            ]
            if not definitions:
                definitions = [f"{quote_identifier('__k1_no_columns__')} BOOLEAN"]
            connection.execute(
                f"CREATE TABLE dataset_{index} ({', '.join(definitions)})"
            )
        connection.execute("SET lock_configuration = true")
        timer = threading.Timer(
            max(1, timeout_seconds),
            _interrupt_connection,
            args=(connection,),
        )
        timer.daemon = True
        timer.start()
        connection.execute(f"EXPLAIN {sql}").fetchall()
    except duckdb.InterruptException as exc:
        raise bad_request("生成的 SQL 结构校验超时，请简化查询后重试") from exc
    except duckdb.Error as exc:
        if "interrupt" in str(exc).lower():
            raise bad_request("生成的 SQL 结构校验超时，请简化查询后重试") from exc
        logger.info("生成的 SQL 结构校验失败：%s", type(exc).__name__)
        raise bad_request(
            "生成的 SQL 引用了不存在的字段或表别名，未通过 DuckDB 结构校验："
            "请仅使用已选数据集的 dataset_0..dataset_N 别名及 schema 中列出的字段名，"
            "并确认语法正确后重试。"
        ) from exc
    finally:
        if timer is not None:
            timer.cancel()
        try:
            connection.close()
        except Exception:
            logger.debug("关闭 SQL 结构校验连接失败", exc_info=True)


class Nl2SqlService:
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

    # ------------------------------------------------------------------ state
    def status(self) -> Nl2SqlConfigResponse:
        providers = [
            Nl2SqlProvider(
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
        return Nl2SqlConfigResponse(
            enabled=bool(available),
            default_provider=default_provider,
            providers=providers,
            message=message,
        )

    # ----------------------------------------------------------------- inputs
    def _datasets(self, request: Nl2SqlRequest) -> list[DatasetMetadata]:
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
                    raise ApiException(404, f"数据集不存在: {dataset_id}")
            datasets.append(metadata)
        return datasets

    def _target(self, request: Nl2SqlRequest) -> tuple[ModelProvider, str]:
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

    # ------------------------------------------------------------------ calls
    def preview(self, request: Nl2SqlRequest) -> Nl2SqlPreviewResponse:
        provider, _key = self._target(request)
        datasets = self._datasets(request)
        messages = build_messages(datasets, request.question)
        return Nl2SqlPreviewResponse(
            provider=Nl2SqlProvider(
                id=provider.id,
                label=provider.label,
                model=provider.model,
                available=True,
            ),
            messages=[
                Nl2SqlMessage(role=message["role"], content=message["content"])
                for message in messages
            ],
        )

    def generate(self, request: Nl2SqlRequest) -> Nl2SqlGenerateResponse:
        provider, key = self._target(request)
        datasets = self._datasets(request)
        messages = build_messages(datasets, request.question)
        content = self._complete(provider, key, messages)
        sql = extract_sql(content)
        if not sql:
            raise ApiException(502, "模型没有返回可用的 SQL")
        if sql.lstrip().startswith("需要澄清"):
            raise bad_request(sql.lstrip()[:500])
        try:
            validated = validate_sql(sql, self.settings.max_sql_length)
        except ApiException as exc:
            raise bad_request(f"生成的 SQL 未通过只读校验：{exc.message}") from exc
        _guard_profile_text_predicates(validated, request.question)
        _check_sql_binding(
            validated,
            datasets,
            self.settings.query_timeout_seconds,
        )
        return Nl2SqlGenerateResponse(
            sql=validated,
            provider=provider.id,
            model=provider.model,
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
            timeout_seconds=float(provider.timeout_seconds),
        )
        try:
            response = self.transport(request)
        except Nl2SqlTransportError as exc:
            logger.warning(
                "模型请求失败 provider=%s kind=%s", provider.id, exc.kind
            )
            if exc.kind == "timeout":
                raise ApiException(504, "生成 SQL 超时，请稍后重试") from exc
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
            choices = parsed["choices"]
            content = choices[0]["message"]["content"]
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
            raise ApiException(502, "模型服务返回格式异常") from None
        if not isinstance(content, str) or not content.strip():
            raise ApiException(502, "模型没有返回可用的 SQL")
        return content
