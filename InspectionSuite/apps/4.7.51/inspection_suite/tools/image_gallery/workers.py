# -*- coding: utf-8 -*-
from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from .core import iter_supported_files, make_preview_png_bytes, read_image_metadata


class ImportSignals(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)
    failed = Signal(str)


class ImportWorker(QRunnable):
    def __init__(self, roots: list[str], recursive: bool = True, excluded_roots: list[str] | None = None):
        super().__init__()
        self.roots = roots
        self.recursive = recursive
        self.excluded_roots = list(excluded_roots or [])
        self.signals = ImportSignals()

    @Slot()
    def run(self) -> None:
        try:
            paths = list(iter_supported_files(self.roots, recursive=self.recursive, excluded_roots=self.excluded_roots))
            total = len(paths)
            records = []
            for i, path in enumerate(paths, start=1):
                try:
                    records.append(read_image_metadata(path))
                except Exception:
                    pass
                if i == 1 or i == total or i % 10 == 0:
                    self.signals.progress.emit(i, total, path)
            self.signals.finished.emit(records)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class ThumbnailSignals(QObject):
    finished = Signal(str, int, bytes)
    failed = Signal(str, int, str)


class ThumbnailWorker(QRunnable):
    def __init__(self, path: str, request_size: int):
        super().__init__()
        self.path = path
        self.request_size = request_size
        self.signals = ThumbnailSignals()

    @Slot()
    def run(self) -> None:
        try:
            data = make_preview_png_bytes(self.path, self.request_size)
            self.signals.finished.emit(self.path, self.request_size, data)
        except Exception as exc:
            self.signals.failed.emit(self.path, self.request_size, str(exc))
