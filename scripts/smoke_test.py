#!/usr/bin/env python3
"""Repeatable HTTP end-to-end smoke test for K1-Data.

Starts a real uvicorn process against a temporary data home, generates
synthetic workbooks, exercises every API path over HTTP, restarts the server
to prove Parquet persistence, and cleans up afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from k1data.fixtures import (
    generate_fixtures,
    write_bad_amount_workbook,
    write_uncached_formula_workbook,
)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class SmokeFailure(AssertionError):
    pass


def check(condition: object, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def pass_line(message: str) -> None:
    print(f"PASS  {message}", flush=True)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict | list | None]:
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(
        base_url + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body) if body else None
        except json.JSONDecodeError:
            parsed = {"message": body.decode("utf-8", errors="replace")}
        return exc.code, parsed


def http_upload(base_url: str, path: Path) -> tuple[int, dict]:
    boundary = "----k1data" + uuid.uuid4().hex
    file_bytes = path.read_bytes()
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
        f"Content-Type: {XLSX_MIME}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    body = head + file_bytes + tail
    request = urllib.request.Request(
        base_url + "/api/uploads",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"message": raw.decode("utf-8", errors="replace")}
        return exc.code, parsed


class Server:
    def __init__(self, base: Path, env: dict[str, str], port: int) -> None:
        self.base = base
        self.env = env
        self.port = port
        self.log_path = base / "server.log"
        self.process: subprocess.Popen[bytes] | None = None
        self.log_handle = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.log_handle = self.log_path.open("ab")
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "k1data.main:app",
                "--app-dir",
                str(BACKEND_ROOT),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_ROOT),
            env=self.env,
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise SmokeFailure(
                    "uvicorn 提前退出:\n" + self.log_tail()
                )
            try:
                status, body = http_json(self.url, "GET", "/api/health", timeout=2)
                if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
                    pass_line(f"server ready on {self.url}")
                    return
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                pass
            time.sleep(0.2)
        raise SmokeFailure("等待 API 启动超时:\n" + self.log_tail())

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        self.process = None
        if self.log_handle is not None:
            self.log_handle.close()
            self.log_handle = None

    def restart(self) -> None:
        self.stop()
        self.start()

    def log_tail(self, lines: int = 80) -> str:
        try:
            content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "(no server log)"
        return "\n".join(content[-lines:])


def poll_import(base_url: str, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        status, body = http_json(base_url, "GET", f"/api/imports/{job_id}")
        check(status == 200 and isinstance(body, dict), f"读取导入状态失败: {status} {body}")
        last = body  # type: ignore[assignment]
        if last["status"] in {"succeeded", "failed"}:
            return last
        time.sleep(0.05)
    raise SmokeFailure(f"导入任务超时: {job_id} last={last}")


def submit_import(
    base_url: str,
    upload_id: str,
    sheet_name: str,
    dataset_name: str,
    column_types: dict[str, str] | None = None,
) -> dict:
    status, body = http_json(
        base_url,
        "POST",
        "/api/imports",
        {
            "uploadId": upload_id,
            "sheetName": sheet_name,
            "datasetName": dataset_name,
            "columnTypes": column_types or {},
        },
    )
    check(status == 202 and isinstance(body, dict), f"提交导入失败: {status} {body}")
    return poll_import(base_url, body["id"])


def run_smoke(base: Path) -> None:
    fixtures = generate_fixtures(base / "fixtures")
    env = os.environ.copy()
    env.update(
        {
            "K1_DATA_HOME": str(base / "data"),
            "K1_UPLOAD_ROOT": str(base / "uploads"),
            "K1_FRONTEND_DIST": str(base / "no-frontend"),
            "K1_QUERY_MAX_ROWS": "5",
            "K1_PREVIEW_ROWS": "3",
            "K1_QUERY_TIMEOUT_SECONDS": "2",
            "K1_IMPORT_CONCURRENCY": "1",
            "PYTHONUNBUFFERED": "1",
        }
    )
    server = Server(base, env, free_port())
    server.start()
    try:
        status, health = http_json(server.url, "GET", "/api/health")
        check(status == 200 and health["status"] == "ok", f"健康检查失败: {health}")
        check(health["limits"]["queryMaxRows"] == 5, "限额未生效")
        pass_line("health + limits")

        status, renewal_upload = http_upload(server.url, fixtures["renewals"])
        check(status == 200, f"上传续保文件失败: {status} {renewal_upload}")
        check(
            [sheet["name"] for sheet in renewal_upload["sheets"]] == ["续保明细", "说明"],
            f"工作表列表错误: {renewal_upload['sheets']}",
        )
        check(
            renewal_upload["sheets"][0]["headers"][:4]
            == ["机构编码", "客户姓名", "保单号", "保费金额"],
            "中文表头错误",
        )
        pass_line("upload + multi-sheet inspection")

        status, institution_upload = http_upload(server.url, fixtures["institutions"])
        check(status == 200, f"上传机构文件失败: {status} {institution_upload}")

        renewals = submit_import(
            server.url,
            renewal_upload["uploadId"],
            "续保明细",
            "合成续保明细",
            {"保费金额": "decimal", "生效日期": "date", "折后保费": "decimal"},
        )
        check(renewals["status"] == "succeeded", f"续保导入失败: {renewals}")
        check(renewals["rowCount"] == 5, f"续保行数错误: {renewals['rowCount']}")
        check(renewals["elapsedMs"] >= 0, "elapsedMs 缺失")
        pass_line(f"async typed import (rows={renewals['rowCount']})")

        institutions = submit_import(
            server.url,
            institution_upload["uploadId"],
            "机构",
            "合成机构",
        )
        check(institutions["status"] == "succeeded", f"机构导入失败: {institutions}")
        check(institutions["rowCount"] == 3, f"机构行数错误: {institutions['rowCount']}")
        pass_line("second dataset import")

        status, datasets = http_json(server.url, "GET", "/api/datasets")
        check(status == 200 and len(datasets) == 2, f"数据集列表错误: {datasets}")
        metadata = next(item for item in datasets if item["id"] == renewals["datasetId"])
        check(metadata["columns"][3] == {"name": "保费金额", "type": "decimal"}, "字段类型丢失")
        check(metadata["importedAt"].endswith("Z"), "时间戳格式错误")
        pass_line("dataset catalog + typed metadata")

        status, detail = http_json(
            server.url, "GET", f"/api/datasets/{renewals['datasetId']}"
        )
        check(status == 200, f"预览失败: {detail}")
        preview = detail["preview"]
        check(preview["truncated"] is True, "预览截断标记错误")
        check(len(preview["rows"]) == 3, "预览行数错误")
        check(preview["rows"][0][5] == "0013800000001", "前导零丢失")
        check(preview["rows"][2][5] is None, "空值未保留为 NULL")
        check(preview["rows"][0][3] == "1200.5", "金额精度/格式错误")
        check(preview["rows"][0][4] == "2024-01-15", "日期格式错误")
        pass_line("dataset preview (leading zero, NULL, decimal, date)")

        status, aggregate = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"]],
                "sql": (
                    "SELECT 机构编码, COUNT(*) AS 保单数, SUM(保费金额) AS 总保费 "
                    "FROM dataset_0 GROUP BY 机构编码 ORDER BY 机构编码"
                ),
            },
        )
        check(status == 200, f"聚合查询失败: {aggregate}")
        check(
            aggregate["rows"]
            == [["A001", 2, "2000.5"], ["A002", 2, "1800.35"], ["A003", 1, "990"]],
            f"聚合结果错误: {aggregate['rows']}",
        )
        pass_line("real DuckDB aggregation")

        status, joined = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"], institutions["datasetId"]],
                "sql": (
                    "SELECT i.机构名称, COUNT(*) AS 保单数, SUM(r.保费金额) AS 总保费 "
                    "FROM dataset_0 r JOIN dataset_1 i ON r.机构编码 = i.机构编码 "
                    "GROUP BY i.机构名称, i.机构编码 ORDER BY i.机构编码"
                ),
            },
        )
        check(status == 200, f"关联查询失败: {joined}")
        check(
            joined["rows"]
            == [["华东一部", 2, "2000.5"], ["华南二部", 2, "1800.35"], ["华北三部", 1, "990"]],
            f"关联结果错误: {joined['rows']}",
        )
        check(joined["tables"][1]["view"] == "dataset_1", "数据集视图映射错误")
        pass_line("real DuckDB two-dataset JOIN")

        status, parsed = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"]],
                "sql": "SELECT 生效日期, 保费金额 FROM dataset_0 WHERE 保单号 = 'P004'",
            },
        )
        check(status == 200 and parsed["rows"] == [["2024-04-01", "990"]], f"字符串转换失败: {parsed}")
        pass_line("string date/decimal conversion")

        status, limited = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"]],
                "sql": "SELECT i FROM range(20) t(i) ORDER BY i",
            },
        )
        check(status == 200, f"限额查询失败: {limited}")
        check(len(limited["rows"]) == 5 and limited["truncated"] is True, "行数上限未生效")
        pass_line("bounded row limit + truncation flag")

        rejected = [
            "INSERT INTO dataset_0 VALUES ('A001')",
            "SELECT * FROM read_parquet('/etc/passwd')",
            "SELECT 1; SELECT 2",
            "SELECT * FROM dataset_0 -- comment",
            "SELECT * FROM duckdb_settings()",
            "SELECT * FROM query('SELECT 1')",
        ]
        for sql in rejected:
            status, body = http_json(
                server.url,
                "POST",
                "/api/queries",
                {"datasetIds": [renewals["datasetId"]], "sql": sql},
            )
            check(status == 400, f"应拒绝的 SQL 未拒绝 ({status}): {sql} -> {body}")
        pass_line("read-only SQL guard")

        started = time.monotonic()
        status, timeout_body = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"]],
                "sql": "SELECT SUM(i) FROM range(100000000000) t(i)",
            },
            timeout=30,
        )
        elapsed = time.monotonic() - started
        check(status == 504, f"查询超时未生效: {status} {timeout_body}")
        check(elapsed < 10, f"超时取消耗时过长: {elapsed:.2f}s")
        pass_line(f"query timeout enforced ({elapsed:.2f}s)")

        bad = write_bad_amount_workbook(base / "bad-amount.xlsx")
        status, bad_upload = http_upload(server.url, bad)
        check(status == 200, f"上传坏类型文件失败: {bad_upload}")
        bad_status = submit_import(
            server.url,
            bad_upload["uploadId"],
            "续保明细",
            "坏类型",
            {"保费金额": "decimal"},
        )
        check(bad_status["status"] == "failed", f"坏类型导入应失败: {bad_status}")
        check(bad_status["cell"] == "B2", f"错误单元格错误: {bad_status['cell']}")
        check(bad_status["row"] == 2 and bad_status["column"] == 2, "错误行列错误")
        check("保费金额" in bad_status["message"], "错误消息缺少字段名")
        pass_line("cell-level type error (B2, row 2, column 2)")

        retry = submit_import(
            server.url,
            bad_upload["uploadId"],
            "续保明细",
            "文本重试",
            {"保费金额": "text"},
        )
        check(retry["status"] == "succeeded", f"失败后重试失败: {retry}")
        pass_line("retry with same upload after failure")

        formula = write_uncached_formula_workbook(base / "formula.xlsx")
        status, formula_upload = http_upload(server.url, formula)
        check(status == 200, f"上传公式文件失败: {formula_upload}")
        formula_status = submit_import(
            server.url,
            formula_upload["uploadId"],
            "续保明细",
            "公式",
            {"计算结果": "integer"},
        )
        check(formula_status["status"] == "failed", f"无缓存公式应失败: {formula_status}")
        check(formula_status["cell"] == "B2", f"公式错误单元格错误: {formula_status['cell']}")
        check("公式没有缓存结果" in formula_status["message"], "公式错误消息错误")
        pass_line("uncached formula rejected at B2")

        status, datasets_after = http_json(server.url, "GET", "/api/datasets")
        check(status == 200, "重启前数据集列表失败")
        count_before = len(datasets_after)
        check(count_before == 3, f"失败导入污染了数据集列表: {count_before}")

        server.restart()
        status, datasets_after = http_json(server.url, "GET", "/api/datasets")
        check(status == 200 and len(datasets_after) == count_before, "重启后数据集丢失")
        status, persisted = http_json(
            server.url,
            "POST",
            "/api/queries",
            {
                "datasetIds": [renewals["datasetId"]],
                "sql": "SELECT COUNT(*) AS n FROM dataset_0",
            },
        )
        check(status == 200 and persisted["rows"] == [[5]], f"重启后 Parquet 查询失败: {persisted}")
        pass_line("server restart + Parquet persistence")

        print(
            f"\nSMOKE TEST PASSED  datasets={count_before}  base={base}",
            flush=True,
        )
    finally:
        server.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="K1-Data API end-to-end smoke test")
    parser.add_argument(
        "--keep",
        action="store_true",
        help="保留临时数据目录和服务器日志",
    )
    parser.add_argument(
        "--workdir",
        type=Path,
        default=None,
        help="指定临时工作目录（默认使用系统临时目录）",
    )
    args = parser.parse_args()
    if args.workdir is not None:
        base = args.workdir.resolve()
        base.mkdir(parents=True, exist_ok=True)
        cleanup = False
    else:
        base = Path(tempfile.mkdtemp(prefix="k1data-smoke-"))
        cleanup = not args.keep
    try:
        run_smoke(base)
        return 0
    except Exception:  # noqa: BLE001 - report any smoke failure
        print("\nSMOKE TEST FAILED\n", file=sys.stderr)
        traceback.print_exc()
        return 1
    finally:
        if cleanup:
            shutil.rmtree(base, ignore_errors=True)
        else:
            print(f"kept: {base}")


if __name__ == "__main__":
    raise SystemExit(main())
