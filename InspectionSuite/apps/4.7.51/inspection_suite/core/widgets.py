# -*- coding: utf-8 -*-
"""ツール間で使い回す小さな部品。

新しいツールを書くとき、ここにある部品を組み合わせれば
「ファイル選択欄」「ログ欄」「セクション枠」を毎回書かずに済む。
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor, QFont, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .i18n import tr

__all__ = [
    "SectionBox", "PathRow", "LogPanel", "DropFileList",
    "info", "warn", "error", "ask_yes_no", "busy_cursor",
    "monospace_font", "hint_label",
]


# ---------------------------------------------------------------------------
# メッセージ表示（原版の messagebox 相当）
# ---------------------------------------------------------------------------
def info(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.information(parent, tr(title), text)


def warn(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.warning(parent, tr(title), text)


def error(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.critical(parent, tr(title), text)


def ask_yes_no(parent: QWidget | None, title: str, text: str) -> bool:
    return QMessageBox.question(
        parent, tr(title), text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
    ) == QMessageBox.Yes


@contextmanager
def busy_cursor():
    """重い処理の間、砂時計カーソルにする。"""
    QGuiApplication.setOverrideCursor(QCursor(Qt.WaitCursor))
    try:
        yield
    finally:
        QGuiApplication.restoreOverrideCursor()
        QApplication.processEvents()


def monospace_font(size: int = 10) -> QFont:
    font = QFont("Consolas")
    font.setStyleHint(QFont.Monospace)
    font.setPointSize(size)
    return font


def hint_label(text: str, wrap: bool = True) -> QLabel:
    """薄い灰色の補足説明ラベル。原版の foreground="#666666" 相当。

    横並びの行に置く短い注記は wrap=False にする。
    折り返すと縦に伸びて行全体の高さが崩れるため。
    """
    label = QLabel(text)
    label.setWordWrap(wrap)
    label.setStyleSheet("color: #666666;")
    return label


# ---------------------------------------------------------------------------
# セクション枠
# ---------------------------------------------------------------------------
class SectionBox(QGroupBox):
    """原版の ttk.LabelFrame に相当する枠。中身は縦積みが既定。"""

    def __init__(self, title: str = "", parent: QWidget | None = None, horizontal: bool = False):
        super().__init__(tr(title), parent)
        self._layout = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        self._layout.setContentsMargins(10, 8, 10, 10)
        self._layout.setSpacing(6)

    def body(self):
        return self._layout

    def add(self, widget_or_layout):
        if isinstance(widget_or_layout, QWidget):
            self._layout.addWidget(widget_or_layout)
        else:
            self._layout.addLayout(widget_or_layout)
        return widget_or_layout


# ---------------------------------------------------------------------------
# パス選択欄
# ---------------------------------------------------------------------------
class PathRow(QWidget):
    """「ラベル ＋ 入力欄 ＋ 参照ボタン」の1行。

    mode="file"   … ファイルを選ぶ
    mode="folder" … フォルダを選ぶ
    mode="save"   … 保存先を選ぶ
    """

    changed = Signal(str)

    def __init__(
        self,
        label: str = "",
        mode: str = "file",
        caption: str = "",
        file_filter: str = "CSV (*.csv);;すべてのファイル (*.*)",
        label_width: int = 96,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._mode = mode
        self._caption = caption or label
        self._filter = file_filter

        from .file_workspace import AdaptivePathRows, file_path_line
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(tr(label))
        self.label.setProperty("path_label_width", label_width)
        self.edit = file_path_line()
        self.edit.textChanged.connect(self.changed.emit)
        self.button = QPushButton(tr("参照"))
        self.button.clicked.connect(self._browse)
        self.path_layout = AdaptivePathRows(self, controls=False, label_width=label_width or 0)
        self.path_layout.layout().setContentsMargins(0, 0, 0, 0)
        self.path_layout.add_row(self.label, self.edit, self.button)
        layout.addWidget(self.path_layout)

    def value(self) -> str:
        return self.edit.text().strip()

    def set_value(self, text: str) -> None:
        self.edit.setText(text or "")

    def _browse(self) -> None:
        start = self.value() or os.path.expanduser("~")
        if self._mode == "folder":
            path = QFileDialog.getExistingDirectory(self, tr(self._caption), start)
        elif self._mode == "save":
            path, _ = QFileDialog.getSaveFileName(self, tr(self._caption), start, self._filter)
        else:
            path, _ = QFileDialog.getOpenFileName(self, tr(self._caption), start, self._filter)
        if path:
            self.set_value(path)


# ---------------------------------------------------------------------------
# ログ欄
# ---------------------------------------------------------------------------
class LogPanel(QPlainTextEdit):
    """処理経過を流すだけの読み取り専用テキスト欄。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(monospace_font(10))
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)

    def append_text(self, text: str) -> None:
        self.moveCursor(QTextCursor.End)
        self.insertPlainText(text)
        self.moveCursor(QTextCursor.End)
        self.ensureCursorVisible()

    def append_line(self, text: str = "") -> None:
        self.append_text(text + "\n")


# ---------------------------------------------------------------------------
# ドラッグ＆ドロップ対応のファイル一覧
# ---------------------------------------------------------------------------
class DropFileList(QListWidget):
    """エクスプローラからCSVを放り込めるリスト。

    原版は「選択」ボタンからのみ追加できたが、Qt では
    ドラッグ＆ドロップを数行で足せるので入れておく。
    """

    files_dropped = Signal(list)

    def __init__(self, extensions: Iterable[str] = (".csv",), parent: QWidget | None = None):
        super().__init__(parent)
        self._extensions = tuple(x.lower() for x in extensions)
        self.setAcceptDrops(True)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.setAlternatingRowColors(True)

    def dragEnterEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):  # noqa: N802
        if not event.mimeData().hasUrls():
            super().dropEvent(event)
            return
        paths = []
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if not path:
                continue
            if os.path.isfile(path) and path.lower().endswith(self._extensions):
                paths.append(path)
            elif os.path.isdir(path):
                for name in sorted(os.listdir(path)):
                    full = os.path.join(path, name)
                    if os.path.isfile(full) and name.lower().endswith(self._extensions):
                        paths.append(full)
        if paths:
            self.files_dropped.emit(paths)
        event.acceptProposedAction()
