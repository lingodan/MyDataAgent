from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from k1data.config import REPO_ROOT, Settings
from k1data.main import create_app
from k1data.nl2sql import (
    ModelHttpRequest,
    ModelHttpResponse,
    Nl2SqlTransportError,
    load_models_config,
)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class FakeTransport:
    def __init__(self, response: ModelHttpResponse | Exception) -> None:
        self.response = response
        self.requests: list[ModelHttpRequest] = []

    def __call__(self, request: ModelHttpRequest) -> ModelHttpResponse:
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def completion(content: str) -> ModelHttpResponse:
    return ModelHttpResponse(
        status_code=200,
        body=json.dumps(
            {
                "id": "mock",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": content}}
                ],
            }
        ).encode("utf-8"),
    )


def write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "models.local.toml"
    path.write_text(text, encoding="utf-8")
    return path


@contextmanager
def configured_client(
    settings: Settings, path: Path
) -> Iterator[TestClient]:
    app = create_app(settings.with_overrides(models_config_path=path))
    with TestClient(app) as client:
        yield client


def import_renewals(client: TestClient, fixture_files: dict[str, Path]) -> dict:
    with fixture_files["renewals"].open("rb") as handle:
        upload = client.post(
            "/api/uploads",
            files={"file": ("renewals.xlsx", handle, XLSX_MIME)},
        )
    assert upload.status_code == 200, upload.text
    upload_id = upload.json()["uploadId"]
    submitted = client.post(
        "/api/imports",
        json={
            "uploadId": upload_id,
            "sheetName": "续保明细",
            "datasetName": "合成续保明细",
            "columnTypes": {
                "保费金额": "decimal",
                "生效日期": "date",
                "折后保费": "decimal",
            },
        },
    )
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = client.get(f"/api/imports/{job_id}").json()
        if status["status"] in {"succeeded", "failed"}:
            assert status["status"] == "succeeded", status
            return status
        time.sleep(0.02)
    raise AssertionError("import timeout")


def import_synthetic_table(
    client: TestClient,
    tmp_path: Path,
    *,
    filename: str,
    sheet_name: str,
    dataset_name: str,
    headers: list[str],
    rows: list[list[object]],
) -> str:
    path = tmp_path / filename
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    worksheet.append(headers)
    for row in rows:
        worksheet.append(row)
    workbook.save(path)
    workbook.close()
    with path.open("rb") as handle:
        upload = client.post(
            "/api/uploads",
            files={"file": (filename, handle, XLSX_MIME)},
        )
    assert upload.status_code == 200, upload.text
    submitted = client.post(
        "/api/imports",
        json={
            "uploadId": upload.json()["uploadId"],
            "sheetName": sheet_name,
            "datasetName": dataset_name,
        },
    )
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = client.get(f"/api/imports/{job_id}").json()
        if status["status"] in {"succeeded", "failed"}:
            assert status["status"] == "succeeded", status
            return status["datasetId"]
        time.sleep(0.02)
    raise AssertionError("import timeout")


PROVIDERS_TOML = """
default_provider = "deepseek"

[providers.deepseek]
label = "DeepSeek"
base_url = "https://api.deepseek.com"
model = "deepseek-flash"
api_key_env = "K1_TEST_DEEPSEEK_KEY"
timeout_seconds = 7

[providers.minimax]
label = "MiniMax"
base_url = "https://api.minimax.io/v1"
model = "MiniMax-M3.1-Flash"
api_key = "sk-minimax-direct-secret"
timeout_seconds = 11
"""


def test_disabled_without_config_and_manual_sql_still_works(
    client: TestClient, fixture_files: dict[str, Path]
) -> None:
    status = import_renewals(client, fixture_files)
    config = client.get("/api/nl2sql/config")
    assert config.status_code == 200
    body = config.json()
    assert body["enabled"] is False
    assert body["providers"] == []
    assert "config/models.local.toml" in body["message"]

    generated = client.post(
        "/api/nl2sql/generate",
        json={
            "datasetIds": [status["datasetId"]],
            "question": "统计保单数",
            "provider": "deepseek",
        },
    )
    assert generated.status_code == 503
    assert "未启用" in generated.json()["message"]

    analysis_config = client.get("/api/analysis/config")
    assert analysis_config.status_code == 200
    assert analysis_config.json()["enabled"] is False
    analysis = client.post(
        "/api/analysis/generate",
        json={
            "datasetIds": [status["datasetId"]],
            "question": "统计保单数",
            "provider": "deepseek",
        },
    )
    assert analysis.status_code == 503
    assert "未启用" in analysis.json()["message"]

    manual = client.post(
        "/api/queries",
        json={
            "datasetIds": [status["datasetId"]],
            "sql": "SELECT COUNT(*) AS n FROM dataset_0",
        },
    )
    assert manual.status_code == 200, manual.text
    assert manual.json()["rows"] == [[5]]


