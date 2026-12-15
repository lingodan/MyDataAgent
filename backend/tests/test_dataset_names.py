from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from k1data.config import Settings
from k1data.errors import ApiException
from k1data.main import create_app
from k1data.models import ColumnSpec, DatasetMetadata
from k1data.store import DatasetStore
from k1data.timeutil import utc_now_iso

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def write_workbook(
    path: Path,
    sheet: str = "数据",
    rows: list[list[object]] | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet
    worksheet.append(["编号", "名称"])
    for row in rows or [["A1", "甲"], ["A2", "乙"]]:
        worksheet.append(row)
    workbook.save(path)
    workbook.close()
    return path


def upload_xlsx(
    client: TestClient, path: Path, filename: str | None = None
) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            "/api/uploads",
            files={"file": (filename or path.name, handle, XLSX_MIME)},
        )
    assert response.status_code == 200, response.text
    return response.json()


def wait_import(client: TestClient, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/imports/{job_id}")
        assert response.status_code == 200, response.text
        status = response.json()
        if status["status"] in {"succeeded", "failed"}:
            return status
        time.sleep(0.02)
    raise AssertionError(f"导入任务 {job_id} 超时未完成")


def submit_import(
    client: TestClient,
    upload_id: str,
    sheet_name: str,
    dataset_name: str,
):
    return client.post(
        "/api/imports",
        json={
            "uploadId": upload_id,
            "sheetName": sheet_name,
            "datasetName": dataset_name,
            "columnTypes": {},
        },
    )


def import_file(
    client: TestClient,
    path: Path,
    dataset_name: str,
    *,
    sheet_name: str = "数据",
    filename: str | None = None,
) -> dict:
    upload = upload_xlsx(client, path, filename)
    submitted = submit_import(
        client, upload["uploadId"], sheet_name, dataset_name
    )
    assert submitted.status_code == 202, submitted.text
    status = wait_import(client, submitted.json()["id"])
    assert status["status"] == "succeeded", status
    return status


def test_duplicate_name_rejected_with_suggestion_and_retry(
    client: TestClient, tmp_path: Path
) -> None:
    source = write_workbook(tmp_path / "sales.xlsx")
    first = import_file(client, source, "销售 数据")

    upload = upload_xlsx(client, source, "sales.xlsx")
    rejected = submit_import(client, upload["uploadId"], "数据", "  销售 数据  ")
    assert rejected.status_code == 409, rejected.text
    body = rejected.json()
    assert "已存在" in body["message"]
    assert "建议名称" in body["message"]
    suggestion = body["suggestedName"]
    assert suggestion == "销售 数据 (2)"
    assert suggestion in body["message"]

    # A rejected name must not overwrite old data or consume the upload.
    datasets = client.get("/api/datasets").json()
    assert [item["id"] for item in datasets] == [first["datasetId"]]
    assert datasets[0]["name"] == "销售 数据"
    assert client.app.state.store.has_upload(upload["uploadId"])

    retried = submit_import(
        client, upload["uploadId"], "数据", suggestion
    )
    assert retried.status_code == 202, retried.text
    retry_status = wait_import(client, retried.json()["id"])
    assert retry_status["status"] == "succeeded", retry_status
    assert not client.app.state.store.has_upload(upload["uploadId"])
    names = sorted(item["name"] for item in client.get("/api/datasets").json())
    assert names == ["销售 数据", "销售 数据 (2)"]

    # NFKC + casefold comparison.
    import_file(client, source, "Report")
    unicode_upload = upload_xlsx(client, source, "report.xlsx")
    unicode_rejected = submit_import(
        client, unicode_upload["uploadId"], "数据", "ＲＥＰＯＲＴ"
    )
    assert unicode_rejected.status_code == 409, unicode_rejected.text
    assert unicode_rejected.json()["suggestedName"] == "REPORT (2)"
    assert client.app.state.store.has_upload(unicode_upload["uploadId"])


def test_sql_saved_names_share_catalog_and_reject_duplicates(
    client: TestClient, tmp_path: Path
) -> None:
    source = write_workbook(tmp_path / "base.xlsx")
    imported = import_file(client, source, "基础数据")
    saved = client.post(
        "/api/queries/save",
        json={
            "datasetIds": [imported["datasetId"]],
            "sql": "SELECT 编号, 名称 FROM dataset_0",
            "name": "Sql Report",
        },
    )
    assert saved.status_code == 200, saved.text
    saved_id = saved.json()["id"]
    assert saved.json()["sourceFileName"] == "SQL 查询结果"
    assert saved.json()["sheetName"] == "查询结果"

    duplicate_save = client.post(
        "/api/queries/save",
        json={
            "datasetIds": [imported["datasetId"]],
            "sql": "SELECT 编号, 名称 FROM dataset_0",
            "name": " sql report ",
        },
    )
    assert duplicate_save.status_code == 409, duplicate_save.text
    assert "已存在" in duplicate_save.json()["message"]
    assert duplicate_save.json()["suggestedName"] == "sql report (2)"
    assert {item["id"] for item in client.get("/api/datasets").json()} == {
        imported["datasetId"],
        saved_id,
    }

    upload = upload_xlsx(client, source, "sql.xlsx")
    rejected = submit_import(
        client, upload["uploadId"], "数据", "ＳＱＬ ＲＥＰＯＲＴ"
    )
    assert rejected.status_code == 409, rejected.text
    suggestion = rejected.json()["suggestedName"]
    assert suggestion in rejected.json()["message"]
    assert client.app.state.store.has_upload(upload["uploadId"])
    retried = submit_import(client, upload["uploadId"], "数据", suggestion)
    assert retried.status_code == 202, retried.text
    assert wait_import(client, retried.json()["id"])["status"] == "succeeded"


def test_legacy_duplicates_are_preserved_and_metadata_is_compatible(
    settings: Settings, tmp_path: Path
) -> None:
    source = write_workbook(tmp_path / "legacy.xlsx", sheet="旧表")
    with TestClient(create_app(settings)) as client:
        first = import_file(
            client,
            source,
            "旧数据集",
            sheet_name="旧表",
            filename="legacy.xlsx",
        )
    first_id = first["datasetId"]
    second_id = str(uuid.uuid4())
    first_dir = settings.datasets_root / first_id
    second_dir = settings.datasets_root / second_id
    shutil.copytree(first_dir, second_dir)

    for dataset_id, directory in (
        (first_id, first_dir),
        (second_id, second_dir),
    ):
        metadata_path = directory / "metadata.json"
        raw = json.loads(metadata_path.read_text(encoding="utf-8"))
        raw["id"] = dataset_id
        raw["name"] = "旧数据集"
        raw.pop("sourceSha256", None)
        raw.pop("taskId", None)
        if dataset_id == second_id:
            raw["sourceFileName"] = "legacy-copy.xlsx"
            raw["sheetName"] = "旧副本表"
        metadata_path.write_text(
            json.dumps(raw, ensure_ascii=False), encoding="utf-8"
        )

    with TestClient(create_app(settings)) as restarted:
        datasets = restarted.get("/api/datasets").json()
        assert len(datasets) == 2
        by_id = {item["id"]: item for item in datasets}
        assert set(by_id) == {first_id, second_id}
        assert all(item["name"] == "旧数据集" for item in datasets)
        assert all(item["sourceSha256"] is None for item in datasets)
        assert by_id[first_id]["sourceFileName"] == "legacy.xlsx"
        assert by_id[first_id]["sheetName"] == "旧表"
        assert by_id[second_id]["sourceFileName"] == "legacy-copy.xlsx"
        assert by_id[second_id]["sheetName"] == "旧副本表"
        # Old dataset files remain untouched.
        assert (first_dir / "data.parquet").is_file()
        assert (second_dir / "data.parquet").is_file()

        upload = upload_xlsx(restarted, source)
        rejected = submit_import(
            restarted, upload["uploadId"], "旧表", "  旧数据集  "
        )
        assert rejected.status_code == 409, rejected.text
        assert "已存在" in rejected.json()["message"]
        suggestion = rejected.json()["suggestedName"]
        assert suggestion == "旧数据集 (2)"
        assert suggestion in rejected.json()["message"]
        assert {item["id"] for item in restarted.get("/api/datasets").json()} == {
            first_id,
            second_id,
        }
        assert restarted.app.state.store.has_upload(upload["uploadId"])
        retried = submit_import(
            restarted, upload["uploadId"], "旧表", suggestion
        )
        assert retried.status_code == 202, retried.text
        assert wait_import(restarted, retried.json()["id"])["status"] == "succeeded"
        assert len(restarted.get("/api/datasets").json()) == 3


def test_source_fidelity_same_filename_and_restart(
    settings: Settings, tmp_path: Path
) -> None:
    source = write_workbook(
        tmp_path / "原始文件.xlsx",
        sheet="明细表",
        rows=[["A1", "甲"], ["A2", "乙"], ["A3", "丙"]],
    )
    expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    with TestClient(create_app(settings)) as client:
        upload_one = upload_xlsx(client, source, "原始文件.xlsx")
        assert (
            client.app.state.store.upload_source_sha256(upload_one["uploadId"])
            == expected_sha
        )
        first = submit_import(
            client, upload_one["uploadId"], "明细表", "来源一"
        )
        assert first.status_code == 202, first.text
        first_status = wait_import(client, first.json()["id"])
        assert first_status["status"] == "succeeded", first_status

        upload_two = upload_xlsx(client, source, "原始文件.xlsx")
        hash_file = settings.upload_root / upload_two["uploadId"] / "source-sha256.txt"
        assert hash_file.is_file()
        hash_file.unlink()
        second = submit_import(
            client, upload_two["uploadId"], "明细表", "来源二"
        )
        assert second.status_code == 202, second.text
        second_status = wait_import(client, second.json()["id"])
        assert second_status["status"] == "succeeded", second_status

        datasets = client.get("/api/datasets").json()
        assert {item["name"] for item in datasets} == {"来源一", "来源二"}
        for item in datasets:
            assert item["sourceFileName"] == "原始文件.xlsx"
            assert item["sheetName"] == "明细表"
            assert item["sourceSha256"] == expected_sha
            detail = client.get(f"/api/datasets/{item['id']}").json()
            assert detail["dataset"]["sourceSha256"] == expected_sha
            assert detail["dataset"]["sourceFileName"] == "原始文件.xlsx"
            assert detail["dataset"]["sheetName"] == "明细表"

    with TestClient(create_app(settings)) as restarted:
        datasets = restarted.get("/api/datasets").json()
        assert {item["name"] for item in datasets} == {"来源一", "来源二"}
        for item in datasets:
            assert item["sourceFileName"] == "原始文件.xlsx"
            assert item["sheetName"] == "明细表"
            assert item["sourceSha256"] == expected_sha
        upload = upload_xlsx(restarted, source, "原始文件.xlsx")
        conflict = submit_import(
            restarted, upload["uploadId"], "明细表", "来源一"
        )
        assert conflict.status_code == 409, conflict.text
        assert conflict.json()["suggestedName"] == "来源一 (2)"


def test_pending_import_reserves_name_and_upload_survives_conflict(
    settings: Settings, tmp_path: Path, monkeypatch
) -> None:
    source = write_workbook(tmp_path / "pending.xlsx")
    app = create_app(settings)
    with TestClient(app) as client:
        importer = app.state.import_service.importer
        original_import_sheet = importer.import_sheet
        entered = threading.Event()
        release = threading.Event()

        def slow_import_sheet(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test did not release import")
            return original_import_sheet(*args, **kwargs)

        monkeypatch.setattr(importer, "import_sheet", slow_import_sheet)
        upload_one = upload_xlsx(client, source, "pending.xlsx")
        first = submit_import(
            client, upload_one["uploadId"], "数据", "Pending Name"
        )
        assert first.status_code == 202, first.text
        try:
            assert entered.wait(5)
            upload_two = upload_xlsx(client, source, "pending.xlsx")
            rejected = submit_import(
                client, upload_two["uploadId"], "数据", " pending name "
            )
            assert rejected.status_code == 409, rejected.text
            assert "已存在" in rejected.json()["message"]
            suggestion = rejected.json()["suggestedName"]
            assert suggestion in rejected.json()["message"]
            assert client.app.state.store.has_upload(upload_two["uploadId"])
        finally:
            release.set()

        first_status = wait_import(client, first.json()["id"])
        assert first_status["status"] == "succeeded", first_status
        retried = submit_import(
            client, upload_two["uploadId"], "数据", suggestion
        )
        assert retried.status_code == 202, retried.text
        assert wait_import(client, retried.json()["id"])["status"] == "succeeded"
        assert {item["name"] for item in client.get("/api/datasets").json()} == {
            "Pending Name",
            suggestion,
        }


def test_concurrent_publish_is_atomic_for_normalized_names(
    settings: Settings,
) -> None:
    store = DatasetStore(settings)
    store.initialize()
    barrier = threading.Barrier(2)
    results: list[tuple[str, object]] = []
    results_lock = threading.Lock()

    def worker(name: str) -> None:
        dataset_id = str(uuid.uuid4())
        staging = store.create_staging(dataset_id)
        (staging / "data.parquet").write_bytes(b"PAR1")
        metadata = DatasetMetadata(
            id=dataset_id,
            name=name,
            source_file_name="race.xlsx",
            sheet_name="Sheet1",
            row_count=0,
            imported_at=utc_now_iso(),
            columns=[ColumnSpec(name="a", type="text")],
        )
        barrier.wait()
        try:
            published = store.publish(staging, metadata)
            outcome: tuple[str, object] = ("ok", published.id)
        except ApiException as exc:
            store.delete_tree(staging)
            outcome = ("error", (exc.status_code, exc.message))
        with results_lock:
            results.append(outcome)

    threads = [
        threading.Thread(target=worker, args=("Race Name",)),
        threading.Thread(target=worker, args=("  ＲＡＣＥ ＮＡＭＥ ",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert len(results) == 2
    successes = [item for item in results if item[0] == "ok"]
    errors = [item for item in results if item[0] == "error"]
    assert len(successes) == 1
    assert len(errors) == 1
    status_code, message = errors[0][1]  # type: ignore[misc]
    assert status_code == 409
    assert "已存在" in str(message)
    assert store.count() == 1
    published_id = str(successes[0][1])
    assert store.get(published_id).id == published_id
