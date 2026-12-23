# -*- coding: utf-8 -*-
"""Idle viewport image prefetch controller.

The detail table itself is deliberately *not* lazy-loaded: CSV/OK-NG/detail rows
remain fully available for fast scrolling.  This controller only observes the
final resting viewport and uses otherwise-idle time to warm its images.

Rules:
- scrolling/dragging the table never starts image I/O;
- every viewport movement invalidates queued background work immediately;
- after a short idle period, rows actually visible are warmed first;
- after a longer idle period, the hot window expands to three times the current
  visible detail window: one viewport before + current viewport + one viewport
  after (edge-compensated);
- the expansion is capped forever; leaving the screen idle cannot walk through
  the whole dataset.
"""
from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import QObject, QPoint, QTimer

from .load_governor import get_load_governor


class ViewportPrefetchController(QObject):
    def __init__(
        self,
        table,
        loader,
        paths_for_proxy_row: Callable[[int], Iterable[str]],
        size_provider: Callable[[], tuple[int, int]],
        parent=None,
        visible_delay_ms: int = 300,
        expanded_delay_ms: int = 500,
        window_multiplier: int = 3,
        max_visible_rows: int = 64,
    ):
        super().__init__(parent or table)
        self.table = table
        self.loader = loader
        self.paths_for_proxy_row = paths_for_proxy_row
        self.size_provider = size_provider
        self.window_multiplier = max(1, int(window_multiplier))
        # Safety fallback only.  When indexAt() succeeds we use the actual
        # viewport row count, so the prefetch amount follows the real window.
        self.max_visible_rows = max(1, int(max_visible_rows))
        self._last_scroll = table.verticalScrollBar().value()
        self._direction = 0

        self._visible_timer = self._timer(visible_delay_ms, self._prefetch_visible)
        self._expanded_timer = self._timer(expanded_delay_ms, self._prefetch_expanded)

        bar = table.verticalScrollBar()
        bar.valueChanged.connect(self._on_scroll)
        # Model/filter/layout changes can move the viewport without a wheel event.
        bar.rangeChanged.connect(lambda *_: self.schedule())

    def _timer(self, interval: int, callback):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(max(1, int(interval)))
        timer.timeout.connect(callback)
        return timer

    def schedule(self) -> None:
        """Invalidate old warming and arm idle timers.  No image I/O occurs here."""
        self.loader.cancel_prefetch()
        self._visible_timer.start()
        self._expanded_timer.start()

    def _on_scroll(self, value: int) -> None:
        get_load_governor().mark_user_activity()
        self._direction = 1 if value > self._last_scroll else (-1 if value < self._last_scroll else 0)
        self._last_scroll = value
        # Critical path: cancel/retime only.  Do not inspect rows or construct paths.
        self.schedule()

    def visible_rows(self) -> list[int]:
        model = self.table.model()
        if model is None or model.rowCount() <= 0:
            return []
        vp = self.table.viewport()
        top = self.table.indexAt(QPoint(1, 1))
        bottom = self.table.indexAt(QPoint(1, max(1, vp.height() - 2)))
        first = top.row() if top.isValid() else 0
        last = bottom.row() if bottom.isValid() else min(model.rowCount() - 1, first + self.max_visible_rows - 1)
        if last < first:
            first, last = last, first
        # With a valid bottom index this is the real viewport size.  The cap is
        # only a defensive guard for pathological/custom views.
        if last - first + 1 > self.max_visible_rows:
            last = first + self.max_visible_rows - 1
        return list(range(first, min(model.rowCount(), last + 1)))

    def expanded_rows(self) -> list[int]:
        """Return a bounded hot window of roughly multiplier × visible rows.

        For multiplier=3 this is normally:
            [one viewport before] + [visible viewport] + [one viewport after]
        Near the start/end of the model, the missing side is compensated on the
        other side so the total row count remains close to 3× whenever possible.
        """
        visible = self.visible_rows()
        model = self.table.model()
        if not visible or model is None:
            return []

        count = model.rowCount()
        first, last = visible[0], visible[-1]
        visible_count = len(visible)
        target = min(count, max(visible_count, visible_count * self.window_multiplier))
        extra = max(0, target - visible_count)

        # Split the extra rows around the current window.  Odd extras bias one
        # row in the last scroll direction, but total size is unchanged.
        before_need = extra // 2
        after_need = extra - before_need
        if self._direction < 0 and extra % 2:
            before_need, after_need = after_need, before_need

        start = max(0, first - before_need)
        end = min(count, last + 1 + after_need)  # exclusive

        # Compensate at dataset edges to keep the requested total size.
        current = end - start
        if current < target:
            deficit = target - current
            grow_before = min(start, deficit)
            start -= grow_before
            deficit -= grow_before
            if deficit:
                end = min(count, end + deficit)

        rows = list(range(start, end))

        # Submit rows in a useful order: visible first, then the side the user
        # was moving toward, then the opposite side.  This does not change the
        # total 3× hot window, only decode priority inside it.
        visible_set = set(visible)
        before = [r for r in rows if r < first]
        after = [r for r in rows if r > last]
        if self._direction < 0:
            ordered = visible + list(reversed(before)) + after
        else:
            ordered = visible + after + list(reversed(before))
        # Edge compensation can never duplicate rows, but preserve uniqueness
        # defensively in case a custom model behaves oddly.
        out, seen = [], set()
        for row in ordered:
            if row not in seen and 0 <= row < count:
                seen.add(row)
                out.append(row)
        return out

    def _collect(self, rows: Iterable[int]) -> list[str]:
        seen, out = set(), []
        for row in rows:
            try:
                paths = self.paths_for_proxy_row(row)
            except Exception:
                continue
            for path in paths or ():
                if path and path not in seen:
                    seen.add(path)
                    out.append(path)
        return out

    def _submit(self, rows: Iterable[int]) -> None:
        paths = self._collect(rows)
        if not paths:
            return
        w, h = self.size_provider()
        self.loader.prefetch(paths, w, h)

    def _prefetch_visible(self) -> None:
        # Called only after the table has been still for visible_delay_ms.
        self._submit(self.visible_rows())

    def _prefetch_expanded(self) -> None:
        # At longer idle, grow directly to the bounded 3× viewport hot window.
        self._submit(self.expanded_rows())

    def warm_now(self) -> None:
        """After model/filter refresh, wait for idle exactly like a human scroll."""
        self.schedule()