def test_both_providers_use_compatible_endpoints_and_private_context(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
    caplog,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-deepseek-secret")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        config = client.get("/api/nl2sql/config").json()
        assert config["enabled"] is True
        assert config["defaultProvider"] == "deepseek"
        assert [item["id"] for item in config["providers"]] == ["deepseek", "minimax"]
        assert all(item["available"] for item in config["providers"])
        assert "sk-" not in json.dumps(config)

        preview = client.post(
            "/api/nl2sql/preview",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "按机构编码统计保单数和总保费",
                "provider": "deepseek",
            },
        )
        assert preview.status_code == 200, preview.text
        preview_body = preview.json()
        assert preview_body["provider"]["model"] == "deepseek-flash"
        preview_messages = preview_body["messages"]
        preview_text = json.dumps(preview_messages, ensure_ascii=False)
        user_content = preview_messages[1]["content"]
        assert "dataset_0" in preview_text
        assert '"机构编码" VARCHAR' in user_content
        assert '"保费金额" DECIMAL(38,8)' in user_content
        for private_value in (
            "合成续保明细",
            "renewals.xlsx",
            "续保明细",
            "A001",
            "P004",
            "0013800000001",
        ):
            assert private_value not in preview_text

        fake = FakeTransport(
            completion("```sql\nSELECT 机构编码, COUNT(*) AS 保单数 FROM dataset_0 GROUP BY 机构编码\n```")
        )
        client.app.state.nl2sql_service.transport = fake

        deepseek = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "按机构编码统计保单数",
                "provider": "deepseek",
            },
        )
        assert deepseek.status_code == 200, deepseek.text
        assert deepseek.json()["sql"] == (
            "SELECT 机构编码, COUNT(*) AS 保单数 FROM dataset_0 GROUP BY 机构编码"
        )
        assert fake.requests[-1].url == "https://api.deepseek.com/chat/completions"
        assert fake.requests[-1].timeout_seconds == 7
        assert fake.requests[-1].headers["Authorization"] == (
            "Bearer sk-test-deepseek-secret"
        )
        deepseek_body = json.loads(fake.requests[-1].body)
        assert deepseek_body["model"] == "deepseek-flash"
        assert deepseek_body["stream"] is False
        sent = json.dumps(deepseek_body, ensure_ascii=False)
        assert "按机构编码统计保单数" in sent
        assert "dataset_0" in sent
        assert "合成续保明细" not in sent
        assert "renewals.xlsx" not in sent
        assert "A001" not in sent

        minimax = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "按机构编码统计保单数",
                "provider": "minimax",
            },
        )
        assert minimax.status_code == 200, minimax.text
        assert fake.requests[-1].url == (
            "https://api.minimax.io/v1/chat/completions"
        )
        assert fake.requests[-1].timeout_seconds == 11
        assert fake.requests[-1].headers["Authorization"] == (
            "Bearer sk-minimax-direct-secret"
        )
        assert json.loads(fake.requests[-1].body)["model"] == "MiniMax-M3.1-Flash"

        assert "sk-test-deepseek-secret" not in caplog.text
        assert "sk-minimax-direct-secret" not in caplog.text


def test_generated_sql_is_sanitized_and_read_only_validated(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-validation")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        fake = FakeTransport(completion("DROP TABLE dataset_0"))
        client.app.state.nl2sql_service.transport = fake
        payload = {
            "datasetIds": [status["datasetId"]],
            "question": "删除数据",
            "provider": "deepseek",
        }
        rejected = client.post("/api/nl2sql/generate", json=payload)
        assert rejected.status_code == 400, rejected.text
        assert "只读校验" in rejected.json()["message"]
        assert "DROP TABLE" not in rejected.json()["message"]

        fake.response = completion("SELECT 1; SELECT 2")
        rejected_multi = client.post("/api/nl2sql/generate", json=payload)
        assert rejected_multi.status_code == 400
        assert "只读校验" in rejected_multi.json()["message"]

        fake.response = completion(
            "SELECT 机构编码 FROM dataset_0 ORDER BY 机构编码;\n"
        )
        accepted = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "列出机构编码",
                "provider": "deepseek",
            },
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["sql"] == (
            "SELECT 机构编码 FROM dataset_0 ORDER BY 机构编码"
        )


