from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

RENEWAL_HEADERS = [
    "机构编码",
    "客户姓名",
    "保单号",
    "保费金额",
    "生效日期",
    "手机号",
    "续保标志",
    "折后保费",
]

INSTITUTION_HEADERS = ["机构编码", "机构名称", "区域"]

BASE_RENEWALS: list[list[object]] = [
    ["A001", "张三", "P001", 1200.50, date(2024, 1, 15), "0013800000001", "是", 1080.45],
    ["A001", "李四", "P002", 800.00, date(2024, 2, 1), "0013800000002", "否", 720.00],
    ["A002", "王五", "P003", 1500.25, date(2024, 3, 10), None, "是", 1350.225],
    ["A003", "赵六", "P004", "990.00", "2024/4/1", "0013800000004", "是", 891.00],
    ["A002", "钱七", "P005", 300.10, date(2024, 5, 6), "0013800000005", "否", 270.09],
]

INSTITUTIONS: list[list[str]] = [
    ["A001", "华东一部", "华东"],
    ["A002", "华南二部", "华南"],
    ["A003", "华北三部", "华北"],
]


def _extra_renewals(count: int) -> list[list[object]]:
    rows: list[list[object]] = []
    for index in range(count):
        institution = INSTITUTIONS[index % len(INSTITUTIONS)][0]
        amount = 100 + (index % 900) + (index % 100) / 100
        rows.append(
            [
                institution,
                f"合成客户{index + 1:04d}",
                f"P{1000 + index}",
                round(amount, 2),
                date(2024, 1, 1) + timedelta(days=index % 360),
                f"00138{index:08d}"[-13:],
                "是" if index % 2 == 0 else "否",
                round(amount * 0.9, 3),
            ]
        )
    return rows


def _write_renewals(path: Path, extra_rows: int) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "续保明细"
    worksheet.append(RENEWAL_HEADERS)
    rows = list(BASE_RENEWALS)
    if extra_rows:
        rows.extend(_extra_renewals(extra_rows))
    for index, row in enumerate(rows):
        worksheet.append(row)
        if index == 2:
            # A fully blank row exercises sparse/empty-row handling.
            worksheet.append([None] * len(RENEWAL_HEADERS))

    notes = workbook.create_sheet("说明")
    notes.append(["项目", "内容"])
    notes.append(["数据集", "合成续保明细"])
    notes.append(["用途", "K1-Data 验收"])
    notes.append(["数据声明", "全部为合成数据，不含真实业务信息"])
    workbook.save(path)
    workbook.close()


def _write_institutions(path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "机构"
    worksheet.append(INSTITUTION_HEADERS)
    for row in INSTITUTIONS:
        worksheet.append(row)
    workbook.save(path)
    workbook.close()


def generate_fixtures(
    out_dir: Path,
    extra_rows: int = 0,
) -> dict[str, Path]:
    """Generate fully synthetic Chinese workbooks for demos and tests."""

    out_dir.mkdir(parents=True, exist_ok=True)
    renewals = out_dir / "renewals.xlsx"
    institutions = out_dir / "institutions.xlsx"
    _write_renewals(renewals, max(0, extra_rows))
    _write_institutions(institutions)
    return {"renewals": renewals, "institutions": institutions}


def write_bad_amount_workbook(path: Path) -> Path:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "续保明细"
    worksheet.append(["机构编码", "保费金额"])
    worksheet.append(["A001", "abc"])
    workbook.save(path)
    workbook.close()
    return path


def write_uncached_formula_workbook(path: Path) -> Path:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "续保明细"
    worksheet.append(["数值", "计算结果"])
    worksheet.append([2, "=A2*3"])
    workbook.save(path)
    workbook.close()
    return path


def write_non_xlsx(path: Path) -> Path:
    path.write_bytes(b"this is not an xlsx file")
    return path
