from __future__ import annotations

from k1data.config import Settings
from k1data.store import DatasetStore


def test_custom_staging_user_sentinel_survives_restart(tmp_path) -> None:
    settings = Settings(
        data_home=tmp_path / "data",
        upload_root=tmp_path / "uploads",
        frontend_dist=tmp_path / "dist",
        query_timeout_seconds=5,
        query_max_rows=5,
        preview_rows=3,
        models_config_path=tmp_path / "models.local.toml",
    )
    custom_base = tmp_path / "custom"
    store = DatasetStore(settings)
    store.initialize()
    store.configure_storage_base(custom_base)

    custom_staging = custom_base / "K1-Data" / ".staging"
    sentinel = custom_staging / "user-sentinel.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    restarted = DatasetStore(settings)
    restarted.initialize()

    assert restarted.selected_base_dir == custom_base.resolve()
    assert restarted.current_datasets_root == custom_base / "K1-Data" / "datasets"
    assert sentinel.read_text(encoding="utf-8") == "keep me"
