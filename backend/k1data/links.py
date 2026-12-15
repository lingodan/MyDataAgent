from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass

from .config import Settings
from .errors import bad_request
from .models import DatasetMetadata, is_uuid
from .timeutil import utc_now_iso

logger = logging.getLogger("k1data.links")

LINKS_FILE = "links.json"


@dataclass(frozen=True, slots=True)
class DatasetLink:
    dataset_id: str
    task_id: str | None
    created_at: str

    def as_dict(self) -> dict[str, object]:
        return {
            "datasetId": self.dataset_id,
            "taskId": self.task_id,
            "createdAt": self.created_at,
        }


class DatasetLinkStore:
    """Persistent many-to-many dataset references (pins) independent of ownership."""

    def __init__(self, settings: Settings) -> None:
        self.path = settings.data_home / LINKS_FILE
        self._links: dict[tuple[str, str | None], DatasetLink] = {}
        self._lock = threading.RLock()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._reload()

    def _reload(self) -> None:
        loaded: dict[tuple[str, str | None], DatasetLink] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, list):
                    raise TypeError("links.json 必须是数组")
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    dataset_id = str(item.get("datasetId") or item.get("dataset_id") or "")
                    if not is_uuid(dataset_id):
                        continue
                    raw_task = item.get("taskId", item.get("task_id"))
                    task_id: str | None
                    if raw_task is None or raw_task == "":
                        task_id = None
                    elif isinstance(raw_task, str) and is_uuid(raw_task.strip()):
                        task_id = raw_task.strip()
                    else:
                        continue
                    created_at = str(item.get("createdAt") or item.get("created_at") or utc_now_iso())
                    loaded[(dataset_id, task_id)] = DatasetLink(
                        dataset_id=dataset_id,
                        task_id=task_id,
                        created_at=created_at,
                    )
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("跳过无法读取的数据集引用文件 %s: %s", self.path, exc)
        with self._lock:
            self._links = loaded

    def _persist(self) -> None:
        payload = [
            link.as_dict()
            for link in sorted(
                self._links.values(),
                key=lambda item: (item.created_at, item.dataset_id, item.task_id or ""),
            )
        ]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    # ------------------------------------------------------------------ queries
    def list(self, dataset_id: str | None = None) -> list[DatasetLink]:
        with self._lock:
            values = list(self._links.values())
        if dataset_id is not None:
            values = [item for item in values if item.dataset_id == dataset_id]
        values.sort(key=lambda item: (item.created_at, item.dataset_id, item.task_id or ""))
        return values

    def links_for(self, dataset_id: str) -> list[DatasetLink]:
        return self.list(dataset_id)

    def linked_task_ids(self, dataset_id: str) -> list[str]:
        seen: list[str] = []
        for link in self.links_for(dataset_id):
            if link.task_id is not None and link.task_id not in seen:
                seen.append(link.task_id)
        return seen

    def public_linked(self, dataset_id: str) -> bool:
        return any(link.task_id is None for link in self.links_for(dataset_id))

    def is_linked(self, dataset_id: str, task_id: str | None) -> bool:
        with self._lock:
            return (dataset_id, task_id) in self._links

    def is_visible(self, dataset: DatasetMetadata, task_id: str | None) -> bool:
        """Whether ``dataset`` is visible in ``task_id`` (``None`` = public scope)."""

        if dataset.task_id is None:
            return True
        if task_id is not None and dataset.task_id == task_id:
            return True
        if self.public_linked(dataset.id):
            return True
        return bool(task_id is not None and self.is_linked(dataset.id, task_id))

    def enrich(self, dataset: DatasetMetadata) -> DatasetMetadata:
        return dataset.model_copy(
            update={
                "linked_task_ids": self.linked_task_ids(dataset.id),
                "linked_public": self.public_linked(dataset.id),
            }
        )

    # ------------------------------------------------------------------ mutations
    def add(self, dataset_id: str, task_id: str | None) -> DatasetLink:
        if not is_uuid(dataset_id):
            raise bad_request(f"无效的数据集 ID: {dataset_id}")
        if task_id is not None and not is_uuid(task_id):
            raise bad_request(f"无效的任务 ID: {task_id}")
        key = (dataset_id, task_id)
        with self._lock:
            existing = self._links.get(key)
            if existing is not None:
                return existing
            link = DatasetLink(
                dataset_id=dataset_id,
                task_id=task_id,
                created_at=utc_now_iso(),
            )
            self._links[key] = link
            self._persist()
            return link

    def remove(self, dataset_id: str, task_id: str | None) -> bool:
        if not is_uuid(dataset_id):
            raise bad_request(f"无效的数据集 ID: {dataset_id}")
        if task_id is not None and not is_uuid(task_id):
            raise bad_request(f"无效的任务 ID: {task_id}")
        key = (dataset_id, task_id)
        with self._lock:
            if key not in self._links:
                return False
            del self._links[key]
            self._persist()
            return True
