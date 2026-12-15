from __future__ import annotations

import errno
import json
import os
import stat
import time
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from k1data.config import REPO_ROOT, Settings
from k1data.main import create_app
from k1data.models import ColumnSpec, DatasetMetadata
from k1data.nl2sql import ModelHttpRequest, ModelHttpResponse
from k1data.timeutil import utc_now_iso

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class FakeTransport:
    def __init__(self, finish: str) -> None:
        self.finish = finish
        self.requests: list[ModelHttpRequest] = []

    def __call__(self, request: ModelHttpRequest) -> ModelHttpResponse:
        self.requests.append(request)
        return completion(self.finish)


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


def write_workbook(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "数据"
    sheet.append(["姓名", "金额"])
    sheet.append(["张三", 10])
    sheet.append(["李四", 20])
    workbook.save(path)
    return path


def import_synthetic(
    client: TestClient, tmp_path: Path, name: str = "合成数据"
) -> str:
    source = write_workbook(tmp_path / f"{name}.xlsx")
    with source.open("rb") as handle:
        uploaded = client.post(
            "/api/uploads", files={"file": (source.name, handle, XLSX_MIME)}
        )
    assert uploaded.status_code == 200, uploaded.text
    submitted = client.post(
        "/api/imports",
        json={
            "uploadId": uploaded.json()["uploadId"],
            "sheetName": "数据",
            "datasetName": name,
            "columnTypes": {"金额": "decimal"},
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


def save_query_result(client: TestClient, dataset_id: str, name: str) -> str:
    response = client.post(
        "/api/queries/save",
        json={
            "datasetIds": [dataset_id],
            "sql": "SELECT 姓名, 金额 FROM dataset_0",
            "name": name,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def query_count(client: TestClient, dataset_id: str) -> int:
    response = client.post(
        "/api/queries",
        json={
            "datasetIds": [dataset_id],
            "sql": "SELECT COUNT(*) AS n FROM dataset_0",
        },
    )
    assert response.status_code == 200, response.text
    return int(response.json()["rows"][0][0])


def test_parquet_directory_routes_new_data_and_keeps_old_data(
    settings: Settings, tmp_path: Path, monkeypatch
) -> None:
    store_a = tmp_path / "store-a"
    store_b = tmp_path / "store-b"
    store_a.mkdir()
    store_b.mkdir()
    keep_a = store_a / "user-file.txt"
    keep_a.write_text("不要清理用户文件", encoding="utf-8")
    keep_b = store_b / "other" / "keep.txt"
    keep_b.parent.mkdir()
    keep_b.write_text("其他目录内容", encoding="utf-8")

    with TestClient(create_app(settings)) as client:
        state = client.get("/api/settings")
        assert state.status_code == 200, state.text
        body = state.json()
        assert body["parquet"]["currentDir"] == str(settings.datasets_root)
        assert body["parquet"]["usingDefault"] is True
        assert body["parquet"]["writable"] is True
        assert body["ai"]["enabled"] is False
        assert body["ai"]["override"] is None
        assert body["ai"]["privacyNotes"]

        default_id = import_synthetic(client, tmp_path, "默认位置")

        relative = client.put("/api/settings/parquet", json={"directory": "relative/dir"})
        assert relative.status_code == 400
        assert not (tmp_path / "relative").exists()

        not_dir = tmp_path / "not-a-dir.txt"
        not_dir.write_text("x", encoding="utf-8")
        bad_file = client.put("/api/settings/parquet", json={"directory": str(not_dir)})
        assert bad_file.status_code == 400

        locked = tmp_path / "locked"
        locked.mkdir()
        try:
            os.chmod(locked, 0o555)
            denied = client.put(
                "/api/settings/parquet", json={"directory": str(locked)}
            )
            assert denied.status_code == 400
            assert "不可写" in denied.json()["message"]
        finally:
            os.chmod(locked, 0o755)

        saved_a = client.put(
            "/api/settings/parquet", json={"directory": str(store_a)}
        )
        assert saved_a.status_code == 200, saved_a.text
        saved_a_body = saved_a.json()
        assert saved_a_body["selectedBaseDir"] == str(store_a.resolve())
        assert saved_a_body["currentDir"] == str(
            (store_a / "K1-Data" / "datasets").resolve()
        )
        assert saved_a_body["usingDefault"] is False
        assert saved_a_body["writable"] is True
        pref = json.loads(settings.settings_path.read_text(encoding="utf-8"))
        assert pref["parquet_dir"] == str(store_a.resolve())

        a_one = import_synthetic(client, tmp_path, "位置A导入")
        a_two = save_query_result(client, a_one, "位置A保存")
        a_dir = store_a / "K1-Data" / "datasets"
        assert (a_dir / a_one / "data.parquet").is_file()
        assert (a_dir / a_two / "data.parquet").is_file()
        assert not (settings.datasets_root / a_one).exists()
        assert keep_a.read_text(encoding="utf-8") == "不要清理用户文件"
        assert (store_a / "K1-Data" / ".staging").is_dir()
        assert list((store_a / "K1-Data" / ".staging").iterdir()) == []

        saved_b = client.put(
            "/api/settings/parquet", json={"directory": str(store_b)}
        )
        assert saved_b.status_code == 200, saved_b.text
        b_one = import_synthetic(client, tmp_path, "位置B导入")
        b_dir = store_b / "K1-Data" / "datasets"
        assert (b_dir / b_one / "data.parquet").is_file()

        all_ids = {item["id"] for item in client.get("/api/datasets").json()}
        assert {default_id, a_one, a_two, b_one} <= all_ids
        for dataset_id in (default_id, a_one, a_two, b_one):
            assert query_count(client, dataset_id) == 2

        # Switching back to A routes new data there without touching B.
        again_a = client.put(
            "/api/settings/parquet", json={"directory": str(store_a)}
        )
        assert again_a.status_code == 200, again_a.text
        a_three = import_synthetic(client, tmp_path, "位置A再次导入")
        assert (a_dir / a_three / "data.parquet").is_file()
        assert (b_dir / b_one / "data.parquet").is_file()
        assert not (a_dir / b_one).exists()
        assert keep_a.read_text(encoding="utf-8") == "不要清理用户文件"
        assert keep_b.read_text(encoding="utf-8") == "其他目录内容"

        # Cross-filesystem rename fallback stages privately and cleans only its own temp.
        store = client.app.state.store
        dataset_id = "22222222-2222-4222-8222-222222222222"
        staging = store.create_staging(dataset_id)
        (staging / "data.parquet").write_bytes(b"PAR1-cross-fs")
        metadata = DatasetMetadata(
            id=dataset_id,
            name="跨文件系统",
            source_file_name="synthetic.xlsx",
            sheet_name="数据",
            row_count=1,
            imported_at=utc_now_iso(),
            columns=[ColumnSpec(name="姓名", type="text")],
        )
        real_rename = os.rename

        def cross_device_rename(source: object, target: object) -> None:
            if Path(source) == staging:
                raise OSError(errno.EXDEV, "cross-device link")
            real_rename(source, target)  # type: ignore[arg-type]

        monkeypatch.setattr("k1data.store.os.rename", cross_device_rename)
        store.publish(staging, metadata)
        monkeypatch.undo()
        cross_dir = a_dir / dataset_id
        assert (cross_dir / "data.parquet").read_bytes() == b"PAR1-cross-fs"
        assert not staging.exists()
        assert not list(a_dir.glob(".k1-publish-*.tmp"))
        assert keep_a.read_text(encoding="utf-8") == "不要清理用户文件"
        assert any(item["id"] == dataset_id for item in client.get("/api/datasets").json())

    # Restart: preference and all previous locations remain readable.
    with TestClient(create_app(settings)) as restarted:
        state = restarted.get("/api/settings").json()
        assert state["parquet"]["selectedBaseDir"] == str(store_a.resolve())
        ids = {item["id"] for item in restarted.get("/api/datasets").json()}
        assert {default_id, a_one, a_two, a_three, b_one, dataset_id} <= ids
        assert query_count(restarted, b_one) == 2
        assert query_count(restarted, default_id) == 2
        assert keep_a.read_text(encoding="utf-8") == "不要清理用户文件"
        assert keep_b.read_text(encoding="utf-8") == "其他目录内容"
        # New imports after restart still follow the persisted selected location.
        a_four = import_synthetic(restarted, tmp_path, "重启后导入")
        assert (a_dir / a_four / "data.parquet").is_file()

        reset = restarted.post("/api/settings/parquet/reset")
        assert reset.status_code == 200, reset.text
        assert reset.json()["usingDefault"] is True
        assert reset.json()["currentDir"] == str(settings.datasets_root)
        after_reset = import_synthetic(restarted, tmp_path, "重置后导入")
        assert (settings.datasets_root / after_reset / "data.parquet").is_file()
        ids_after = {item["id"] for item in restarted.get("/api/datasets").json()}
        assert {a_four, b_one, dataset_id, after_reset} <= ids_after
        assert query_count(restarted, a_four) == 2
        assert keep_a.read_text(encoding="utf-8") == "不要清理用户文件"
        assert keep_b.read_text(encoding="utf-8") == "其他目录内容"
        if settings.settings_path.is_file():
            pref_after = json.loads(settings.settings_path.read_text(encoding="utf-8"))
            assert "parquet_dir" not in pref_after


TOML_PROVIDERS = """
default_provider = "toml_only"

[providers.toml_only]
label = "TOML Provider"
base_url = "https://toml.example.test/v1"
model = "toml-model"
api_key = "sk-toml-only-secret"
timeout_seconds = 4
"""


def test_ai_settings_security_masking_and_immediate_runtime_use(
    settings: Settings, tmp_path: Path, caplog
) -> None:
    config_path = tmp_path / "models.local.toml"
    config_path.write_text(TOML_PROVIDERS, encoding="utf-8")
    original_toml = config_path.read_text(encoding="utf-8")
    private_dir = tmp_path / "private-settings"
    runtime_settings = settings.with_overrides(
        models_config_path=config_path,
        private_config_dir=private_dir,
    )
    assert not str(runtime_settings.resolved_private_config_dir).startswith(
        str(REPO_ROOT) + os.sep
    )

    old_key = "sk-ui-deepseek-secret-111"
    new_key = "sk-new-host-secret-222"
    with TestClient(create_app(runtime_settings)) as client:
        initial = client.get("/api/settings").json()["ai"]
        assert initial["override"] is None
        assert initial["defaultProvider"] == "toml_only"
        assert initial["providers"][0]["source"] == "toml"
        assert initial["tomlConfigured"] is True
        assert initial["enabled"] is True

        dataset_id = import_synthetic(client, tmp_path, "AI合成")

        saved = client.put(
            "/api/settings/ai",
            json={
                "provider": "deepseek",
                "baseUrl": "https://api.deepseek.com",
                "model": "deepseek-chat",
                "apiKey": old_key,
                "defaultProvider": "deepseek",
            },
        )
        assert saved.status_code == 200, saved.text
        saved_text = saved.text
        assert old_key not in saved_text
        assert "sk-" not in saved_text
        saved_body = saved.json()
        assert saved_body["overrideEnabled"] is True
        assert saved_body["override"]["hasApiKey"] is True
        assert saved_body["override"]["apiKeyMasked"] == "••••••••"
        assert saved_body["defaultProvider"] == "deepseek"
        by_id = {item["id"]: item for item in saved_body["providers"]}
        assert by_id["deepseek"]["source"] == "ui"
        assert by_id["deepseek"]["available"] is True
        assert by_id["toml_only"]["source"] == "toml"
        assert config_path.read_text(encoding="utf-8") == original_toml

        private_file = private_dir / "ai_settings.json"
        assert private_file.is_file()
        assert stat.S_IMODE(private_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(private_file.stat().st_mode) == 0o600
        assert old_key in private_file.read_text(encoding="utf-8")

        # Config status updates immediately without a restart.
        nl_config = client.get("/api/nl2sql/config").json()
        assert nl_config["defaultProvider"] == "deepseek"
        assert {item["id"]: item for item in nl_config["providers"]}["deepseek"][
            "model"
        ] == "deepseek-chat"
        analysis_config = client.get("/api/analysis/config").json()
        assert analysis_config["defaultProvider"] == "deepseek"

        fake = FakeTransport("SELECT COUNT(*) AS n FROM dataset_0")
        client.app.state.nl2sql_service.transport = fake
        generated = client.post(
            "/api/nl2sql/generate",
            json={"datasetIds": [dataset_id], "question": "统计行数"},
        )
        assert generated.status_code == 200, generated.text
        sent = fake.requests[-1]
        assert sent.url == "https://api.deepseek.com/chat/completions"
        assert sent.headers["Authorization"] == f"Bearer {old_key}"
        assert json.loads(sent.body)["model"] == "deepseek-chat"

        # AI analysis and person report reuse the updated provider immediately.
        analysis_transport = FakeTransport("综合分析结果")
        client.app.state.analysis_service.transport = analysis_transport
        analysis = client.post(
            "/api/analysis/generate",
            json={
                "datasetIds": [dataset_id],
                "question": "金额分布如何？",
            },
        )
        assert analysis.status_code == 200, analysis.text
        assert analysis_transport.requests[-1].url == (
            "https://api.deepseek.com/chat/completions"
        )
        assert analysis_transport.requests[-1].headers["Authorization"] == (
            f"Bearer {old_key}"
        )
        assert json.loads(analysis_transport.requests[-1].body)["model"] == (
            "deepseek-chat"
        )

        report_transport = FakeTransport("人员报告综合解读")
        client.app.state.analysis_service.transport = report_transport
        report = client.post(
            "/api/analysis/report/generate",
            json={
                "datasetId": dataset_id,
                "personKey": "姓名",
                "textFields": ["姓名"],
                "strategy": {
                    "name": "测试策略",
                    "groups": [{"name": "张", "keywords": ["张"]}],
                },
                "question": "总结",
            },
        )
        assert report.status_code == 200, report.text
        assert report_transport.requests[-1].url == (
            "https://api.deepseek.com/chat/completions"
        )
        assert report_transport.requests[-1].headers["Authorization"] == (
            f"Bearer {old_key}"
        )

        # Same endpoint + new model keeps the stored key.
        updated = client.put(
            "/api/settings/ai",
            json={
                "provider": "deepseek",
                "baseUrl": "https://api.deepseek.com/",
                "model": "deepseek-updated",
                "defaultProvider": "deepseek",
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["override"]["hasApiKey"] is True
        assert old_key not in updated.text

        # Changing endpoint without a new key is rejected and never leaks the old key.
        changed_without_key = client.put(
            "/api/settings/ai",
            json={
                "provider": "deepseek",
                "baseUrl": "https://attacker.example.test/v1",
                "model": "deepseek-updated",
                "defaultProvider": "deepseek",
            },
        )
        assert changed_without_key.status_code == 400
        assert old_key not in changed_without_key.text
        assert "sk-" not in changed_without_key.text
        current = client.get("/api/settings").json()["ai"]
        assert {p["id"]: p for p in current["providers"]}["deepseek"]["baseUrl"] == (
            "https://api.deepseek.com"
        )

        # New endpoint requires a new key, then uses only the new key without a restart.
        changed_with_key = client.put(
            "/api/settings/ai",
            json={
                "provider": "deepseek",
                "baseUrl": "https://new-host.example.test/v1",
                "model": "deepseek-updated",
                "apiKey": new_key,
                "defaultProvider": "deepseek",
            },
        )
        assert changed_with_key.status_code == 200, changed_with_key.text
        assert new_key not in changed_with_key.text
        raw_private = private_file.read_text(encoding="utf-8")
        assert new_key in raw_private
        assert old_key not in raw_private
        assert old_key not in json.dumps(client.get("/api/settings").json())
        fake.finish = "SELECT 1 AS n"
        generated_new = client.post(
            "/api/nl2sql/generate",
            json={"datasetIds": [dataset_id], "question": "统计行数"},
        )
        assert generated_new.status_code == 200, generated_new.text
        assert fake.requests[-1].url == (
            "https://new-host.example.test/v1/chat/completions"
        )
        assert fake.requests[-1].headers["Authorization"] == f"Bearer {new_key}"

        # Endpoint URL must be https or localhost HTTP.
        for bad_url in (
            "http://api.example.test/v1",
            "ftp://localhost/v1",
            "https://user:pass@example.test/v1",
            "https://example.test/v1?x=1",
        ):
            rejected = client.put(
                "/api/settings/ai",
                json={
                    "provider": "custom",
                    "providerId": "custom",
                    "baseUrl": bad_url,
                    "model": "m",
                    "apiKey": "sk-should-not-leak-333",
                    "defaultProvider": "custom",
                },
            )
            assert rejected.status_code == 400, bad_url
            assert "sk-should-not-leak-333" not in rejected.text
        local = client.put(
            "/api/settings/ai",
            json={
                "provider": "custom",
                "providerId": "local_llm",
                "baseUrl": "http://localhost:11434/v1",
                "model": "local-model",
                "apiKey": "sk-local-444",
                "defaultProvider": "local_llm",
            },
        )
        assert local.status_code == 200, local.text
        assert "sk-local-444" not in local.text
        local_provider = {
            item["id"]: item for item in local.json()["providers"]
        }["local_llm"]
        assert local_provider["available"] is True
        assert local_provider["source"] == "ui"

        # Malformed requests never echo submitted keys in responses or logs.
        caplog.clear()
        malformed = client.put(
            "/api/settings/ai",
            json={
                "provider": "deepseek",
                "baseUrl": 123,
                "model": "m",
                "apiKey": "sk-malformed-555",
            },
        )
        assert malformed.status_code == 400
        assert "sk-malformed-555" not in malformed.text
        bad_json = client.put(
            "/api/settings/ai",
            content='{"provider": "deepseek", "apiKey": "sk-bad-json-666"',
            headers={"Content-Type": "application/json"},
        )
        assert bad_json.status_code == 400
        assert "sk-bad-json-666" not in bad_json.text
        assert "sk-malformed-555" not in caplog.text
        assert "sk-bad-json-666" not in caplog.text
        assert "sk-local-444" not in caplog.text

        # Cross-origin settings writes are rejected; same-origin/local dev is allowed.
        for path, method, payload in (
            ("/api/settings/ai", "PUT", {"enabled": False}),
            ("/api/settings/parquet", "PUT", {"directory": str(tmp_path / "x")}),
            ("/api/settings/ai/disable", "POST", None),
        ):
            kwargs: dict[str, object] = {
                "headers": {"Origin": "https://evil.example.test"}
            }
            if payload is not None:
                kwargs["json"] = payload
            response = client.request(method, path, **kwargs)
            assert response.status_code == 403, (path, response.text)
        assert "sk-local-444" not in caplog.text
        dev_origin = client.put(
            "/api/settings/ai",
            json={"enabled": False},
            headers={"Origin": "http://localhost:5173"},
        )
        assert dev_origin.status_code == 200, dev_origin.text
        assert dev_origin.json()["overrideEnabled"] is False
        # Disabling keeps TOML effective and preserves TOML file untouched.
        assert dev_origin.json()["defaultProvider"] == "toml_only"
        assert {p["id"] for p in dev_origin.json()["providers"]} == {"toml_only"}
        assert config_path.read_text(encoding="utf-8") == original_toml

        # Re-enable, then clear the key explicitly.
        reenabled = client.put(
            "/api/settings/ai",
            json={
                "provider": "custom",
                "providerId": "local_llm",
                "baseUrl": "http://localhost:11434/v1",
                "model": "local-model",
                "defaultProvider": "local_llm",
            },
            headers={"Origin": "http://testserver"},
        )
        assert reenabled.status_code == 200, reenabled.text
        assert reenabled.json()["override"]["hasApiKey"] is True
        cleared_key = client.delete("/api/settings/ai/key")
        assert cleared_key.status_code == 200, cleared_key.text
        assert cleared_key.json()["override"]["hasApiKey"] is False
        assert cleared_key.json()["override"]["apiKeyMasked"] is None
        cleared_file = json.loads(private_file.read_text(encoding="utf-8"))
        assert "api_key" not in cleared_file
        assert local_provider["available"] is True

        # Clearing UI override restores TOML exactly.
        cleared = client.delete("/api/settings/ai")
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["override"] is None
        assert cleared.json()["overrideEnabled"] is False
        assert cleared.json()["defaultProvider"] == "toml_only"
        assert not private_file.exists()
        assert config_path.read_text(encoding="utf-8") == original_toml
        toml_only = {
            item["id"]: item for item in cleared.json()["providers"]
        }["toml_only"]
        assert toml_only["available"] is True
        assert "sk-toml-only-secret" not in cleared.text
        toml_generate = client.post(
            "/api/nl2sql/generate",
            json={"datasetIds": [dataset_id], "question": "统计行数"},
        )
        assert toml_generate.status_code == 200, toml_generate.text
        assert fake.requests[-1].url == (
            "https://toml.example.test/v1/chat/completions"
        )
        assert fake.requests[-1].headers["Authorization"] == (
            "Bearer sk-toml-only-secret"
        )
        assert old_key not in caplog.text
        assert new_key not in caplog.text
        assert "sk-local-444" not in caplog.text
        assert "sk-toml-only-secret" not in caplog.text


def test_private_config_default_stays_outside_project(tmp_path: Path) -> None:
    production_like = Settings(
        data_home=REPO_ROOT / "data",
        upload_root=tmp_path / "uploads",
        frontend_dist=tmp_path / "dist",
        models_config_path=REPO_ROOT / "config" / "models.local.toml",
    )
    private_dir = production_like.resolved_private_config_dir
    assert not str(private_dir).startswith(str(REPO_ROOT) + os.sep)
    isolated = Settings(
        data_home=tmp_path / "data",
        upload_root=tmp_path / "uploads",
        frontend_dist=tmp_path / "dist",
        models_config_path=tmp_path / "models.local.toml",
    )
    assert str(isolated.resolved_private_config_dir).startswith(
        str(tmp_path.resolve()) + os.sep
    )
