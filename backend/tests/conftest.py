from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from k1data.config import Settings
from k1data.fixtures import generate_fixtures
from k1data.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_home=tmp_path / "data",
        upload_root=tmp_path / "uploads",
        frontend_dist=tmp_path / "dist",
        query_timeout_seconds=5,
        query_max_rows=5,
        preview_rows=3,
        models_config_path=tmp_path / "models.local.toml",
    )


@pytest.fixture
def client(settings: Settings):
    from fastapi.testclient import TestClient

    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def fixture_files(tmp_path: Path) -> dict[str, Path]:
    return generate_fixtures(tmp_path / "fixtures")
