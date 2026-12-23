# -*- coding: utf-8 -*-
"""Shared, lightweight, continuously resizable splitters for all tools.

Each tool owns its panes; this module only changes resize behaviour and
persists user-chosen proportions. No polling or business-data duplication.
"""
from __future__ import annotations

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QSplitter


STYLE = """
QSplitter::handle:horizontal { background:#D8E2EC; border-left:2px solid #F6F8FB; border-right:2px solid #F6F8FB; }
QSplitter::handle:vertical { background:#D8E2EC; border-top:2px solid #F6F8FB; border-bottom:2px solid #F6F8FB; }
QSplitter::handle:hover { background:#82B4DF; }
"""


def configure_splitter(splitter: QSplitter, key: str) -> None:
    """Enable pixel-by-pixel drag and restore a saved ratio after first layout."""
    if splitter.property('inspectionsuite_flexible_installed'):
        return
    splitter.setProperty('inspectionsuite_flexible_installed', True)
    splitter.setHandleWidth(10)
    splitter.setOpaqueResize(True)
    splitter.setChildrenCollapsible(True)
    splitter.setStyleSheet(STYLE)
    for i in range(splitter.count()):
        splitter.setCollapsible(i, True)
    settings = QSettings('InspectionSuite', 'InspectionSuite')
    stored = settings.value('splitters_v474/' + key, None)
    restoring = [True]
    pending = QTimer(splitter)
    pending.setSingleShot(True)
    pending.setInterval(250)

    def save():
        sizes = splitter.sizes()
        total = sum(sizes)
        if total > 0:
            settings.setValue('splitters_v474/' + key, ','.join(f'{v/total:.6f}' for v in sizes))

    pending.timeout.connect(save)

    def restore():
        try:
            if stored:
                ratios = [float(v) for v in str(stored).split(',')]
                if len(ratios) == splitter.count() and all(v >= 0 for v in ratios) and sum(ratios) > 0:
                    # Sizes are independent of window resolution.
                    size = max(400, splitter.width() if splitter.orientation().value == 1 else splitter.height())
                    splitter.setSizes([round(size * v / sum(ratios)) for v in ratios])
        finally:
            restoring[0] = False

    def remember(_pos, _index):
        if restoring[0]:
            return
        pending.start()

    splitter.splitterMoved.connect(remember)
    QTimer.singleShot(0, restore)


def configure_tool_splitters(tool) -> int:
    """Apply to *every* existing splitter, including nested child tool windows."""
    splitters = tool.findChildren(QSplitter)
    for index, splitter in enumerate(splitters):
        configure_splitter(splitter, f'{type(tool).__module__}.{type(tool).__name__}/{index}')
    return len(splitters)
