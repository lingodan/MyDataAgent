#!/usr/bin/env python3
"""Generate synthetic .xlsx fixtures. No real business data is used."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from k1data.fixtures import generate_fixtures


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 K1-Data 合成 Excel 数据")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "fixtures",
        help="输出目录（默认 ./fixtures）",
    )
    parser.add_argument(
        "--extra-rows",
        type=int,
        default=0,
        help="在固定 5 行之外追加的合成续保行数",
    )
    args = parser.parse_args()
    paths = generate_fixtures(args.out, extra_rows=args.extra_rows)
    for name, path in paths.items():
        print(f"{name.upper()}={path.resolve()}")
    print("全部为合成数据，仅用于本地验收。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
