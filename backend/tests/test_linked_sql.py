from __future__ import annotations

from pathlib import Path

from k1data.config import Settings
from test_links import import_workbook, write_workbook
from test_nl2sql import PROVIDERS_TOML, configured_client, write_config


def test_nl2sql_preview_allows_linked_dataset_and_rejects_after_unlink(
    settings: Settings,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("K1_TEST_DEEPSEEK_KEY", "sk-test-linked-sql")
    config_path = write_config(tmp_path, PROVIDERS_TOML)
    workbook_path = write_workbook(
        tmp_path / "linked.xlsx",
        [["T1", 30, "2024-02-01", "解绑"], ["T2", 40, "2024-02-02", "续保流程"]],
    )

    with configured_client(settings, config_path) as client:
        task_a = client.post("/api/tasks", json={"name": "任务甲"}).json()
        task_b = client.post("/api/tasks", json={"name": "任务乙"}).json()
        imported = import_workbook(
            client, workbook_path, "甲任务数据", task_id=task_a["id"]
        )
        dataset_id = imported["datasetId"]

        linked = client.post(
            f"/api/datasets/{dataset_id}/links",
            json={"taskId": task_b["id"]},
        )
        assert linked.status_code == 200, linked.text

        payload = {
            "datasetIds": [dataset_id],
            "question": "统计行数",
            "taskId": task_b["id"],
            "provider": "deepseek",
        }
        preview = client.post("/api/nl2sql/preview", json=payload)
        assert preview.status_code == 200, preview.text
        assert "dataset_0" in preview.json()["messages"][1]["content"]

        unlinked = client.delete(
            f"/api/datasets/{dataset_id}/links/{task_b['id']}"
        )
        assert unlinked.status_code == 200, unlinked.text

        rejected = client.post("/api/nl2sql/preview", json=payload)
        assert rejected.status_code == 404
        assert rejected.json()["message"] == f"数据集不存在: {dataset_id}"
