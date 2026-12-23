# -*- coding: utf-8 -*-
"""Small file-panel primitives.  Path values are owned by the active tool."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget, QSizePolicy

PATH_LIST_SEPARATOR = " | "


def split_path_text(text):
    value = str(text or "").strip()
    if not value:
        return []
    if PATH_LIST_SEPARATOR in value:
        return [path.strip() for path in value.split(PATH_LIST_SEPARATOR) if path.strip()]
    return [path.strip() for path in value.splitlines() if path.strip()]


def join_path_text(paths):
    return PATH_LIST_SEPARATOR.join(str(path) for path in paths if str(path))


def file_path_line(text=''):
    edit = QLineEdit(text)
    edit.setProperty("inspectionsuite_path", True)
    edit.setMinimumWidth(0)
    edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    edit.setToolTip(text)
    edit.textChanged.connect(edit.setToolTip)
    edit.setCursorPosition(len(text))
    return edit


class FilePathRow(QWidget):
    def __init__(self, title, value='', *, pick=None, changed=None, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        layout = QVBoxLayout(self)
        # Generous drop targets and whitespace prevent accidental adjacent-row drops.
        self.setAcceptDrops(True)
        self.setMinimumHeight(84)
        layout.setContentsMargins(7, 8, 7, 10)
        layout.setSpacing(7)
        self.title_label = QLabel(title)
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        self.title_label.setMinimumHeight(20)
        layout.addWidget(self.title_label)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.edit = file_path_line(value)
        self.edit.setMinimumHeight(34)
        if changed:
            self.edit.textChanged.connect(changed)
        row.addWidget(self.edit, 1)
        if pick:
            button = QPushButton('参照')
            button.clicked.connect(lambda: pick())
            row.addWidget(button)
        layout.addLayout(row)

    def dragEnterEvent(self, event):  # noqa: N802
        if event.mimeData().hasFormat('application/x-inspectionsuite-path'):
            event.acceptProposedAction()
            self._show_drop_target(True)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):  # noqa: N802
        if event.mimeData().hasFormat('application/x-inspectionsuite-path'):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):  # noqa: N802
        self._show_drop_target(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):  # noqa: N802
        self._show_drop_target(False)
        if event.mimeData().hasFormat('application/x-inspectionsuite-path'):
            paths = bytes(event.mimeData().data('application/x-inspectionsuite-path')).decode('utf-8', 'replace')
            from .file_workspace import join_path_text, split_path_text
            values = split_path_text(paths)
            if len(values) > 1 and not self.edit.property("inspectionsuite_multiple_paths"):
                event.ignore()
                return
            if values:
                self.edit.setText(join_path_text(values))  # existing textChanged signal updates the tool
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _show_drop_target(self, active):
        self.setStyleSheet('FilePathRow {background:#E9F5FF;border:2px solid #5B9ACB;border-radius:5px;}'
                           if active else '')


def detach_existing_path_panel(tool, widget):
    """Make the original working widget available to the shell (no duplicate state)."""
    parent = widget.parentWidget()
    if parent is not None and parent.layout() is not None:
        parent.layout().removeWidget(widget)
    if not widget.property("inspectionsuite_path_panel_stretch"):
        widget.layout().addStretch(1)
        widget.setProperty("inspectionsuite_path_panel_stretch", True)
    widget.hide()
    widget.setParent(tool)
    return widget

class AdaptivePathRows(QWidget):
    """Responsive *view* for existing path widgets (never duplicates path state).

    Narrow: label on its own line, edit + picker below.
    Wide: label + edit + picker in one row.  A manual override is available.
    """
    def __init__(self, parent=None, threshold=480, controls=True, label_width=150):
        super().__init__(parent)
        from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.threshold = threshold
        self.label_width = label_width
        self._rows = []
        self._last_mode = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 8, 6, 8)
        outer.setSpacing(12)
        outer.setAlignment(Qt.AlignTop)
        control_row = QHBoxLayout()
        self.auto_check = QCheckBox('画面に合わせる', self)
        self.auto_check.setChecked(True)
        self.manual_combo = QComboBox(self)
        self.manual_combo.addItems(['縦配置', '横配置'])
        self.manual_combo.setEnabled(False)
        self.auto_check.toggled.connect(self._auto_changed)
        self.manual_combo.currentIndexChanged.connect(lambda _i: self._relayout())
        control_row.addWidget(self.auto_check)
        control_row.addStretch(1)
        control_row.addWidget(self.manual_combo)
        if controls:
            outer.addLayout(control_row)
        else:
            self.auto_check.hide()
            self.manual_combo.hide()
        self.grid = QGridLayout()
        self.grid.setAlignment(Qt.AlignTop)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(14)
        outer.addLayout(self.grid)

    def add_row(self, label, edit, picker):
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        label.setMinimumWidth(0)
        label.setMaximumWidth(16777215)
        edit.setProperty("inspectionsuite_path", True)
        edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        edit.setMinimumWidth(0)
        edit.setMinimumHeight(36)
        label.setMinimumHeight(20)
        picker.setMinimumHeight(34)
        edit.setToolTip(edit.text())
        edit.textChanged.connect(edit.setToolTip)
        self._rows.append((label, edit, picker))
        self._relayout(force=True)

    def _auto_changed(self, checked):
        self.manual_combo.setEnabled(not checked)
        self._relayout(force=True)

    def _relayout(self, force=False):
        wide = (self.width() >= self.threshold if self.auto_check.isChecked()
                else self.manual_combo.currentIndex() == 1)
        if not force and wide == self._last_mode:
            return
        self._last_mode = wide
        while self.grid.count():
            self.grid.takeAt(0)
        for i, (label, edit, picker) in enumerate(self._rows):
            if wide:
                label.setVisible(bool(label.text()))
                self.grid.addWidget(label, i, 0)
                self.grid.addWidget(edit, i, 1)
                self.grid.addWidget(picker, i, 2)
            else:
                label.setVisible(bool(label.text()))
                self.grid.addWidget(label, 2*i, 0, 1, 3)
                self.grid.addWidget(edit, 2*i+1, 0, 1, 2)
                self.grid.addWidget(picker, 2*i+1, 2)
        label_size = min(self.label_width, max(((label.property("path_label_width") or label.sizeHint().width()) for label, _, _ in self._rows if label.text()), default=0))
        self.grid.setColumnMinimumWidth(0, label_size if wide else 0)
        self.grid.setColumnStretch(0, 0 if wide else 1)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 0)
        self.updateGeometry()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._relayout()
