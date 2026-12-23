# -*- coding: utf-8 -*-
"""重い処理をUIスレッドから追い出す共通バックグラウンド実行器。

V4.3では全ツールが勝手に ``QThreadPool.globalInstance()`` を食い尽くさないよう、
``core.load_governor`` の有限poolへ集約した。既定のBackgroundTaskはheavy扱いで
同時1本。前台のQt event loop / 画像表示 / OS I/Oに必ず余地を残す。
"""
from __future__ import annotations

import threading
import time
import traceback
import weakref
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal

from .load_governor import get_load_governor

__all__ = ["BackgroundTask", "cancel_all_tasks", "wait_for_global_tasks"]

_ACTIVE_TASKS = weakref.WeakSet()


class _Signals(QObject):
    progress = Signal(str)
    finished_ok = Signal(object)
    failed = Signal(str, str)


class _Reporter:
    """進捗報告 + cancel + 協調yield。

    進捗signalは最大約10Hzに節流する。大量ファイル処理で数千回signalを飛ばして
    GUI threadを逆に詰まらせないため。
    """

    def __init__(self, signals: _Signals, stop_event: threading.Event, workload: str):
        self._signals = signals
        self._stop_event = stop_event
        self._workload = workload
        self._last_emit = 0.0
        self._pending_text: str | None = None

    def __call__(self, text: str) -> None:
        self._pending_text = str(text)
        now = time.monotonic()
        if now - self._last_emit >= 0.10:
            self.flush()
        self.cooperate()

    def flush(self) -> None:
        if self._pending_text is None:
            return
        text = self._pending_text
        self._pending_text = None
        self._last_emit = time.monotonic()
        try:
            self._signals.progress.emit(text)
        except RuntimeError:
            pass

    def cooperate(self, *, force: bool = False) -> None:
        get_load_governor().cooperate(self._workload, force=force)

    @property
    def cancelled(self) -> bool:
        return self._stop_event.is_set()

    @property
    def is_running(self) -> bool:
        """start済みかつ完了signal未受信の間だけTrue。

        UI側が ``task is not None`` だけで判定すると、完了済みオブジェクトが
        残った場合に次の操作を永久にブロックするため、状態を明示する。
        """
        return self._started and not self._done

    @property
    def is_finished(self) -> bool:
        return self._done


class _Runner(QRunnable):
    def __init__(self, signals: _Signals, func, args, kwargs,
                 stop_event: threading.Event, workload: str):
        super().__init__()
        self.setAutoDelete(True)
        self._signals = signals
        self._func = func
        self._args = args
        self._kwargs = kwargs
        self._stop_event = stop_event
        self._workload = workload

    def run(self) -> None:  # pragma: no cover - スレッド実行
        governor = get_load_governor()
        governor.enter(self._workload)
        report = _Reporter(self._signals, self._stop_event, self._workload)
        try:
            result = self._func(report, *self._args, **self._kwargs)
            report.flush()
        except Exception as exc:
            report.flush()
            try:
                self._signals.failed.emit(str(exc), traceback.format_exc())
            except RuntimeError:
                pass
            return
        finally:
            governor.leave(self._workload)
        try:
            self._signals.finished_ok.emit(result)
        except RuntimeError:
            pass


class BackgroundTask(QObject):
    """1回きりのバックグラウンド処理。

    workload:
      - ``heavy`` / ``heavy_io`` (既定): 全アプリで同時1本。
      - ``interactive``: ユーザーが直接待つ軽い処理。最大2本。
      - ``idle``: 先読み等。heavy中/操作中は原則使わない。
    """

    progress = Signal(str)
    finished_ok = Signal(object)
    failed = Signal(str, str)

    def __init__(self, func: Callable[..., Any], *args, parent: QObject | None = None,
                 workload: str = "heavy", **kwargs):
        super().__init__(parent)
        self._signals = _Signals(self)
        self._signals.progress.connect(self.progress.emit)
        self._signals.finished_ok.connect(self.finished_ok.emit)
        self._signals.failed.connect(self.failed.emit)
        self._stop_event = threading.Event()
        self._workload = workload
        self._runner = _Runner(
            self._signals, func, args, kwargs, self._stop_event, workload)
        self._started = False
        self._done = False
        self._signals.finished_ok.connect(self._mark_done)
        self._signals.failed.connect(lambda *_: self._mark_done())

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        _ACTIVE_TASKS.add(self)
        get_load_governor().pool_for(self._workload).start(self._runner)

    def _mark_done(self, *_args) -> None:
        self._done = True
        try:
            _ACTIVE_TASKS.discard(self)
        except Exception:
            pass

    def cancel(self) -> None:
        self._stop_event.set()

    @property
    def cancelled(self) -> bool:
        return self._stop_event.is_set()

    @property
    def is_running(self) -> bool:
        """start済みかつ完了signal未受信の間だけTrue。

        UI側が ``task is not None`` だけで判定すると、完了済みオブジェクトが
        残った場合に次の操作を永久にブロックするため、状態を明示する。
        """
        return self._started and not self._done

    @property
    def is_finished(self) -> bool:
        return self._done


def cancel_all_tasks() -> None:
    for task in list(_ACTIVE_TASKS):
        try:
            task.cancel()
        except RuntimeError:
            pass
    get_load_governor().shutdown_pending()


def wait_for_global_tasks(msec: int = 1200) -> bool:
    return get_load_governor().wait_for_done(max(0, int(msec)))
