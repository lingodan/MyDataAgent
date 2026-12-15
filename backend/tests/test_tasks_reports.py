from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from k1data.config import Settings
from k1data.main import create_app
from k1data.models import ColumnSpec, DatasetMetadata
from k1data.nl2sql import ModelHttpRequest, ModelHttpResponse
from k1data.store import DatasetStore
from k1data.timeutil import utc_now_iso

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

PROVIDERS_TOML = """
default_provider = "mock"

[providers.mock]
label = "Mock"
base_url = "https://llm.example.test/v1"
model = "mock-model"
api_key = "sk-test-report-secret"
timeout_seconds = 5
"""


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
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": content}}
                ]
            }
        ).encode("utf-8"),
    )


def write_config(tmp_path: Path) -> Path:
    path = tmp_path / "models.local.toml"
    path.write_text(PROVIDERS_TOML, encoding="utf-8")
    return path


@contextmanager
def configured_client(settings: Settings, path: Path) -> Iterator[TestClient]:
    app = create_app(settings.with_overrides(models_config_path=path))
    with TestClient(app) as client:
        yield client


def upload_xlsx(client: TestClient, path: Path, name: str = "synthetic.xlsx") -> dict:
    with path.open("rb") as handle:
        response = client.post(
            "/api/uploads", files={"file": (name, handle, XLSX_MIME)}
        )
    assert response.status_code == 200, response.text
    return response.json()


def start_import(
    client: TestClient,
    upload_id: str,
    sheet_name: str,
    dataset_name: str,
    column_types: dict[str, str] | None = None,
    task_id: str | None = None,
) -> dict:
    payload = {
        "uploadId": upload_id,
        "sheetName": sheet_name,
        "datasetName": dataset_name,
        "columnTypes": column_types or {},
    }
    if task_id is not None:
        payload["taskId"] = task_id
    submitted = client.post("/api/imports", json=payload)
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = client.get(f"/api/imports/{job_id}").json()
        if status["status"] in {"succeeded", "failed"}:
            return status
        time.sleep(0.02)
    raise AssertionError("import timeout")


def import_workbook(
    client: TestClient,
    path: Path,
    sheet_name: str,
    dataset_name: str,
    task_id: str | None = None,
) -> dict:
    upload = upload_xlsx(client, path)
    status = start_import(
        client, upload["uploadId"], sheet_name, dataset_name, task_id=task_id
    )
    assert status["status"] == "succeeded", status
    return status


def write_people_workbook(path: Path) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "人员记录"
    sheet.append(["人员编号", "姓名", "备注", "渠道"])
    rows = [
        ["P1", "张三", "解绑咨询", "线上"],
        ["P1", "张三", "续保流程咨询", "线上"],
        ["P2", "李四", "咨询解绑流程", "线下"],
        ["P2", "李四", "无信号", "线下"],
        ["P3", "王五", "续保流程", "线上"],
        ["P4", "赵六", None, "线上"],
        [None, "匿名", "解绑", "线上"],
    ]
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()
    return path


def write_people_dataset(
    client: TestClient,
    path: Path,
    task_id: str | None = None,
    name: str = "合成人员表",
) -> dict:
    return import_workbook(client, path, "人员记录", name, task_id=task_id)


