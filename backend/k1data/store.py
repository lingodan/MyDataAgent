from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import threading
import uuid
from pathlib import Path

from .config import Settings
from .errors import ApiException, bad_request, conflict, not_found, service_unavailable
from .models import DatasetMetadata, is_uuid
from .names import duplicate_dataset_name_error, normalize_dataset_name

logger = logging.getLogger("k1data.store")

METADATA_FILE = "metadata.json"
PARQUET_FILE = "data.parquet"
K1_DIR_NAME = "K1-Data"
DEDICATED_STAGING_DIR = ".staging"
UPLOAD_SHA_FILE = "source-sha256.txt"
HASH_CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    """Compute a file SHA-256 by streaming fixed-size chunks."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class DatasetStore:
    """Persistent dataset catalog plus transient upload/staging directories.

    Existing datasets may live in several roots: the default
    ``data_home/datasets`` directory and any number of user-selected
    ``<base>/K1-Data/datasets`` directories. All known roots are scanned on
    startup so switching locations never moves, deletes or hides old data.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.datasets_root = settings.datasets_root
        self.staging_root = settings.staging_root
        self.uploads_root = settings.upload_root
        self._known_roots: set[Path] = {self.datasets_root}
        self._selected_base: Path | None = None
        self._active_datasets_root = self.datasets_root
        self._active_staging_root = self.staging_root
        self._datasets: dict[str, DatasetMetadata] = {}
        self._locations: dict[str, Path] = {}
        self._name_reservations: dict[str, str] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ setup
    def initialize(self) -> None:
        self.datasets_root.mkdir(parents=True, exist_ok=True)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.uploads_root.mkdir(parents=True, exist_ok=True)
        self._load_known_roots()
        self._restore_preference()
        self._clean_own_staging(self.staging_root)
        for root in sorted(self._known_roots):
            if root.name == "datasets" and root.parent.name == K1_DIR_NAME:
                self._clean_custom_staging(root.parent / DEDICATED_STAGING_DIR)
        self.reload()
        self._persist_known_roots()

    @staticmethod
    def paths_for_base(base: Path) -> tuple[Path, Path]:
        """Return (datasets_root, staging_root) for a user-selected base."""

        dedicated = base / K1_DIR_NAME
        return dedicated / "datasets", dedicated / DEDICATED_STAGING_DIR

    @staticmethod
    def _has_dedicated_symlink(base: Path) -> bool:
        """Reject user-selected storage paths containing dedicated symlinks."""

        dedicated = base / K1_DIR_NAME
        datasets = dedicated / "datasets"
        staging = dedicated / DEDICATED_STAGING_DIR
        try:
            return (
                dedicated.is_symlink()
                or datasets.is_symlink()
                or staging.is_symlink()
            )
        except OSError:
            return True

    def _read_settings_doc(self) -> dict[str, object]:
        path = self.settings.settings_path
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("忽略无法读取的偏好设置 %s: %s", path, type(exc).__name__)
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_settings_doc(self, doc: dict[str, object]) -> None:
        path = self.settings.settings_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not doc:
                path.unlink(missing_ok=True)
                return
            temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
            payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(payload)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
            os.replace(temporary, path)
        except OSError as exc:
            raise ApiException(500, "保存本地偏好设置失败，请检查 data_home 是否可写") from exc

    def _load_known_roots(self) -> None:
        path = self.settings.dataset_roots_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("忽略无法读取的数据集目录登记表 %s: %s", path, type(exc).__name__)
            return
        if not isinstance(raw, list):
            return
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            try:
                candidate = Path(item).expanduser().resolve()
            except OSError:
                continue
            self._known_roots.add(candidate)

    def _persist_known_roots(self) -> None:
        path = self.settings.dataset_roots_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            roots = sorted(str(item) for item in self._known_roots)
            temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
            temporary.write_text(
                json.dumps(roots, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, path)
        except OSError as exc:
            logger.warning("无法持久化数据集目录登记表 %s: %s", path, exc)

    def _restore_preference(self) -> None:
        doc = self._read_settings_doc()
        raw_path = doc.get("parquet_dir", doc.get("parquetDir"))
        if not isinstance(raw_path, str) or not raw_path.strip():
            self._selected_base = None
            self._active_datasets_root = self.datasets_root
            self._active_staging_root = self.staging_root
            return
        try:
            base = Path(raw_path).expanduser().resolve()
        except OSError:
            logger.warning("忽略无效的 Parquet 目录偏好")
            self._selected_base = None
            self._active_datasets_root = self.datasets_root
            self._active_staging_root = self.staging_root
            return
        if self._has_dedicated_symlink(base):
            logger.warning("忽略包含符号链接的 Parquet 目录偏好")
            self._selected_base = None
            self._active_datasets_root = self.datasets_root
            self._active_staging_root = self.staging_root
            return
        datasets_root, staging_root = self.paths_for_base(base)
        self._selected_base = base
        self._active_datasets_root = datasets_root
        self._active_staging_root = staging_root
        self._known_roots.add(datasets_root)

    def _clean_own_staging(self, directory: Path) -> None:
        """Clean only the app's own staging directory, never a user folder."""

        if not directory.is_dir():
            return
        try:
            for child in directory.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("无法清理导入暂存目录 %s: %s", directory, exc)

    @staticmethod
    def _is_own_staging_entry(name: str) -> bool:
        if len(name) != 69 or name[36] != "-":
            return False
        dataset_id = name[:36]
        suffix = name[37:]
        if not is_uuid(dataset_id):
            return False
        return all(char in "0123456789abcdef" for char in suffix)

    def _clean_custom_staging(self, directory: Path) -> None:
        """Remove only temp directories this app created inside a user-selected base."""

        if not directory.is_dir():
            return
        try:
            for child in directory.iterdir():
                if child.is_dir() and self._is_own_staging_entry(child.name):
                    shutil.rmtree(child, ignore_errors=True)
        except OSError as exc:
            logger.warning("无法清理自定义位置暂存目录 %s: %s", directory, exc)

    def reload(self) -> None:
        loaded: dict[str, DatasetMetadata] = {}
        locations: dict[str, Path] = {}
        with self._lock:
            roots = sorted(self._known_roots)
        for root in roots:
            if not root.is_dir():
                continue
            try:
                children = sorted(root.iterdir())
            except OSError as exc:
                logger.warning("无法读取数据集根目录 %s: %s", root, exc)
                continue
            for directory in children:
                if not directory.is_dir():
                    continue
                metadata_path = directory / METADATA_FILE
                parquet_path = directory / PARQUET_FILE
                if not metadata_path.is_file() or not parquet_path.is_file():
                    logger.warning("跳过不完整的数据集目录: %s", directory)
                    continue
                try:
                    raw = json.loads(metadata_path.read_text(encoding="utf-8"))
                    metadata = DatasetMetadata.model_validate(raw)
                except (OSError, ValueError, TypeError) as exc:
                    logger.warning("跳过无法读取的数据集 %s: %s", directory, exc)
                    continue
                if metadata.id != directory.name or not is_uuid(metadata.id):
                    logger.warning("跳过 ID 不匹配的数据集目录: %s", directory)
                    continue
                if not metadata.columns:
                    logger.warning("跳过没有字段信息的数据集: %s", directory)
                    continue
                if metadata.id in loaded:
                    logger.warning("跳过重复的数据集 ID %s: %s", metadata.id, directory)
                    continue
                loaded[metadata.id] = metadata
                locations[metadata.id] = directory.resolve()
        with self._lock:
            self._datasets = loaded
            self._locations = locations
        logger.info("从 %d 个目录载入 %d 个数据集", len(roots), len(loaded))

    # --------------------------------------------------------------- storage
    @property
    def selected_base_dir(self) -> Path | None:
        return self._selected_base

    @property
    def current_datasets_root(self) -> Path:
        return self._active_datasets_root

    @property
    def is_default_storage(self) -> bool:
        return self._selected_base is None

    def configure_storage_base(self, base: Path) -> None:
        try:
            base = base.expanduser().resolve()
            if self._has_dedicated_symlink(base):
                raise ApiException(400, "所选目录不能包含符号链接")
            datasets_root, staging_root = self.paths_for_base(base)
            datasets_root.mkdir(parents=True, exist_ok=True)
            staging_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ApiException(400, "所选目录不可写或无法创建") from exc
        with self._lock:
            doc = self._read_settings_doc()
            doc.pop("parquetDir", None)
            doc["parquet_dir"] = str(base)
            self._write_settings_doc(doc)
            self._selected_base = base
            self._active_datasets_root = datasets_root
            self._active_staging_root = staging_root
            self._known_roots.add(datasets_root)
        self.reload()
        self._persist_known_roots()

    def reset_storage_base(self) -> None:
        with self._lock:
            doc = self._read_settings_doc()
            doc.pop("parquet_dir", None)
            doc.pop("parquetDir", None)
            self._write_settings_doc(doc)
            self._selected_base = None
            self._active_datasets_root = self.datasets_root
            self._active_staging_root = self.staging_root
            self._known_roots.add(self.datasets_root)
        self.reload()
        self._persist_known_roots()

    # ----------------------------------------------------------------- catalog
    def list(self) -> list[DatasetMetadata]:
        with self._lock:
            values = [item.model_copy(deep=True) for item in self._datasets.values()]
        values.sort(key=lambda item: item.imported_at, reverse=True)
        return values

    def count(self) -> int:
        with self._lock:
            return len(self._datasets)

    def get(self, dataset_id: str) -> DatasetMetadata:
        with self._lock:
            metadata = self._datasets.get(dataset_id)
            if metadata is None:
                raise not_found(f"数据集不存在: {dataset_id}")
            return metadata.model_copy(deep=True)

    def dataset_dir(self, dataset_id: str) -> Path:
        with self._lock:
            if dataset_id not in self._datasets:
                raise not_found(f"数据集不存在: {dataset_id}")
            location = self._locations.get(dataset_id)
        if location is None:
            location = self.datasets_root / dataset_id
        return location

    def parquet_path(self, dataset_id: str) -> Path:
        return self.dataset_dir(dataset_id) / PARQUET_FILE

    def list_for_scope(
        self, task_id: str | None = None, *, scope: str | None = None
    ) -> list[DatasetMetadata]:
        """List datasets visible to the active task: public + task.

        ``scope="public"`` restricts to public datasets. The legacy unfiltered
        call still returns every dataset so old clients keep working.
        """

        if scope == "public" or (task_id is None and scope is not None):
            return [item for item in self.list() if item.task_id is None]
        if task_id is None:
            return self.list()
        return [
            item
            for item in self.list()
            if item.task_id is None or item.task_id == task_id
        ]

    def assign_task(self, dataset_id: str, task_id: str | None) -> DatasetMetadata:
        with self._lock:
            metadata = self._datasets.get(dataset_id)
            if metadata is None:
                raise not_found(f"数据集不存在: {dataset_id}")
            location = self._locations.get(dataset_id, self.datasets_root / dataset_id)
            updated = metadata.model_copy(update={"task_id": task_id})
            self.write_metadata(location, updated)
            self._datasets[dataset_id] = updated
            self._locations[dataset_id] = location
            return updated.model_copy(deep=True)

    # ---------------------------------------------------------------- uploads
    def upload_dir(self, upload_id: str) -> Path:
        if not is_uuid(upload_id):
            raise bad_request(f"无效的上传 ID: {upload_id}")
        return self.uploads_root / upload_id

    def upload_source_path(self, upload_id: str) -> Path:
        return self.upload_dir(upload_id) / "source.xlsx"

    def upload_file_name(self, upload_id: str) -> str:
        name_file = self.upload_dir(upload_id) / "original-name.txt"
        try:
            if name_file.is_file():
                name = name_file.read_text(encoding="utf-8").strip()
                if name:
                    return name
        except OSError:
            pass
        return "upload.xlsx"

    def write_upload_name(self, upload_id: str, file_name: str) -> None:
        directory = self.upload_dir(upload_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "original-name.txt").write_text(file_name, encoding="utf-8")

    @staticmethod
    def _valid_sha256(value: str) -> bool:
        return len(value) == 64 and all(char in "0123456789abcdef" for char in value)

    def write_upload_sha256(self, upload_id: str, value: str) -> None:
        directory = self.upload_dir(upload_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / UPLOAD_SHA_FILE).write_text(value.lower(), encoding="utf-8")

    def upload_source_sha256(self, upload_id: str) -> str:
        directory = self.upload_dir(upload_id)
        hash_path = directory / UPLOAD_SHA_FILE
        try:
            if hash_path.is_file():
                stored = hash_path.read_text(encoding="utf-8").strip().lower()
                if self._valid_sha256(stored):
                    return stored
        except OSError:
            pass
        source = self.upload_source_path(upload_id)
        try:
            value = sha256_file(source)
        except OSError as exc:
            raise not_found("上传文件不存在或已清理，请重新上传") from exc
        try:
            self.write_upload_sha256(upload_id, value)
        except OSError as exc:
            logger.warning("无法保存上传文件哈希 %s: %s", upload_id, exc)
        return value

    def has_upload(self, upload_id: str) -> bool:
        try:
            return self.upload_source_path(upload_id).is_file()
        except Exception:  # noqa: BLE001 - invalid IDs simply mean no upload
            return False

    def delete_upload(self, upload_id: str) -> None:
        try:
            self.delete_tree(self.upload_dir(upload_id))
        except Exception as exc:  # noqa: BLE001 - invalid IDs are ignored
            logger.warning("无法清理上传 %s: %s", upload_id, exc)

    # ---------------------------------------------------------------- staging
    def create_staging(self, dataset_id: str) -> Path:
        if not is_uuid(dataset_id):
            raise bad_request(f"无效的数据集 ID: {dataset_id}")
        if self._selected_base is not None and self._has_dedicated_symlink(
            self._selected_base
        ):
            raise service_unavailable("所选 Parquet 目录包含符号链接，无法写入暂存文件")
        staging_root = self._active_staging_root
        try:
            staging_root.mkdir(parents=True, exist_ok=True)
            directory = staging_root / f"{dataset_id}-{uuid.uuid4().hex}"
            directory.mkdir(parents=True, exist_ok=False)
            return directory
        except OSError as exc:
            raise service_unavailable(
                "无法创建暂存目录，请检查所选 Parquet 目录是否可写"
            ) from exc

    def write_metadata(self, staging: Path, metadata: DatasetMetadata) -> None:
        target = staging / METADATA_FILE
        temporary = staging / f"{METADATA_FILE}.tmp"
        payload = metadata.model_dump(by_alias=True, mode="json")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, target)

    @staticmethod
    def _copy_across_filesystems(staging: Path, target_root: Path) -> Path:
        """Safely publish a staging directory when rename crosses devices."""

        temporary = target_root / f".k1-publish-{uuid.uuid4().hex}.tmp"
        try:
            shutil.copytree(staging, temporary)
            return temporary
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _taken_name_keys_locked(self) -> set[str]:
        keys = {
            normalize_dataset_name(item.name) for item in self._datasets.values()
        }
        keys.update(self._name_reservations.values())
        return keys

    def reserve_dataset_name(self, name: str, owner: str) -> str:
        """Atomically reserve a normalized dataset name for a pending write."""

        key = normalize_dataset_name(name)
        with self._lock:
            taken = self._taken_name_keys_locked()
            if key in taken:
                raise duplicate_dataset_name_error(name, taken)
            self._name_reservations[owner] = key
            return key

    def release_dataset_name(self, owner: str | None) -> None:
        if not owner:
            return
        with self._lock:
            self._name_reservations.pop(owner, None)

    def publish(
        self,
        staging: Path,
        metadata: DatasetMetadata,
        *,
        name_owner: str | None = None,
    ) -> DatasetMetadata:
        if not is_uuid(metadata.id):
            raise bad_request(f"无效的数据集 ID: {metadata.id}")
        with self._lock:
            if self._selected_base is not None and self._has_dedicated_symlink(
                self._selected_base
            ):
                raise service_unavailable("所选 Parquet 目录包含符号链接，无法发布数据集")
            catalog_keys = {
                normalize_dataset_name(item.name) for item in self._datasets.values()
            }
            reservation_keys = {
                key
                for owner, key in self._name_reservations.items()
                if owner != name_owner
            }
            name_key = normalize_dataset_name(metadata.name)
            if name_key in catalog_keys or name_key in reservation_keys:
                raise duplicate_dataset_name_error(
                    metadata.name, catalog_keys | set(self._name_reservations.values())
                )
            target_root = self._active_datasets_root
            try:
                target_root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise service_unavailable(
                    "无法写入所选 Parquet 目录，请检查目录权限"
                ) from exc
            final = target_root / metadata.id
            if final.exists() or metadata.id in self._datasets:
                raise conflict(f"数据集 ID 已存在: {metadata.id}")
            self.write_metadata(staging, metadata)
            moved = False
            try:
                os.rename(staging, final)
                moved = True
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
            if not moved:
                temporary = self._copy_across_filesystems(staging, target_root)
                try:
                    if final.exists():
                        raise conflict(f"数据集 ID 已存在: {metadata.id}")
                    os.rename(temporary, final)
                except Exception:
                    shutil.rmtree(temporary, ignore_errors=True)
                    raise
                shutil.rmtree(staging, ignore_errors=True)
            location = final.resolve()
            self._datasets[metadata.id] = metadata.model_copy(deep=True)
            self._locations[metadata.id] = location
            self._known_roots.add(target_root.resolve())
            if name_owner is not None:
                self._name_reservations.pop(name_owner, None)
        self._persist_known_roots()
        return metadata.model_copy(deep=True)

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def delete_tree(path: Path | None) -> None:
        if path is None or not path.exists():
            return
        shutil.rmtree(path, ignore_errors=True)