def test_upstream_failures_do_not_disclose_keys_or_raw_errors(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
    caplog,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-upstream")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        fake = FakeTransport(
            ModelHttpResponse(
                status_code=500,
                body=b'upstream raw body with sk-minimax-direct-secret',
            )
        )
        client.app.state.nl2sql_service.transport = fake
        payload = {
            "datasetIds": [status["datasetId"]],
            "question": "统计保单数",
            "provider": "minimax",
        }
        response = client.post("/api/nl2sql/generate", json=payload)
        assert response.status_code == 502
        response_text = response.text
        assert "sk-minimax-direct-secret" not in response_text
        assert "upstream raw body" not in response_text
        assert "模型服务返回错误" in response_text

        fake.response = RuntimeError("transport exploded with sk-minimax-direct-secret")
        crashed = client.post("/api/nl2sql/generate", json=payload)
        assert crashed.status_code == 502
        assert "sk-minimax-direct-secret" not in crashed.text
        assert "transport exploded" not in crashed.text

        fake.response = Nl2SqlTransportError("timeout")
        timed_out = client.post("/api/nl2sql/generate", json=payload)
        assert timed_out.status_code == 504
        assert "超时" in timed_out.json()["message"]

        fake.response = Nl2SqlTransportError("too_large")
        oversized = client.post("/api/nl2sql/generate", json=payload)
        assert oversized.status_code == 502
        assert "过大" in oversized.json()["message"]

        assert "sk-minimax-direct-secret" not in caplog.text
        assert "sk-test-upstream" not in caplog.text
        assert "transport exploded" not in caplog.text


def test_missing_key_disables_generation_and_unknown_provider_is_rejected(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("K1_TEST_DEEPSEEK_KEY", raising=False)
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        config = client.get("/api/nl2sql/config").json()
        assert config["enabled"] is True  # MiniMax has a direct key.
        by_id = {item["id"]: item for item in config["providers"]}
        assert by_id["deepseek"]["available"] is False
        assert by_id["minimax"]["available"] is True
        assert config["defaultProvider"] == "minimax"

        fake = FakeTransport(completion("SELECT 1 AS n"))
        client.app.state.nl2sql_service.transport = fake
        fallback = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "统计保单数",
            },
        )
        assert fallback.status_code == 200, fallback.text
        assert fake.requests[-1].url == (
            "https://api.minimax.io/v1/chat/completions"
        )

        unavailable = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "统计保单数",
                "provider": "deepseek",
            },
        )
        assert unavailable.status_code == 503
        assert "API Key" in unavailable.json()["message"]

        unknown = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "统计保单数",
                "provider": "missing",
            },
        )
        assert unknown.status_code == 400
        assert unknown.json()["message"] == "未知的模型提供方"


def test_example_config_declares_deepseek_and_minimax_without_keys() -> None:
    config = load_models_config(REPO_ROOT / "config" / "models.example.toml")
    assert config.error is None
    assert config.default_provider == "deepseek"
    by_id = {provider.id: provider for provider in config.providers}
    assert by_id["deepseek"].base_url == "https://api.deepseek.com"
    assert by_id["deepseek"].model == "deepseek-flash"
    assert by_id["minimax"].base_url == "https://api.minimax.io/v1"
    assert by_id["minimax"].model == "MiniMax-M3.1-Flash"
    assert all(provider.api_key is None for provider in config.providers)
    assert by_id["minimax"].endpoint == "https://api.minimax.io/v1/chat/completions"


