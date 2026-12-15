from __future__ import annotations

import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from k1data.config import Settings
from k1data.errors import ApiException
from k1data.fixtures import (
    write_bad_amount_workbook,
    write_non_xlsx,
    write_uncached_formula_workbook,
)
from k1data.main import create_app
from k1data.models import ColumnSpec, DatasetMetadata
from k1data.store import DatasetStore
from k1data.timeutil import utc_now_iso

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def upload_file(client: TestClient, path: Path, filename: str | None = None) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            "/api/uploads",
            files={"file": (filename or path.name, handle, XLSX_MIME)},
        )
    assert response.status_code == 200, response.text
    return response.json()


def wait_for_import(client: TestClient, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/imports/{job_id}")
        assert response.status_code == 200, response.text
        status = response.json()
        if status["status"] in {"succeeded", "failed"}:
            return status
        time.sleep(0.02)
    raise AssertionError(f"导入任务 {job_id} 超时未完成")


def start_import(
    client: TestClient,
    upload_id: str,
    sheet_name: str,
    dataset_name: str,
    column_types: dict[str, str] | None = None,
) -> dict:
    response = client.post(
        "/api/imports",
        json={
            "uploadId": upload_id,
            "sheetName": sheet_name,
            "datasetName": dataset_name,
            "columnTypes": column_types or {},
        },
    )
    assert response.status_code == 202, response.text
    return wait_for_import(client, response.json()["id"])


def import_dataset(
    client: TestClient,
    path: Path,
    sheet_name: str,
    dataset_name: str,
    column_types: dict[str, str] | None = None,
) -> dict:
    upload = upload_file(client, path)
    status = start_import(
        client, upload["uploadId"], sheet_name, dataset_name, column_types
    )
    assert status["status"] == "succeeded", status
    return status


def import_renewals(client: TestClient, fixtures: dict[str, Path]) -> dict:
    return import_dataset(
        client,
        fixtures["renewals"],
        "续保明细",
        "合成续保明细",
        {"保费金额": "decimal", "生效日期": "date", "折后保费": "decimal"},
    )


def import_institutions(client: TestClient, fixtures: dict[str, Path]) -> dict:
    return import_dataset(
        client,
        fixtures["institutions"],
        "机构",
        "合成机构",
    )


def test_health_and_empty_lists(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.2.0"
    assert body["datasets"] == 0
    assert body["limits"]["queryMaxRows"] == 5
    assert body["limits"]["previewRows"] == 3
    assert client.get("/api/datasets").json() == []


def test_full_import_preview_aggregate_and_join(
    client: TestClient, fixture_files: dict[str, Path]
) -> None:
    upload = upload_file(client, fixture_files["renewals"])
    assert upload["fileName"] == "renewals.xlsx"
    assert upload["size"] > 0
    assert [sheet["name"] for sheet in upload["sheets"]] == ["续保明细", "说明"]
    renewal_sheet = upload["sheets"][0]
    assert renewal_sheet["headers"] == [
        "机构编码",
        "客户姓名",
        "保单号",
        "保费金额",
        "生效日期",
        "手机号",
        "续保标志",
        "折后保费",
    ]
    assert renewal_sheet["rowCount"] >= 5

    status = start_import(
        client,
        upload["uploadId"],
        "续保明细",
        "合成续保明细",
        {"保费金额": "decimal", "生效日期": "date", "折后保费": "decimal"},
    )
    assert status["status"] == "succeeded", status
    assert status["rowCount"] == 5
    assert status["rowsProcessed"] == 5
    assert status["elapsedMs"] >= 0
    renewals_id = status["datasetId"]
    assert renewals_id

    institutions_status = import_institutions(client, fixture_files)
    institutions_id = institutions_status["datasetId"]

    datasets = client.get("/api/datasets").json()
    assert len(datasets) == 2
    assert {item["name"] for item in datasets} == {"合成续保明细", "合成机构"}
    by_name = {item["name"]: item for item in datasets}
    metadata = by_name["合成续保明细"]
    assert metadata["rowCount"] == 5
    assert metadata["sourceFileName"] == "renewals.xlsx"
    assert metadata["sheetName"] == "续保明细"
    assert metadata["importedAt"].endswith("Z")
    assert metadata["columns"][3] == {"name": "保费金额", "type": "decimal"}

    detail_response = client.get(f"/api/datasets/{renewals_id}")
    assert detail_response.status_code == 200, detail_response.text
    detail = detail_response.json()
    preview = detail["preview"]
    assert preview["truncated"] is True
    assert len(preview["rows"]) == 3
    assert preview["rows"][0][0] == "A001"
    assert preview["rows"][0][3] == "1200.5"
    assert preview["rows"][0][4] == "2024-01-15"
    assert preview["rows"][0][5] == "0013800000001"
    assert preview["rows"][2][5] is None
    assert preview["columns"][3]["type"] == "DECIMAL(38,8)"

    institution_detail = client.get(f"/api/datasets/{institutions_id}").json()
    assert institution_detail["preview"]["truncated"] is False
    assert len(institution_detail["preview"]["rows"]) == 3

    aggregate = client.post(
        "/api/queries",
        json={
            "datasetIds": [renewals_id],
            "sql": (
                "SELECT 机构编码, COUNT(*) AS 保单数, SUM(保费金额) AS 总保费 "
                "FROM dataset_0 GROUP BY 机构编码 ORDER BY 机构编码;"
            ),
        },
    )
    assert aggregate.status_code == 200, aggregate.text
    aggregate_body = aggregate.json()
    assert aggregate_body["columns"] == [
        {"name": "机构编码", "type": "VARCHAR"},
        {"name": "保单数", "type": "BIGINT"},
        {"name": "总保费", "type": "DECIMAL(38,8)"},
    ]
    assert aggregate_body["rows"] == [
        ["A001", 2, "2000.5"],
        ["A002", 2, "1800.35"],
        ["A003", 1, "990"],
    ]
    assert aggregate_body["truncated"] is False
    assert aggregate_body["tables"][0]["view"] == "dataset_0"

    join = client.post(
        "/api/queries",
        json={
            "datasetIds": [renewals_id, institutions_id],
            "sql": (
                "SELECT i.机构名称, COUNT(*) AS 保单数, SUM(r.保费金额) AS 总保费 "
                "FROM dataset_0 r JOIN dataset_1 i ON r.机构编码 = i.机构编码 "
                "GROUP BY i.机构名称, i.机构编码 ORDER BY i.机构编码"
            ),
        },
    )
    assert join.status_code == 200, join.text
    assert join.json()["rows"] == [
        ["华东一部", 2, "2000.5"],
        ["华南二部", 2, "1800.35"],
        ["华北三部", 1, "990"],
    ]

    parsed = client.post(
        "/api/queries",
        json={
            "datasetIds": [renewals_id],
            "sql": "SELECT 生效日期, 保费金额 FROM dataset_0 WHERE 保单号 = 'P004'",
        },
    )
    assert parsed.status_code == 200, parsed.text
    assert parsed.json()["rows"] == [["2024-04-01", "990"]]


def test_query_row_limit_and_read_only_guards(
    client: TestClient, fixture_files: dict[str, Path]
) -> None:
    status = import_renewals(client, fixture_files)
    dataset_id = status["datasetId"]

    limited = client.post(
        "/api/queries",
        json={
            "datasetIds": [dataset_id],
            "sql": "SELECT i FROM range(20) t(i) ORDER BY i",
        },
    )
    assert limited.status_code == 200, limited.text
    assert len(limited.json()["rows"]) == 5
    assert limited.json()["truncated"] is True

    allowed_with = client.post(
        "/api/queries",
        json={
            "datasetIds": [dataset_id],
            "sql": "WITH x AS (SELECT 1 AS n) SELECT n FROM x",
        },
    )
    assert allowed_with.status_code == 200, allowed_with.text
    assert allowed_with.json()["rows"] == [[1]]

    rejected = [
        "INSERT INTO dataset_0 VALUES ('A001')",
        "UPDATE dataset_0 SET 机构编码 = 'x'",
        "DELETE FROM dataset_0",
        "DROP TABLE dataset_0",
        "CREATE TABLE x (a INT)",
        "COPY dataset_0 TO '/tmp/x.parquet'",
        "SELECT * FROM read_parquet('/etc/passwd')",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM query('SELECT 1')",
        "SELECT * FROM duckdb_settings()",
        "SELECT current_setting('allowed_directories')",
        "PRAGMA database_list",
        "SELECT 1; SELECT 2",
        "SELECT * FROM dataset_0 -- comment",
        "SELECT * FROM dataset_0 /* comment */",
    ]
    for sql in rejected:
        response = client.post(
            "/api/queries", json={"datasetIds": [dataset_id], "sql": sql}
        )
        assert response.status_code == 400, (sql, response.status_code, response.text)
        assert response.json()["message"]

    outside = client.post(
        "/api/queries",
        json={"datasetIds": [dataset_id], "sql": "SELECT * FROM '/etc/passwd'"},
    )
    assert outside.status_code in {400, 500}, outside.text

    unknown = client.post(
        "/api/queries",
        json={
            "datasetIds": [str(uuid.uuid4())],
            "sql": "SELECT * FROM dataset_0",
        },
    )
    assert unknown.status_code == 404

    duplicate = client.post(
        "/api/queries",
        json={"datasetIds": [dataset_id, dataset_id], "sql": "SELECT 1"},
    )
    assert duplicate.status_code == 400

    too_many = client.post(
        "/api/queries",
        json={"datasetIds": [str(uuid.uuid4()) for _ in range(6)], "sql": "SELECT 1"},
    )
    assert too_many.status_code == 400

    empty_sql = client.post(
        "/api/queries", json={"datasetIds": [dataset_id], "sql": "   "}
    )
    assert empty_sql.status_code == 400


def test_type_error_reports_cell_and_retry(
    client: TestClient, tmp_path: Path
) -> None:
    bad = write_bad_amount_workbook(tmp_path / "bad-amount.xlsx")
    upload = upload_file(client, bad)
    status = start_import(
        client,
        upload["uploadId"],
        "续保明细",
        "坏类型",
        {"保费金额": "decimal"},
    )
    assert status["status"] == "failed"
    assert status["cell"] == "B2"
    assert status["row"] == 2
    assert status["column"] == 2
    assert "保费金额" in status["message"]
    assert client.get("/api/datasets").json() == []

    # The upload is intentionally retained after a failed import, so the
    # operator can retry with a different type mapping.
    retry = start_import(
        client,
        upload["uploadId"],
        "续保明细",
        "文本重试",
        {"保费金额": "text"},
    )
    assert retry["status"] == "succeeded", retry
    assert retry["rowCount"] == 1
    detail = client.get(f"/api/datasets/{retry['datasetId']}").json()
    assert detail["preview"]["rows"] == [["A001", "abc"]]


def test_uncached_formula_reports_cell(client: TestClient, tmp_path: Path) -> None:
    formula = write_uncached_formula_workbook(tmp_path / "formula.xlsx")
    upload = upload_file(client, formula)
    status = start_import(
        client,
        upload["uploadId"],
        "续保明细",
        "公式",
        {"计算结果": "integer"},
    )
    assert status["status"] == "failed"
    assert status["cell"] == "B2"
    assert "公式没有缓存结果" in status["message"]


def test_upload_and_import_validation(
    client: TestClient, fixture_files: dict[str, Path], tmp_path: Path
) -> None:
    wrong_extension = client.post(
        "/api/uploads",
        files={"file": ("data.xls", b"abc", "application/vnd.ms-excel")},
    )
    assert wrong_extension.status_code == 400
    assert "仅支持 .xlsx" in wrong_extension.json()["message"]

    corrupt = write_non_xlsx(tmp_path / "corrupt.xlsx")
    corrupt_response = client.post(
        "/api/uploads",
        files={"file": ("corrupt.xlsx", corrupt.read_bytes(), XLSX_MIME)},
    )
    assert corrupt_response.status_code == 400
    assert "无法读取" in corrupt_response.json()["message"]

    empty = client.post(
        "/api/uploads", files={"file": ("empty.xlsx", b"", XLSX_MIME)}
    )
    assert empty.status_code == 400

    missing = client.post("/api/uploads")
    assert missing.status_code == 400

    unknown_upload = client.post(
        "/api/imports",
        json={
            "uploadId": str(uuid.uuid4()),
            "sheetName": "续保明细",
            "datasetName": "x",
        },
    )
    assert unknown_upload.status_code == 404

    malformed_upload = client.post(
        "/api/imports",
        json={"uploadId": "not-a-uuid", "sheetName": "x", "datasetName": "x"},
    )
    assert malformed_upload.status_code == 400

    upload = upload_file(client, fixture_files["renewals"])
    unknown_sheet = client.post(
        "/api/imports",
        json={
            "uploadId": upload["uploadId"],
            "sheetName": "不存在",
            "datasetName": "x",
        },
    )
    assert unknown_sheet.status_code == 400

    blank_name = client.post(
        "/api/imports",
        json={
            "uploadId": upload["uploadId"],
            "sheetName": "续保明细",
            "datasetName": "   ",
        },
    )
    assert blank_name.status_code == 400

    unknown_type = client.post(
        "/api/imports",
        json={
            "uploadId": upload["uploadId"],
            "sheetName": "续保明细",
            "datasetName": "x",
            "columnTypes": {"保费金额": "money"},
        },
    )
    assert unknown_type.status_code == 400

    unknown_column = client.post(
        "/api/imports",
        json={
            "uploadId": upload["uploadId"],
            "sheetName": "续保明细",
            "datasetName": "x",
            "columnTypes": {"不存在": "text"},
        },
    )
    assert unknown_column.status_code == 400


def test_restart_restores_datasets(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    first_app = create_app(settings)
    with TestClient(first_app) as first_client:
        status = import_renewals(first_client, fixture_files)
        dataset_id = status["datasetId"]
        assert len(first_client.get("/api/datasets").json()) == 1

    second_app = create_app(settings)
    with TestClient(second_app) as second_client:
        datasets = second_client.get("/api/datasets").json()
        assert len(datasets) == 1
        assert datasets[0]["id"] == dataset_id
        detail = second_client.get(f"/api/datasets/{dataset_id}")
        assert detail.status_code == 200
        query = second_client.post(
            "/api/queries",
            json={
                "datasetIds": [dataset_id],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
            },
        )
        assert query.status_code == 200, query.text
        assert query.json()["rows"] == [[5]]


def test_publish_conflict_on_duplicate_dataset_id(settings: Settings) -> None:
    store = DatasetStore(settings)
    store.initialize()
    dataset_id = str(uuid.uuid4())
    metadata = DatasetMetadata(
        id=dataset_id,
        name="重复 ID",
        source_file_name="x.xlsx",
        sheet_name="Sheet1",
        row_count=0,
        imported_at=utc_now_iso(),
        columns=[ColumnSpec(name="a", type="text")],
    )
    first = store.create_staging(dataset_id)
    store.publish(first, metadata)
    second = store.create_staging(dataset_id)
    with pytest.raises(ApiException) as captured:
        store.publish(second, metadata)
    assert captured.value.status_code == 409


def test_query_timeout_is_enforced(
    settings: Settings, fixture_files: dict[str, Path]
) -> None:
    timeout_settings = settings.with_overrides(query_timeout_seconds=1)
    app = create_app(timeout_settings)
    with TestClient(app) as client:
        status = import_renewals(client, fixture_files)
        started = time.monotonic()
        response = client.post(
            "/api/queries",
            json={
                "datasetIds": [status["datasetId"]],
                "sql": "SELECT SUM(i) FROM range(100000000000) t(i)",
            },
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 504, response.text
        assert "查询超过 1 秒" in response.json()["message"]
        assert elapsed < 6
