from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient
from k1data.config import Settings
from k1data.main import create_app
from openpyxl import Workbook

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def write_workbook(path: Path, rows: list[list[object]]) -> Path:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "数据"
    sheet.append(["编号", "金额", "日期", "备注"])
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    workbook.close()
    return path


def upload_xlsx(client: TestClient, path: Path) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            "/api/uploads", files={"file": (path.name, handle, XLSX_MIME)}
        )
    assert response.status_code == 200, response.text
    return response.json()


def wait_import(client: TestClient, job_id: str) -> dict:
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
    dataset_name: str,
    task_id: str | None = None,
    column_types: dict[str, str] | None = None,
) -> dict:
    upload = upload_xlsx(client, path)
    sheet = upload["sheets"][0]
    payload = {
        "uploadId": upload["uploadId"],
        "sheetName": sheet["name"],
        "datasetName": dataset_name,
        "columnTypes": column_types if column_types is not None else sheet.get("inferredTypes", {}),
    }
    if task_id is not None:
        payload["taskId"] = task_id
    submitted = client.post("/api/imports", json=payload)
    assert submitted.status_code == 202, submitted.text
    status = wait_import(client, submitted.json()["id"])
    assert status["status"] == "succeeded", status
    return status


def test_links_reuse_across_tasks_public_pin_remove_and_restart(
    settings: Settings, tmp_path: Path
) -> None:
    public_path = write_workbook(
        tmp_path / "public.xlsx",
        [["P1", 10, "2024-01-02", "解绑咨询"], ["P2", 20.5, "2024-01-03", "续保流程"]],
    )
    task_path = write_workbook(
        tmp_path / "task.xlsx",
        [["T1", 30, "2024-02-01", "解绑"], ["T2", 40, "2024-02-02", "续保流程"]],
    )
    app = create_app(settings)
    with TestClient(app) as client:
        task_a = client.post("/api/tasks", json={"name": "任务甲"}).json()
        task_b = client.post("/api/tasks", json={"name": "任务乙"}).json()
        task_c = client.post("/api/tasks", json={"name": "任务丙"}).json()
        public_status = import_workbook(client, public_path, "公共数据")
        task_status = import_workbook(
            client, task_path, "甲任务数据", task_id=task_a["id"]
        )
        task_dataset_id = task_status["datasetId"]
        public_dataset_id = public_status["datasetId"]

        # Upload inspection infers types for one-click batch imports.
        upload = upload_xlsx(client, task_path)
        sheet = upload["sheets"][0]
        assert sheet["inferredTypes"]["编号"] == "text"
        assert sheet["inferredTypes"]["金额"] == "integer"
        assert sheet["inferredTypes"]["日期"] == "date"

        # Initially task B sees public + its own data only, not task A's dataset.
        names_b = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"taskId": task_b["id"]}
            ).json()
        }
        assert names_b == {"公共数据"}
        detail = client.get(f"/api/datasets/{task_dataset_id}").json()
        assert detail["dataset"]["taskId"] == task_a["id"]
        assert detail["dataset"]["linkedTaskIds"] == []
        assert detail["dataset"]["linkedPublic"] is False

        # Add link from task A's dataset to task B (owner does not change).
        linked = client.post(
            f"/api/datasets/{task_dataset_id}/links",
            json={"taskId": task_b["id"]},
        )
        assert linked.status_code == 200, linked.text
        linked_body = linked.json()
        assert linked_body["taskId"] == task_a["id"]
        assert linked_body["linkedTaskIds"] == [task_b["id"]]

        names_b = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"taskId": task_b["id"]}
            ).json()
        }
        assert names_b == {"公共数据", "甲任务数据"}
        linked_detail = client.get(f"/api/datasets/{task_dataset_id}").json()
        assert linked_detail["dataset"]["taskId"] == task_a["id"]
        assert linked_detail["dataset"]["linkedTaskIds"] == [task_b["id"]]

        # Linked dataset works for both queries and person reports in task B.
        query = client.post(
            "/api/queries",
            json={
                "datasetIds": [task_dataset_id],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
                "taskId": task_b["id"],
            },
        )
        assert query.status_code == 200, query.text
        assert query.json()["rows"] == [[2]]
        report = client.post(
            "/api/analysis/report/local",
            json={
                "datasetId": task_dataset_id,
                "textFields": ["备注"],
                "strategy": {
                    "name": "测试策略",
                    "groups": [{"name": "解绑", "keywords": ["解绑"]}],
                },
                "taskId": task_b["id"],
            },
        )
        assert report.status_code == 200, report.text
        assert report.json()["evidence"]["rowCount"] == 2

        # A task-owned dataset is still invisible in public until explicitly pinned.
        public_names = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"scope": "public"}
            ).json()
        }
        assert public_names == {"公共数据"}
        public_pin = client.post(
            f"/api/datasets/{task_dataset_id}/links", json={"taskId": None}
        )
        assert public_pin.status_code == 200, public_pin.text
        assert public_pin.json()["linkedPublic"] is True
        assert public_pin.json()["taskId"] == task_a["id"]
        public_names = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"scope": "public"}
            ).json()
        }
        assert public_names == {"公共数据", "甲任务数据"}
        names_c = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"taskId": task_c["id"]}
            ).json()
        }
        assert names_c == {"公共数据", "甲任务数据"}

        # Explicitly pin a public dataset to a task; removing the reference keeps
        # the original dataset and its owner intact.
        pinned_public = client.post(
            f"/api/datasets/{public_dataset_id}/pin",
            json={"taskId": task_c["id"]},
        )
        assert pinned_public.status_code == 200, pinned_public.text
        assert pinned_public.json()["linkedTaskIds"] == [task_c["id"]]
        assert pinned_public.json()["taskId"] is None
        links = client.get(f"/api/datasets/{public_dataset_id}/links").json()
        assert [item["taskId"] for item in links] == [task_c["id"]]

        removed = client.delete(
            f"/api/datasets/{task_dataset_id}/links/{task_b['id']}"
        )
        assert removed.status_code == 200, removed.text
        assert removed.json()["linkedTaskIds"] == []
        assert removed.json()["linkedPublic"] is True
        assert client.get(f"/api/datasets/{task_dataset_id}").status_code == 200

        removed_public = client.delete(
            f"/api/datasets/{task_dataset_id}/links/public"
        )
        assert removed_public.status_code == 200, removed_public.text
        assert removed_public.json()["linkedPublic"] is False
        public_names = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"scope": "public"}
            ).json()
        }
        assert public_names == {"公共数据"}
        names_b = {
            item["name"]
            for item in client.get(
                "/api/datasets", params={"taskId": task_b["id"]}
            ).json()
        }
        assert names_b == {"公共数据"}
        # The dataset itself is untouched and remains usable in its owner task.
        query_owner = client.post(
            "/api/queries",
            json={
                "datasetIds": [task_dataset_id],
                "sql": "SELECT SUM(金额) AS total FROM dataset_0",
                "taskId": task_a["id"],
            },
        )
        assert query_owner.status_code == 200, query_owner.text
        assert query_owner.json()["rows"] == [[70]]

        # Persist links for restart verification.
        client.post(
            f"/api/datasets/{task_dataset_id}/links",
            json={"taskId": task_b["id"]},
        )

    with TestClient(create_app(settings)) as restarted:
        names_b = {
            item["name"]
            for item in restarted.get(
                "/api/datasets", params={"taskId": task_b["id"]}
            ).json()
        }
        assert names_b == {"公共数据", "甲任务数据"}
        detail = restarted.get(f"/api/datasets/{task_dataset_id}").json()
        assert detail["dataset"]["taskId"] == task_a["id"]
        assert detail["dataset"]["linkedTaskIds"] == [task_b["id"]]
        query = restarted.post(
            "/api/queries",
            json={
                "datasetIds": [task_dataset_id],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
                "taskId": task_b["id"],
            },
        )
        assert query.status_code == 200, query.text
        assert query.json()["rows"] == [[2]]
