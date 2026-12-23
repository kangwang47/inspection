# -*- coding: utf-8 -*-
"""InspectionSuite 全体のバックグラウンド負荷を抑える資源管理器。

目的は最大スループットではなく *前台の応答性* を守ること。

- GUI thread は重い I/O / decode / 大ループを実行しない。
- heavy/background task は共通の単一 worker pool に集約し、複数ツールが
  同時に HDD/CPU を食い尽くさない。
- interactive worker は最大2本。画像の現在表示など、ユーザーが待っている
  処理だけに使う。
- idle worker は1本。画像先読みなどはユーザー操作中・heavy task中は開始しない。
- ユーザー操作直後は heavy task が短く yield し、Qt event loop / 前台 I/O に
  余地を残す。

これはOSのCPU schedulerを置き換えるものではない。各 worker が小さな処理単位で
``report.cooperate()`` を呼ぶことで、過度な瞬時負荷を避けるための協調制御である。
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QThreadPool, Signal

__all__ = ["LoadGovernor", "get_load_governor"]


@dataclass(frozen=True)
class LoadBudget:
    logical_cpus: int
    reserved_for_frontend: int
    interactive_threads: int
    heavy_threads: int
    idle_threads: int


class LoadGovernor(QObject):
    """全ツール共通の軽量 load governor。"""

    heavy_state_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        cpus = max(1, os.cpu_count() or 1)
        reserve = 2 if cpus >= 4 else 1
        # 前台用の余地を必ず残す。interactiveも無制限にはしない。
        interactive = 2 if cpus - reserve >= 2 else 1
        self.budget = LoadBudget(
            logical_cpus=cpus,
            reserved_for_frontend=reserve,
            interactive_threads=interactive,
            heavy_threads=1,
            idle_threads=1,
        )

        self.interactive_pool = QThreadPool()
        self.interactive_pool.setMaxThreadCount(self.budget.interactive_threads)
        self.interactive_pool.setExpiryTimeout(3000)

        self.heavy_pool = QThreadPool()
        self.heavy_pool.setMaxThreadCount(1)
        self.heavy_pool.setExpiryTimeout(3000)

        self.idle_pool = QThreadPool()
        self.idle_pool.setMaxThreadCount(1)
        self.idle_pool.setExpiryTimeout(2000)

        self._lock = threading.RLock()
        self._last_user_activity = 0.0
        self._heavy_count = 0
        self._installed = False

    # ------------------------------------------------------------------
    # UI activity
    # ------------------------------------------------------------------
    def install_on(self, app) -> None:
        if self._installed:
            return
        app.installEventFilter(self)
        self._installed = True

    def eventFilter(self, watched, event):  # noqa: N802
        et = event.type()
        # 単なるhover移動では重処理を止めない。クリック/キー/ホイール/ドラッグ/
        # resizeのような「ユーザーが応答を期待する操作」だけを activity とみなす。
        active_types = {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
            QEvent.Type.TouchBegin,
            QEvent.Type.TouchUpdate,
            QEvent.Type.DragMove,
            QEvent.Type.Resize,
            QEvent.Type.Move,
        }
        if et in active_types:
            self.mark_user_activity()
        return False

    def mark_user_activity(self) -> None:
        with self._lock:
            self._last_user_activity = time.monotonic()

    def user_active(self, within_ms: int = 240) -> bool:
        with self._lock:
            last = self._last_user_activity
        return (time.monotonic() - last) * 1000.0 < max(0, within_ms)

    # ------------------------------------------------------------------
    # heavy/idle arbitration
    # ------------------------------------------------------------------
    def enter(self, workload: str) -> None:
        if workload not in ("heavy", "heavy_io", "compute"):
            return
        emit = False
        with self._lock:
            self._heavy_count += 1
            emit = self._heavy_count == 1
        if emit:
            try:
                self.heavy_state_changed.emit(True)
            except RuntimeError:
                pass

    def leave(self, workload: str) -> None:
        if workload not in ("heavy", "heavy_io", "compute"):
            return
        emit = False
        with self._lock:
            self._heavy_count = max(0, self._heavy_count - 1)
            emit = self._heavy_count == 0
        if emit:
            try:
                self.heavy_state_changed.emit(False)
            except RuntimeError:
                pass

    @property
    def heavy_active(self) -> bool:
        with self._lock:
            return self._heavy_count > 0

    def allow_idle_io(self) -> bool:
        return not self.heavy_active and not self.user_active(260)

    def pool_for(self, workload: str) -> QThreadPool:
        if workload == "interactive":
            return self.interactive_pool
        if workload == "idle":
            return self.idle_pool
        return self.heavy_pool

    def cooperate(self, workload: str = "heavy", *, force: bool = False) -> None:
        """worker側から呼ぶ短いyield。

        heavy taskはユーザー操作直後だけ少し譲る。常時sleepはしないので、ユーザーが
        触っていないときは従来どおり全速で進む。idle taskはより保守的にする。
        """
        if workload == "interactive":
            return
        if workload == "idle":
            if force or self.heavy_active or self.user_active(320):
                time.sleep(0.018)
            return
        if force or self.user_active(220):
            time.sleep(0.008)

    def clear_idle(self) -> None:
        self.idle_pool.clear()

    def wait_for_done(self, msec: int = 1200) -> bool:
        # 1つのpoolに全時間を使わせない。
        each = max(0, int(msec) // 3)
        a = self.interactive_pool.waitForDone(each)
        b = self.heavy_pool.waitForDone(each)
        c = self.idle_pool.waitForDone(each)
        return bool(a and b and c)

    def shutdown_pending(self) -> None:
        self.interactive_pool.clear()
        self.heavy_pool.clear()
        self.idle_pool.clear()


_GOVERNOR: LoadGovernor | None = None


def get_load_governor() -> LoadGovernor:
    global _GOVERNOR
    if _GOVERNOR is None:
        _GOVERNOR = LoadGovernor()
    return _GOVERNOR