def test_arbitrary_compatible_provider_is_supported(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_CUSTOM_KEY", "sk-test-custom")
    path = write_config(
        tmp_path,
        """
default_provider = "custom"

[providers.custom]
label = "Custom"
base_url = "https://llm.example.test/v1/"
model = "custom-model"
api_key_env = "K1_TEST_CUSTOM_KEY"
timeout_seconds = 3
""",
    )
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        config = client.get("/api/nl2sql/config").json()
        assert config["defaultProvider"] == "custom"
        assert config["providers"][0]["label"] == "Custom"

        fake = FakeTransport(completion("SELECT COUNT(*) AS n FROM dataset_0"))
        client.app.state.nl2sql_service.transport = fake
        generated = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [status["datasetId"]],
                "question": "统计行数",
            },
        )
        assert generated.status_code == 200, generated.text
        assert fake.requests[-1].url == (
            "https://llm.example.test/v1/chat/completions"
        )


def test_malformed_config_is_disabled_without_leaking_contents(
    settings: Settings,
    tmp_path: Path,
    caplog,
) -> None:
    path = write_config(
        tmp_path,
        'default_provider = "x"\n[providers.x]\napi_key = "sk-broken-secret"\n',
    )
    with configured_client(settings, path) as client:
        config = client.get("/api/nl2sql/config")
        assert config.status_code == 200
        body = config.json()
        assert body["enabled"] is False
        assert "sk-broken-secret" not in config.text
        assert "sk-broken-secret" not in caplog.text
        assert "api_key" not in json.dumps(body)


