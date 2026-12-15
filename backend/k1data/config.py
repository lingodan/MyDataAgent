from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"环境变量 {name} 必须是整数，当前为 {raw!r}") from exc
    if value < minimum:
        raise RuntimeError(f"环境变量 {name} 不能小于 {minimum}")
    if maximum is not None and value > maximum:
        raise RuntimeError(f"环境变量 {name} 不能大于 {maximum}")
    return value


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (Path.cwd() / candidate).resolve()
    return candidate


def _absolute(path: Path) -> Path:
    return path.expanduser().resolve()


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime configuration. All paths are absolute once resolved."""

    data_home: Path
    upload_root: Path
    frontend_dist: Path = field(default_factory=lambda: REPO_ROOT / "frontend" / "dist")
    query_timeout_seconds: int = 8
    query_max_rows: int = 200
    query_max_page_size: int = 1000
    preview_rows: int = 50
    import_concurrency: int = 1
    import_queue_capacity: int = 20
    max_upload_bytes: int = 100 * 1024 * 1024
    max_columns: int = 512
    max_sheets: int = 200
    max_datasets_per_query: int = 5
    max_sql_length: int = 20_000
    models_config_path: Path = field(
        default_factory=lambda: REPO_ROOT / "config" / "models.local.toml"
    )
    # Optional explicit directory for private UI overrides (API keys). When
    # unset it is derived outside the project/iCloud tree in production and
    # inside the temporary data_home for isolated test/custom paths.
    private_config_dir: Path | None = None
    cors_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_home", _absolute(self.data_home))
        object.__setattr__(self, "upload_root", _absolute(self.upload_root))
        object.__setattr__(self, "frontend_dist", _absolute(self.frontend_dist))
        object.__setattr__(self, "models_config_path", _absolute(self.models_config_path))
        if self.private_config_dir is not None:
            object.__setattr__(
                self, "private_config_dir", _absolute(self.private_config_dir)
            )

    @property
    def datasets_root(self) -> Path:
        return self.data_home / "datasets"

    @property
    def staging_root(self) -> Path:
        return self.data_home / "staging"

    @property
    def settings_path(self) -> Path:
        """Preference file persisted under data_home (non-secret)."""

        return self.data_home / "settings.json"

    @property
    def dataset_roots_path(self) -> Path:
        return self.data_home / "dataset_roots.json"

    @property
    def resolved_private_config_dir(self) -> Path:
        """Directory for private AI overrides containing API keys.

        Never defaults to the project or iCloud checkout. Tests and custom
        runs that point data_home/models config at temporary paths stay fully
        isolated there rather than reading or writing the real user profile.
        """

        if self.private_config_dir is not None:
            return _absolute(self.private_config_dir)
        env_value = os.environ.get("K1_PRIVATE_CONFIG_DIR")
        if env_value and env_value.strip():
            return _absolute(Path(env_value))
        if not _is_within(self.data_home, REPO_ROOT):
            return _absolute(self.data_home / "private")
        if not _is_within(self.models_config_path, REPO_ROOT):
            return _absolute(self.models_config_path.parent / ".k1data-private")
        return _absolute(Path.home() / ".config" / "k1-data")

    @property
    def ai_overrides_path(self) -> Path:
        return self.resolved_private_config_dir / "ai_settings.json"

    @classmethod
    def from_env(cls, **overrides: object) -> Settings:
        """Build settings from K1_* environment variables plus explicit overrides."""

        default_upload = Path(tempfile.gettempdir()) / "k1-data" / f"uploads-{os.getpid()}"
        values: dict[str, object] = {
            "data_home": _env_path("K1_DATA_HOME", REPO_ROOT / "data"),
            "upload_root": _env_path("K1_UPLOAD_ROOT", default_upload),
            "frontend_dist": _env_path("K1_FRONTEND_DIST", REPO_ROOT / "frontend" / "dist"),
            "query_timeout_seconds": _env_int("K1_QUERY_TIMEOUT_SECONDS", 8, maximum=300),
            "query_max_rows": _env_int("K1_QUERY_MAX_ROWS", 200, maximum=10_000),
            "query_max_page_size": _env_int("K1_QUERY_MAX_PAGE_SIZE", 1000, maximum=50_000),
            "preview_rows": _env_int("K1_PREVIEW_ROWS", 50, maximum=1_000),
            "import_concurrency": _env_int("K1_IMPORT_CONCURRENCY", 1, maximum=16),
            "import_queue_capacity": _env_int("K1_IMPORT_QUEUE", 20, maximum=1_000),
            "max_upload_bytes": _env_int("K1_MAX_UPLOAD_MB", 100, maximum=2_048) * 1024 * 1024,
            "max_columns": _env_int("K1_MAX_COLUMNS", 512, maximum=16_384),
            "max_sheets": _env_int("K1_MAX_SHEETS", 200, maximum=2_000),
            "models_config_path": _env_path(
                "K1_MODELS_CONFIG", REPO_ROOT / "config" / "models.local.toml"
            ),
        }
        raw_private = os.environ.get("K1_PRIVATE_CONFIG_DIR")
        if raw_private and raw_private.strip():
            values["private_config_dir"] = _env_path(
                "K1_PRIVATE_CONFIG_DIR", Path.home() / ".config" / "k1-data"
            )
        raw_origins = os.environ.get("K1_CORS_ORIGINS")
        if raw_origins:
            values["cors_origins"] = tuple(
                origin.strip() for origin in raw_origins.split(",") if origin.strip()
            )
        values.update(overrides)
        # Drop any explicit None overrides so dataclass defaults survive.
        values = {key: value for key, value in values.items() if value is not None}
        return cls(**values)  # type: ignore[arg-type]

    def with_overrides(self, **overrides: object) -> Settings:
        return replace(self, **overrides)  # type: ignore[arg-type]