def create_strategy(client: TestClient, name: str = "人员特征策略") -> dict:
    response = client.post(
        "/api/analysis/strategies",
        json={
            "name": name,
            "groups": [
                {"name": "解绑", "keywords": ["解绑"]},
                {"name": "续保流程", "keywords": ["续保流程"]},
                {"name": "咨询", "keywords": ["咨询"]},
            ],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------ tasks


def test_legacy_dataset_without_task_id_is_public(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    store = DatasetStore(settings)
    store.initialize()
    dataset_id = "11111111-1111-4111-8111-111111111111"
    now = utc_now_iso()
    metadata = DatasetMetadata(
        id=dataset_id,
        name="旧版数据集",
        source_file_name="legacy.xlsx",
        sheet_name="Sheet1",
        row_count=0,
        imported_at=now,
        columns=[ColumnSpec(name="a", type="text")],
    )
    staging = store.create_staging(dataset_id)
    (staging / "data.parquet").write_bytes(b"PAR1")
    store.publish(staging, metadata)
    # Simulate an old metadata.json written before taskId existed.
    metadata_path = settings.datasets_root / dataset_id / "metadata.json"
    raw = json.loads(metadata_path.read_text(encoding="utf-8"))
    raw.pop("taskId", None)
    metadata_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    app = create_app(settings)
    with TestClient(app) as client:
        datasets = client.get("/api/datasets").json()
        assert len(datasets) == 1
        assert datasets[0]["id"] == dataset_id
        assert datasets[0]["taskId"] is None
        public = client.get("/api/datasets", params={"scope": "public"}).json()
        assert [item["id"] for item in public] == [dataset_id]


def test_task_catalog_scoping_assignment_and_restart(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/tasks").json() == []
        created = client.post("/api/tasks", json={"name": "续保专项"})
        assert created.status_code == 200, created.text
        task = created.json()
        assert task["name"] == "续保专项"
        assert task["createdAt"].endswith("Z")
        duplicate = client.post("/api/tasks", json={"name": " 续保专项 "})
        assert duplicate.status_code == 409
        blank = client.post("/api/tasks", json={"name": "  "})
        assert blank.status_code == 400

        second = client.post("/api/tasks", json={"name": "另一任务"}).json()
        public_status = import_workbook(
            client, fixture_files["institutions"], "机构", "公共机构"
        )
        task_status = import_workbook(
            client,
            fixture_files["renewals"],
            "续保明细",
            "任务续保",
            task_id=task["id"],
        )
        other_status = import_workbook(
            client,
            fixture_files["institutions"],
            "机构",
            "另一任务机构",
            task_id=second["id"],
        )

        scoped = client.get("/api/datasets", params={"taskId": task["id"]}).json()
        assert {item["name"] for item in scoped} == {"公共机构", "任务续保"}
        by_name = {item["name"]: item for item in scoped}
        assert by_name["公共机构"]["taskId"] is None
        assert by_name["任务续保"]["taskId"] == task["id"]

        public_only = client.get("/api/datasets", params={"scope": "public"}).json()
        assert {item["name"] for item in public_only} == {"公共机构"}
        unknown_task = client.get(
            "/api/datasets", params={"taskId": "missing"}
        )
        assert unknown_task.status_code == 400

        # Query scoping: the active task can see public + its own data only.
        task_query = client.post(
            "/api/queries",
            json={
                "datasetIds": [task_status["datasetId"]],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
                "taskId": task["id"],
            },
        )
        assert task_query.status_code == 200, task_query.text
        assert task_query.json()["rows"] == [[5]]
        cross_task = client.post(
            "/api/queries",
            json={
                "datasetIds": [other_status["datasetId"]],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
                "taskId": task["id"],
            },
        )
        assert cross_task.status_code == 404

        # Reassign an existing dataset into the task, then back to public.
        assigned = client.patch(
            f"/api/datasets/{public_status['datasetId']}/task",
            json={"taskId": task["id"]},
        )
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["taskId"] == task["id"]
        assert {
            item["name"]
            for item in client.get("/api/datasets", params={"scope": "public"}).json()
        } == set()
        moved_public = client.patch(
            f"/api/datasets/{public_status['datasetId']}",
            json={"taskId": None},
        )
        assert moved_public.status_code == 200
        assert moved_public.json()["taskId"] is None
        bad_assign = client.patch(
            f"/api/datasets/{public_status['datasetId']}/task",
            json={"taskId": "missing"},
        )
        assert bad_assign.status_code == 400

    with TestClient(create_app(settings)) as restarted:
        tasks = restarted.get("/api/tasks").json()
        assert [item["name"] for item in tasks] == ["续保专项", "另一任务"]
        scoped = restarted.get("/api/datasets", params={"taskId": task["id"]}).json()
        assert {item["name"] for item in scoped} == {"公共机构", "任务续保"}


# ---------------------------------------------------------------- paging


def test_server_paging_beyond_legacy_limit_and_legacy_compat(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    with TestClient(create_app(settings)) as client:
        status = import_workbook(
            client, fixture_files["renewals"], "续保明细", "续保"
        )
        dataset_id = status["datasetId"]
        sql = "SELECT i AS n FROM range(430) t(i) ORDER BY i"
        legacy = client.post(
            "/api/queries", json={"datasetIds": [dataset_id], "sql": sql}
        )
        assert legacy.status_code == 200, legacy.text
        legacy_body = legacy.json()
        assert len(legacy_body["rows"]) == 5
        assert legacy_body["truncated"] is True
        assert legacy_body["page"] is None

        page_one = client.post(
            "/api/queries",
            json={
                "datasetIds": [dataset_id],
                "sql": sql,
                "page": 1,
                "pageSize": 250,
            },
        )
        assert page_one.status_code == 200, page_one.text
        body_one = page_one.json()
        assert body_one["page"] == 1
        assert body_one["pageSize"] == 250
        assert len(body_one["rows"]) == 250
        assert body_one["rows"][0] == [0]
        assert body_one["rows"][-1] == [249]
        assert body_one["hasNext"] is True
        assert body_one["hasPrevious"] is False

        page_two = client.post(
            "/api/queries",
            json={
                "datasetIds": [dataset_id],
                "sql": sql,
                "page": 2,
                "pageSize": 250,
            },
        )
        assert page_two.status_code == 200, page_two.text
        body_two = page_two.json()
        assert len(body_two["rows"]) == 180
        assert body_two["rows"][0] == [250]
        assert body_two["rows"][-1] == [429]
        assert body_two["hasNext"] is False
        assert body_two["hasPrevious"] is True

        huge = client.post(
            "/api/queries",
            json={
                "datasetIds": [dataset_id],
                "sql": sql,
                "page": 1,
                "pageSize": 5000,
            },
        )
        assert huge.status_code == 400
        assert "每页最多" in huge.json()["message"]
        bad_page = client.post(
            "/api/queries",
            json={
                "datasetIds": [dataset_id],
                "sql": sql,
                "page": 0,
                "pageSize": 10,
            },
        )
        assert bad_page.status_code == 400


# ------------------------------------------------------------ save result


def test_save_full_query_result_to_new_parquet_dataset(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    with TestClient(create_app(settings)) as client:
        task = client.post("/api/tasks", json={"name": "保存任务"}).json()
        status = import_workbook(
            client, fixture_files["renewals"], "续保明细", "续保", task_id=task["id"]
        )
        sql = (
            "SELECT i AS n, 1000 + i AS amount, DATE '2024-01-01' AS day "
            "FROM range(25) t(i) ORDER BY i"
        )
        saved = client.post(
            "/api/queries/save",
            json={
                "datasetIds": [status["datasetId"]],
                "sql": sql,
                "name": "完整查询结果",
                "taskId": task["id"],
            },
        )
        assert saved.status_code == 200, saved.text
        metadata = saved.json()
        assert metadata["name"] == "完整查询结果"
        assert metadata["taskId"] == task["id"]
        assert metadata["rowCount"] == 25
        assert metadata["sourceFileName"] == "SQL 查询结果"
        assert [item["name"] for item in metadata["columns"]] == ["n", "amount", "day"]
        assert [item["type"] for item in metadata["columns"]] == [
            "integer",
            "integer",
            "date",
        ]

        # The saved dataset holds all 25 rows even though preview/legacy limit is 3/5.
        detail = client.get(f"/api/datasets/{metadata['id']}").json()
        assert detail["preview"]["truncated"] is True
        assert len(detail["preview"]["rows"]) == 3
        counted = client.post(
            "/api/queries",
            json={
                "datasetIds": [metadata["id"]],
                "sql": "SELECT COUNT(*) AS n, MIN(n) AS lo, MAX(n) AS hi FROM dataset_0",
            },
        )
        assert counted.status_code == 200, counted.text
        assert counted.json()["rows"] == [[25, 0, 24]]

        # Saved datasets appear in the selected task scope.
        scoped = client.get("/api/datasets", params={"taskId": task["id"]}).json()
        assert {item["name"] for item in scoped} == {"续保", "完整查询结果"}

        rejected = client.post(
            "/api/queries/save",
            json={
                "datasetIds": [status["datasetId"]],
                "sql": "DROP TABLE dataset_0",
                "name": "非法",
                "taskId": task["id"],
            },
        )
        assert rejected.status_code == 400
        filenames = [
            item["name"] for item in client.get("/api/datasets").json()
        ]
        assert "非法" not in filenames

        # Saving into public cannot read a task-scoped source dataset.
        cross_scope = client.post(
            "/api/queries/save",
            json={
                "datasetIds": [status["datasetId"]],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
                "name": "跨范围",
            },
        )
        assert cross_scope.status_code == 404

        # Saved result is directly usable as a report dataset.
        public = import_workbook(
            client, fixture_files["institutions"], "机构", "机构"
        )
        report = client.post(
            "/api/analysis/report/local",
            json={
                "datasetId": public["datasetId"],
                "textFields": ["机构编码"],
                "taskId": None,
                "strategy": {
                    "name": "机构策略",
                    "groups": [{"name": "A 类", "keywords": ["A001"]}],
                },
            },
        )
        assert report.status_code == 200, report.text


# ----------------------------------------------------- report and signals


def test_local_report_dedup_signals_shares_and_missing(
    client: TestClient, tmp_path: Path
) -> None:
    workbook = write_people_workbook(tmp_path / "people.xlsx")
    dataset = write_people_dataset(client, workbook)
    strategy = create_strategy(client)
    assert [item["name"] for item in client.get("/api/analysis/strategies").json()] == [
        "人员特征策略"
    ]

    payload = {
        "datasetId": dataset["datasetId"],
        "personKey": "人员编号",
        "textFields": ["备注"],
        "strategyId": strategy["id"],
        "question": "哪些人员表现出解绑或续保流程相关信号？",
    }
    # Local report works without any model configuration or keys.
    response = client.post("/api/analysis/report/local", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    evidence = body["evidence"]
    assert evidence["dataset"] == "dataset_0"
    assert evidence["strategyName"] == "人员特征策略"
    assert evidence["rowCount"] == 7
    assert evidence["denominator"] == 4
    assert evidence["uniquePersonCount"] == 4
    assert evidence["personKeyProvided"] is True
    assert evidence["missingPersonKeyRows"] == 1
    assert evidence["duplicateRowsCollapsed"] == 2
    missing = {item["field"]: item for item in evidence["missingFields"]}
    assert missing["备注"]["missingCount"] == 1
    assert missing["备注"]["nonNullCount"] == 6
    assert missing["备注"]["completeness"] == round(6 / 7, 4)

    signals = {item["group"]: item for item in evidence["groups"]}
    assert signals["解绑"] == {
        "group": "解绑",
        "keywords": ["解绑"],
        "matchedRowCount": 3,
        "uniquePersonCount": 2,
        "share": 0.5,
    }
    assert signals["续保流程"] == {
        "group": "续保流程",
        "keywords": ["续保流程"],
        "matchedRowCount": 2,
        "uniquePersonCount": 2,
        "share": 0.5,
    }
    assert signals["咨询"] == {
        "group": "咨询",
        "keywords": ["咨询"],
        "matchedRowCount": 3,
        "uniquePersonCount": 2,
        "share": 0.5,
    }
    assert "提及不等于证明" in body["caveat"]
    assert body["limitations"]
    markdown = body["markdown"]
    assert "人员特征分析报告" in markdown
    assert "哪些人员表现出解绑或续保流程相关信号？" in markdown
    assert "提及不等于证明" in markdown
    assert "| 解绑 | 解绑 | 3 | 2 | 50.00% | 4 |" in markdown
    assert "缺失人员键行数：1" in markdown
    assert "局限性" in markdown

    # Without a person key rows are the denominator and repeated rows are kept.
    without_key = client.post(
        "/api/analysis/report/local",
        json={
            "datasetId": dataset["datasetId"],
            "textFields": ["备注"],
            "strategyId": strategy["id"],
        },
    )
    assert without_key.status_code == 200, without_key.text
    no_key_evidence = without_key.json()["evidence"]
    assert no_key_evidence["denominator"] == 7
    assert no_key_evidence["uniquePersonCount"] == 7
    assert no_key_evidence["personKeyProvided"] is False
    no_key_signals = {item["group"]: item for item in no_key_evidence["groups"]}
    assert no_key_signals["续保流程"]["uniquePersonCount"] == 2
    assert no_key_signals["解绑"]["uniquePersonCount"] == 3
    assert no_key_signals["解绑"]["share"] == round(3 / 7, 6)
    assert no_key_evidence["duplicateRowsCollapsed"] == 0

    # Validation: non-text selected fields and unknown fields are rejected.
    bad_field = client.post(
        "/api/analysis/report/local",
        json={
            "datasetId": dataset["datasetId"],
            "textFields": ["不存在的字段"],
            "strategyId": strategy["id"],
        },
    )
    assert bad_field.status_code == 400
    bad_person = client.post(
        "/api/analysis/report/local",
        json={
            "datasetId": dataset["datasetId"],
            "personKey": "不存在",
            "textFields": ["备注"],
            "strategyId": strategy["id"],
        },
    )
    assert bad_person.status_code == 400


def test_strategy_crud_reuse_across_tasks_and_restart(
    settings: Settings, tmp_path: Path
) -> None:
    workbook = write_people_workbook(tmp_path / "people.xlsx")
    with TestClient(create_app(settings)) as client:
        task = client.post("/api/tasks", json={"name": "任务甲"}).json()
        dataset = write_people_dataset(client, workbook, task_id=task["id"])
        strategy = create_strategy(client, "复用策略")
        updated = client.put(
            f"/api/analysis/strategies/{strategy['id']}",
            json={
                "name": "复用策略-已编辑",
                "groups": [
                    {"name": "解绑", "keywords": ["解绑", "退保"]},
                    {"name": "咨询", "keywords": ["咨询"]},
                ],
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "复用策略-已编辑"
        assert updated.json()["groups"][0]["keywords"] == ["解绑", "退保"]
        duplicate = client.post(
            "/api/analysis/strategies",
            json={
                "name": "复用策略-已编辑",
                "groups": [{"name": "x", "keywords": ["x"]}],
            },
        )
        assert duplicate.status_code == 409
        report = client.post(
            "/api/analysis/report/local",
            json={
                "datasetId": dataset["datasetId"],
                "personKey": "人员编号",
                "textFields": ["备注"],
                "strategyId": strategy["id"],
                "taskId": task["id"],
            },
        )
        assert report.status_code == 200, report.text
        second_task = client.post("/api/tasks", json={"name": "任务乙"}).json()
        other_dataset = write_people_dataset(
            client,
            workbook,
            task_id=second_task["id"],
            name="合成人员表乙",
        )
        cross = client.post(
            "/api/analysis/report/local",
            json={
                "datasetId": dataset["datasetId"],
                "textFields": ["备注"],
                "strategyId": strategy["id"],
                "taskId": second_task["id"],
            },
        )
        assert cross.status_code == 404
        reused = client.post(
            "/api/analysis/report/local",
            json={
                "datasetId": other_dataset["datasetId"],
                "textFields": ["备注"],
                "strategyId": strategy["id"],
                "taskId": second_task["id"],
            },
        )
        assert reused.status_code == 200, reused.text
        assert reused.json()["evidence"]["strategyName"] == "复用策略-已编辑"

    with TestClient(create_app(settings)) as restarted:
        strategies = restarted.get("/api/analysis/strategies").json()
        assert [item["name"] for item in strategies] == ["复用策略-已编辑"]
        report = restarted.post(
            "/api/analysis/report/local",
            json={
                "datasetId": dataset["datasetId"],
                "personKey": "人员编号",
                "textFields": ["备注"],
                "strategyId": strategy["id"],
                "taskId": task["id"],
            },
        )
        assert report.status_code == 200, report.text
        deleted = restarted.delete(f"/api/analysis/strategies/{strategy['id']}")
        assert deleted.status_code == 200
        assert restarted.get("/api/analysis/strategies").json() == []


def test_report_mock_ai_uses_exact_aggregates_without_raw_values(
    settings: Settings, tmp_path: Path
) -> None:
    workbook = write_people_workbook(tmp_path / "people.xlsx")
    path = write_config(tmp_path)
    with configured_client(settings, path) as client:
        dataset = write_people_dataset(client, workbook)
        strategy = create_strategy(client)
        payload = {
            "datasetId": dataset["datasetId"],
            "personKey": "人员编号",
            "textFields": ["备注"],
            "strategyId": strategy["id"],
            "question": "按策略总结人员特征信号",
            "provider": "mock",
        }
        preview = client.post("/api/analysis/report/preview", json=payload)
        assert preview.status_code == 200, preview.text
        preview_body = preview.json()
        messages = preview_body["messages"]
        assert preview_body["provider"]["model"] == "mock-model"
        user_content = messages[1]["content"]
        assert "按策略总结人员特征信号" in user_content
        assert '"denominator": 4' in user_content
        assert '"uniquePersonCount": 2' in user_content
        assert '"share": 0.5' in user_content
        assert '"rowCount": 7' in user_content
        assert '"missingPersonKeyRows": 1' in user_content
        assert "解绑" in user_content and "续保流程" in user_content
        assert "提及不等于证明" in user_content
        preview_text = json.dumps(messages, ensure_ascii=False)
        for private_value in (
            dataset["datasetId"],
            "合成人员表",
            "synthetic.xlsx",
            "人员记录",
            "P1",
            "P2",
            "P3",
            "P4",
            "张三",
            "李四",
            "王五",
            "赵六",
            "匿名",
            "解绑咨询",
            "续保流程咨询",
            "咨询解绑流程",
            "无信号",
            "线上",
            "线下",
        ):
            assert private_value not in preview_text, private_value

        fake = FakeTransport(
            completion(
                "根据去重聚合证据，解绑信号覆盖 2/4 人（50%）。"
                "关键词提及不代表事实或已证实行为，需人工核验。"
            )
        )
        client.app.state.report_service.transport = fake
        generated = client.post("/api/analysis/report/generate", json=payload)
        assert generated.status_code == 200, generated.text
        body = generated.json()
        assert body["provider"] == "mock"
        assert body["model"] == "mock-model"
        assert "2/4" in body["analysis"]
        assert body["evidence"]["denominator"] == 4
        assert body["evidence"]["groups"][0]["share"] == 0.5
        assert "提及不等于证明" in body["caveat"]
        assert body["limitations"]
        markdown = body["markdown"]
        assert "AI 综合解读" in markdown
        assert "2/4" in markdown
        assert "按策略总结人员特征信号" in markdown
        assert "提及不等于证明" in markdown
        assert "局限性" in markdown
        assert "| 解绑 | 解绑 | 3 | 2 | 50.00% | 4 |" in markdown

        assert len(fake.requests) == 1
        upstream = fake.requests[0]
        assert upstream.url == "https://llm.example.test/v1/chat/completions"
        assert upstream.headers["Authorization"] == "Bearer sk-test-report-secret"
        upstream_body = json.loads(upstream.body)
        assert upstream_body["stream"] is False
        assert upstream_body["model"] == "mock-model"
        assert upstream_body["messages"] == messages
        upstream_text = json.dumps(upstream_body, ensure_ascii=False)
        for private_value in (
            "张三",
            "李四",
            "王五",
            "赵六",
            "P1",
            "P2",
            "P3",
            "P4",
            "解绑咨询",
            "续保流程咨询",
            "咨询解绑流程",
            "无信号",
            "synthetic.xlsx",
            "合成人员表",
        ):
            assert private_value not in upstream_text, private_value


def test_report_ai_disabled_without_model_config_but_local_works(
    client: TestClient, tmp_path: Path
) -> None:
    workbook = write_people_workbook(tmp_path / "people.xlsx")
    dataset = write_people_dataset(client, workbook)
    strategy = create_strategy(client)
    local = client.post(
        "/api/analysis/report/local",
        json={
            "datasetId": dataset["datasetId"],
            "textFields": ["备注"],
            "strategyId": strategy["id"],
        },
    )
    assert local.status_code == 200, local.text
    preview = client.post(
        "/api/analysis/report/preview",
        json={
            "datasetId": dataset["datasetId"],
            "textFields": ["备注"],
            "strategyId": strategy["id"],
            "question": "总结",
            "provider": "mock",
        },
    )
    assert preview.status_code == 503
    assert "未启用" in preview.json()["message"]


def test_save_full_result_uses_timeout_and_cleans_staging(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    timeout_settings = settings.with_overrides(query_timeout_seconds=1)
    with TestClient(create_app(timeout_settings)) as client:
        status = import_workbook(
            client, fixture_files["renewals"], "续保明细", "续保"
        )
        started = time.monotonic()
        response = client.post(
            "/api/queries/save",
            json={
                "datasetIds": [status["datasetId"]],
                "sql": "SELECT SUM(i) AS total FROM range(100000000000) t(i)",
                "name": "超时结果",
            },
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 504, response.text
        assert "保存查询结果超过 1 秒" in response.json()["message"]
        assert elapsed < 6
        assert [item["name"] for item in client.get("/api/datasets").json()] == [
            "续保"
        ]
        staging = timeout_settings.staging_root
        assert not staging.exists() or list(staging.iterdir()) == []
