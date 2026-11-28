"""上报单存储。

刻意用 JSON 文件而不是数据库：单机演示、数据量以百计，
SQLite 会引入 schema 迁移和并发写入的额外话题，JSON 落盘肉眼可查、
出问题能直接打开看——现场调试时这个性质比性能重要。

写入采用「写临时文件 + 原子替换」，避免演示中途断电/强杀导致文件半截损坏。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from app.config import settings
from app.models import Report

_LOCK = threading.RLock()


class ReportStore:
    """进程内 + 文件落盘的上报单仓库。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings.db_path
        self._reports: dict[str, Report] = {}
        self.load()

    # ---------------------------------------------------------------- 落盘
    def load(self) -> None:
        with _LOCK:
            if not self.path.exists():
                self._reports = {}
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                # 文件损坏时不阻塞启动，改名留证后从空开始
                broken = self.path.with_suffix(".broken.json")
                try:
                    self.path.replace(broken)
                except OSError:
                    pass
                self._reports = {}
                return

            self._reports = {}
            for item in raw if isinstance(raw, list) else []:
                try:
                    r = Report.model_validate(item)
                    self._reports[r.report_id] = r
                except Exception:  # noqa: BLE001 —— 单条坏数据不该拖垮整个加载
                    continue

    def _flush(self) -> None:
        """原子写入。调用方需已持有 _LOCK。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = [r.model_dump(mode="json") for r in self._reports.values()]
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- 接口
    def save(self, report: Report) -> Report:
        with _LOCK:
            self._reports[report.report_id] = report
            self._flush()
        return report

    def get(self, report_id: str) -> Report | None:
        with _LOCK:
            return self._reports.get(report_id)

    def list_recent(self, limit: int = 50) -> list[Report]:
        with _LOCK:
            items = sorted(
                self._reports.values(), key=lambda r: r.created_at, reverse=True
            )
            return items[:limit]

    def count(self) -> int:
        with _LOCK:
            return len(self._reports)

    def clear(self) -> None:
        with _LOCK:
            self._reports = {}
            self._flush()


_store: ReportStore | None = None


def get_store() -> ReportStore:
    global _store
    if _store is None:
        _store = ReportStore()
    return _store