def test_ai_analysis_sends_real_aggregate_evidence_without_raw_values(
    settings: Settings,
    fixture_files: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-analysis")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        status = import_renewals(client, fixture_files)
        dataset_id = status["datasetId"]

        config = client.get("/api/analysis/config").json()
        assert config["enabled"] is True
        assert [item["id"] for item in config["providers"]] == [
            "deepseek",
            "minimax",
        ]

        payload = {
            "datasetIds": [dataset_id],
            "question": "保单数据的完整度和保费分布有什么特点？",
            "provider": "deepseek",
        }
        preview = client.post("/api/analysis/preview", json=payload)
        assert preview.status_code == 200, preview.text
        preview_body = preview.json()
        assert preview_body["provider"]["model"] == "deepseek-flash"
        preview_messages = preview_body["messages"]
        preview_text = json.dumps(preview_messages, ensure_ascii=False)
        user_content = preview_messages[1]["content"]
        assert "rowCount" in user_content
        assert '"column": "保费金额"' in user_content
        assert '"distinctCount": 5' in user_content
        assert '"completeness": 0.8' in user_content
        assert '"minDate": "2024-01-15"' in user_content
        assert '"maxDate": "2024-05-06"' in user_content
        assert "服务器端本地计算" in user_content or "本地计算的聚合统计证据" in user_content

        private_values = [
            dataset_id,
            "合成续保明细",
            "renewals.xlsx",
            "续保明细",
            "A001",
            "A002",
            "A003",
            "P001",
            "P005",
            "张三",
            "李四",
            "王五",
            "赵六",
            "钱七",
            "0013800000001",
            "0013800000005",
            "华东一部",
            "华南二部",
            "华北三部",
            "华东",
            "华南",
            "华北",
        ]
        for value in private_values:
            assert value not in preview_text

        fake = FakeTransport(
            completion(
                "根据本地聚合统计，续保明细共 5 行；累计保费合计 4790.85。"
                "这是文字叙述，不属于 MVP 证据，需要人工核验。"
            )
        )
        client.app.state.analysis_service.transport = fake
        generated = client.post("/api/analysis/generate", json=payload)
        assert generated.status_code == 200, generated.text
        body = generated.json()
        assert body["provider"] == "deepseek"
        assert body["model"] == "deepseek-flash"
        assert "不属于 MVP 证据" in body["analysis"]
        assert "sql" not in body
        assert body["limitations"]
        assert any("不属于 MVP 证据" in item for item in body["limitations"])

        dataset_evidence = body["evidence"]["datasets"][0]
        assert dataset_evidence["dataset"] == "dataset_0"
        assert dataset_evidence["rowCount"] == 5
        columns = {item["column"]: item for item in dataset_evidence["columns"]}

        premium = columns["保费金额"]
        assert premium["type"] == "decimal"
        assert premium["nonNullCount"] == 5
        assert premium["nullCount"] == 0
        assert premium["completeness"] == 1.0
        assert premium["distinctCount"] == 5
        assert premium["min"] == "300.1"
        assert premium["max"] == "1500.25"
        assert premium["average"] == "958.17"
        assert premium["total"] == "4790.85"

        phone = columns["手机号"]
        assert phone["nonNullCount"] == 4
        assert phone["nullCount"] == 1
        assert phone["completeness"] == 0.8
        assert phone["distinctCount"] == 4
        assert phone["min"] is None and phone["max"] is None
        assert phone["minDate"] is None and phone["maxDate"] is None

        effective_date = columns["生效日期"]
        assert effective_date["minDate"] == "2024-01-15"
        assert effective_date["maxDate"] == "2024-05-06"

        assert columns["机构编码"]["distinctCount"] == 3
        assert columns["续保标志"]["distinctCount"] == 2
        assert columns["客户姓名"]["distinctCount"] == 5

        assert len(fake.requests) == 1
        upstream_request = fake.requests[0]
        assert upstream_request.url == "https://api.deepseek.com/chat/completions"
        assert upstream_request.headers["Authorization"] == (
            "Bearer sk-test-analysis"
        )
        upstream_body = json.loads(upstream_request.body)
        assert upstream_body["stream"] is False
        assert upstream_body["model"] == "deepseek-flash"
        assert upstream_body["messages"] == preview_messages
        upstream_text = json.dumps(upstream_body, ensure_ascii=False)
        for value in private_values:
            assert value not in upstream_text
        upstream_content = upstream_body["messages"][1]["content"]
        assert '"distinctCount": 3' in upstream_content
        assert '"completeness": 0.8' in upstream_content

        minimax = client.post(
            "/api/analysis/generate",
            json={**payload, "provider": "minimax"},
        )
        assert minimax.status_code == 200, minimax.text
        assert fake.requests[-1].url == "https://api.minimax.io/v1/chat/completions"
        assert fake.requests[-1].headers["Authorization"] == (
            "Bearer sk-minimax-direct-secret"
        )


def test_prompt_grounds_generic_cohorts_table_roles_and_left_join(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-grounding-prompt")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        dataset_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort.xlsx",
            sheet_name="客户",
            dataset_name="合成客户基础画像",
            headers=["客户编号", "客户姓名", "客户基础画像", "人员画像"],
            rows=[
                ["C001", "合成客户甲", "普通", "普通"],
                ["C002", "合成客户乙", "普通", "普通"],
            ],
        )
        preview = client.post(
            "/api/nl2sql/preview",
            json={
                "datasetIds": [dataset_id],
                "question": "查询所有拓宽未续保客户的基础信息",
                "provider": "deepseek",
            },
        )
        assert preview.status_code == 200, preview.text
        messages = preview.json()["messages"]
        system_prompt = messages[0]["content"]
        for expected in (
            "represents a set of records",
            "Do not invent LIKE, ILIKE, contains",
            "explicit text search",
            "Honor explicit user table roles",
            "LEFT JOIN",
            "deduplicate",
            "统计口径",
            "需要澄清",
        ):
            assert expected in system_prompt
        preview_text = json.dumps(messages, ensure_ascii=False)
        for private_value in ("合成客户基础画像", "cohort.xlsx", "C001", "合成客户甲"):
            assert private_value not in preview_text


def test_implicit_cohort_profile_text_predicates_are_rejected_with_guidance(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-grounding-guard")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        dataset_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort_guard.xlsx",
            sheet_name="客户",
            dataset_name="合成客户画像",
            headers=["客户编号", "客户基础画像", "人员画像"],
            rows=[
                ["C001", "普通", "普通"],
                ["C002", "普通", "普通"],
            ],
        )
        fake = FakeTransport(completion(""))
        client.app.state.nl2sql_service.transport = fake
        payload = {
            "datasetIds": [dataset_id],
            "question": "查询所有拓宽未续保客户的基础信息",
            "provider": "deepseek",
        }
        for generated_sql in (
            "SELECT 客户编号 FROM dataset_0 WHERE 客户基础画像 LIKE '%拓宽未续保%'",
            "SELECT 客户编号 FROM dataset_0 WHERE 人员画像 ILIKE '%未续保%'",
            "SELECT 客户编号 FROM dataset_0 WHERE contains(客户基础画像, '拓宽未续保')",
        ):
            fake.response = completion(generated_sql)
            rejected = client.post("/api/nl2sql/generate", json=payload)
            assert rejected.status_code == 400, rejected.text
            body = rejected.json()
            assert "sql" not in body
            message = body["message"]
            assert "名单" in message
            assert "画像" in message
            assert "统计口径" in message
            assert "LEFT JOIN" in message

        fake.response = completion(
            "需要澄清：请同时选择名单数据集和画像数据集，并说明统计口径。"
        )
        clarified = client.post("/api/nl2sql/generate", json=payload)
        assert clarified.status_code == 400, clarified.text
        assert clarified.json()["message"].startswith("需要澄清：")


def test_explicit_text_search_and_unrelated_like_remain_allowed(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-grounding-explicit")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        dataset_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort_explicit.xlsx",
            sheet_name="客户",
            dataset_name="合成客户画像",
            headers=["客户编号", "机构编码", "客户基础画像", "人员画像"],
            rows=[
                ["C001", "A001", "普通", "普通"],
                ["C002", "A002", "普通", "普通"],
            ],
        )
        fake = FakeTransport(completion(""))
        client.app.state.nl2sql_service.transport = fake

        fake.response = completion(
            "SELECT 客户编号 FROM dataset_0 WHERE 客户基础画像 LIKE '%拓宽未续保%'"
        )
        explicit = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [dataset_id],
                "question": "查询客户基础画像中包含“拓宽未续保”的客户编号",
                "provider": "deepseek",
            },
        )
        assert explicit.status_code == 200, explicit.text
        assert "LIKE" in explicit.json()["sql"]

        fake.response = completion(
            "SELECT 客户编号 FROM dataset_0 WHERE 人员画像 ILIKE '%续保%'"
        )
        keyword = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [dataset_id],
                "question": "在人员画像中搜索关键词“续保”",
                "provider": "deepseek",
            },
        )
        assert keyword.status_code == 200, keyword.text

        fake.response = completion(
            "SELECT 客户编号, 客户基础画像 FROM dataset_0 WHERE 机构编码 LIKE 'A%'"
        )
        unrelated = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [dataset_id],
                "question": "查询客户的基础信息",
                "provider": "deepseek",
            },
        )
        assert unrelated.status_code == 200, unrelated.text


