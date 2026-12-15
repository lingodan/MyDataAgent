from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from pathlib import Path

from .config import Settings
from .errors import bad_request, conflict, not_found
from .links import DatasetLinkStore
from .models import TaskCreateRequest, TaskInfo
from .timeutil import utc_now_iso

logger = logging.getLogger("k1data.tasks")

TASKS_FILE = "tasks.json"


class TaskStore:
    """Persistent, single-user organizational task catalog."""

    def __init__(self, settings: Settings) -> None:
        self.path = settings.data_home / TASKS_FILE
        self._tasks: dict[str, TaskInfo] = {}
        self._lock = threading.RLock()
        self.links = DatasetLinkStore(settings)

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._reload()
        self.links.initialize()

    def _reload(self) -> None:
        loaded: dict[str, TaskInfo] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for item in raw:
                    task = TaskInfo.model_validate(item)
                    if uuid.UUID(task.id):
                        loaded[task.id] = task
            except (OSError, ValueError, TypeError) as exc:
                logger.warning("跳过无法读取的任务目录 %s: %s", self.path, exc)
        with self._lock:
            self._tasks = loaded

    def _persist(self) -> None:
        payload = [
            task.model_dump(mode="json", by_alias=True)
            for task in sorted(self._tasks.values(), key=lambda item: item.created_at)
        ]
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def list(self) -> list[TaskInfo]:
        with self._lock:
            items = [item.model_copy(deep=True) for item in self._tasks.values()]
        items.sort(key=lambda item: item.created_at)
        return items

    def get(self, task_id: str) -> TaskInfo:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise not_found(f"任务不存在: {task_id}")
            return task.model_copy(deep=True)

    def exists(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._tasks

    def validate_reference(self, task_id: str | None) -> str | None:
        if task_id is None:
            return None
        try:
            task = self.get(task_id)
        except Exception as exc:  # noqa: BLE001 - normalize invalid IDs to 400
            if getattr(exc, "status_code", None) == 404:
                raise bad_request(f"任务不存在: {task_id}") from exc
            raise
        return task.id

    def create(self, request: TaskCreateRequest) -> TaskInfo:
        with self._lock:
            for existing in self._tasks.values():
                if existing.name.casefold() == request.name.casefold():
                    raise conflict(f"任务名称已存在: {request.name}")
            now = utc_now_iso()
            task = TaskInfo(
                id=str(uuid.uuid4()),
                name=request.name,
                created_at=now,
            )
            self._tasks[task.id] = task
            self._persist()
            return task.model_copy(deep=True)