def test_valid_left_join_dedup_passes_binding_check(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-grounding-join")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        list_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort_list.xlsx",
            sheet_name="名单",
            dataset_name="合成客户名单",
            headers=["客户编号", "客户姓名"],
            rows=[["C001", "合成客户甲"], ["C002", "合成客户乙"]],
        )
        profile_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort_profile.xlsx",
            sheet_name="画像",
            dataset_name="合成客户基础画像",
            headers=["客户编号", "客户基础画像"],
            rows=[["C001", "普通"], ["C002", "普通"]],
        )
        fake = FakeTransport(
            completion(
                "SELECT DISTINCT l.客户编号, l.客户姓名, p.客户基础画像 "
                "FROM dataset_0 AS l LEFT JOIN dataset_1 AS p "
                "ON l.客户编号 = p.客户编号"
            )
        )
        client.app.state.nl2sql_service.transport = fake
        valid = client.post(
            "/api/nl2sql/generate",
            json={
                "datasetIds": [list_id, profile_id],
                "question": "以名单 dataset_0 为准 LEFT JOIN 画像 dataset_1，保留所有名单成员并去重",
                "provider": "deepseek",
            },
        )
        assert valid.status_code == 200, valid.text
        assert "LEFT JOIN" in valid.json()["sql"]


def test_binding_check_rejects_invented_field_and_missing_alias(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-grounding-binding")
    path = write_config(tmp_path, PROVIDERS_TOML)
    with configured_client(settings, path) as client:
        dataset_id = import_synthetic_table(
            client,
            tmp_path,
            filename="cohort_binding.xlsx",
            sheet_name="客户",
            dataset_name="合成客户基础信息",
            headers=["客户编号", "客户基础画像"],
            rows=[["C001", "普通"]],
        )
        fake = FakeTransport(completion(""))
        client.app.state.nl2sql_service.transport = fake
        payload = {
            "datasetIds": [dataset_id],
            "question": "查询客户编号和画像",
            "provider": "deepseek",
        }
        for generated_sql in (
            "SELECT 不存在字段 FROM dataset_0",
            "SELECT 客户编号 FROM dataset_9",
        ):
            fake.response = completion(generated_sql)
            rejected = client.post("/api/nl2sql/generate", json=payload)
            assert rejected.status_code == 400, rejected.text
            body = rejected.json()
            assert "sql" not in body
            message = body["message"]
            assert "字段" in message
            assert "表别名" in message
            assert "dataset_0..dataset_N" in message

