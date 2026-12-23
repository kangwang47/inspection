# -*- coding: utf-8 -*-
"""Shared filesystem sidebar for browsing paths and creating folders."""
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import Qt, QMimeData, QUrl, Signal, QObject, QEvent, QRect, QSize
from PySide6.QtGui import QDrag, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog,
    QFileSystemModel, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
    QTreeView, QVBoxLayout, QWidget, QStyledItemDelegate, QStyleOptionViewItem,
    QStyle)
from .file_workspace import join_path_text, split_path_text


class _PathTree(QTreeView):
    def selected_paths(self):
        indexes = self.selectionModel().selectedRows(0)
        if not indexes and self.currentIndex().isValid():
            indexes = [self.currentIndex().siblingAtColumn(0)]
        return sorted({self.model().filePath(index) for index in indexes if index.isValid()},
                      key=str.casefold)

    def startDrag(self, _actions):  # noqa: N802
        paths = self.selected_paths()
        if not paths:
            return
        mime = QMimeData()
        # Newlines preserve paths containing spaces and provide an unambiguous
        # multi-path value for the shared drop filter.
        path_list = "\n".join(paths)
        mime.setText(path_list)
        mime.setData("application/x-inspectionsuite-path", path_list.encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(path) for path in paths])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class _NameWithModifiedDelegate(QStyledItemDelegate):
    """Show each filename and its modification time without a narrow date column."""

    ROW_HEIGHT = 34

    def sizeHint(self, option, index):  # noqa: N802
        hint = super().sizeHint(option, index)
        return QSize(hint.width(), max(hint.height(), self.ROW_HEIGHT))

    def paint(self, painter, option, index):  # noqa: N802
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        name = opt.text
        modified = index.siblingAtColumn(3).data(Qt.DisplayRole) or ""
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        icon_width = opt.decorationSize.width() + 7 if opt.features & QStyleOptionViewItem.HasDecoration else 5
        text_rect = QRect(option.rect.left() + icon_width, option.rect.top() + 1,
                          max(0, option.rect.width() - icon_width - 5), self.ROW_HEIGHT - 2)
        selected = bool(option.state & QStyle.State_Selected)
        # Keep text dark even while the row is selected.  The default Windows
        # palette switches to white text, which reduces contrast for the file
        # tree's light blue selection background.
        color = opt.palette.color(QPalette.Text)
        secondary = opt.palette.color(QPalette.Text)
        painter.save()
        painter.setPen(color)
        name_font = opt.font
        name_font.setPointSize(max(8, name_font.pointSize()))
        painter.setFont(name_font)
        first = QRect(text_rect.left(), text_rect.top(), text_rect.width(), 18)
        painter.drawText(first, Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(name, Qt.ElideRight, first.width()))
        painter.setPen(secondary)
        date_font = opt.font
        date_font.setPointSize(max(7, date_font.pointSize() - 2))
        painter.setFont(date_font)
        second = QRect(text_rect.left(), text_rect.top() + 16, text_rect.width(), 15)
        painter.drawText(second, Qt.AlignLeft | Qt.AlignVCenter, str(modified))
        painter.restore()


class CommonFileTree(QWidget):
    root_changed = Signal(str)

    def __init__(self, root="", parent=None, *, defer_root=False):
        super().__init__(parent)
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        title = QLabel('共通ファイルツリー')
        title.setWordWrap(True)
        title.setStyleSheet('font-weight:600')
        layout.addWidget(title)
        line = QHBoxLayout()
        self.root_edit = QLineEdit()
        self.root_edit.setMinimumWidth(0)
        self.root_edit.setReadOnly(True)
        self.root_edit.textChanged.connect(self.root_edit.setToolTip)
        self.root_edit.setPlaceholderText('ルートフォルダを選択')
        line.addWidget(self.root_edit, 1)
        pick = QPushButton('参照')
        pick.clicked.connect(self.pick_root)
        line.addWidget(pick)
        layout.addLayout(line)
        self.model = QFileSystemModel(self)
        self.model.setOption(QFileSystemModel.DontUseCustomDirectoryIcons, True)
        self._pending_root = root if defer_root else ''
        if defer_root and root:
            self.root_edit.setText(root)
        self.tree = _PathTree()
        self.tree.setModel(self.model)
        self.tree.setDragEnabled(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # selectedRows(0) is used by drag/export; explicitly select full rows so
        # Ctrl/Shift-selected entries are represented consistently by Qt.
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setUniformRowHeights(True)
        self.tree.setAnimated(False)
        self.tree.setItemDelegateForColumn(0, _NameWithModifiedDelegate(self.tree))
        self.model.setHeaderData(0, Qt.Horizontal, '名前 / 更新日時')
        for col in (1, 2, 3):
            self.tree.hideColumn(col)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.open_context_menu)
        layout.addWidget(self.tree, 1)
        self.selection_hint = QLabel('Ctrl / Shift で複数選択して入力欄へドラッグ（ファイルはコピーしません）')
        self.selection_hint.setWordWrap(True)
        self.selection_hint.setStyleSheet('color:#64748b;font-size:10px')
        self.tree.selectionModel().selectionChanged.connect(self._update_selection_hint)
        layout.addWidget(self.selection_hint)
        if not defer_root and root and Path(root).is_dir():
            self.set_root(root)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        root, self._pending_root = self._pending_root, ''
        if root:
            self.set_root(root)

    def pick_root(self):
        path = QFileDialog.getExistingDirectory(self, 'ルートフォルダを選択', self.root_edit.text())
        if path:
            self.set_root(path)

    def set_root(self, path):
        path = str(Path(path).expanduser().resolve())
        if not Path(path).is_dir():
            return
        self.tree.setRootIndex(self.model.setRootPath(path))
        self.root_edit.setText(path)
        self.root_changed.emit(path)

    def _update_selection_hint(self, *_):
        count = len(self.tree.selectionModel().selectedRows(0))
        base = 'Ctrl / Shift で複数選択して入力欄へドラッグ（ファイルはコピーしません）'
        self.selection_hint.setText(f'{base} ・ {count} 件選択中' if count > 1 else base)

    def open_context_menu(self, pos):
        index = self.tree.indexAt(pos)
        menu = QMenu(self)
        copy = menu.addAction('フルパスをコピー')
        parent = self.model.filePath(index) if index.isValid() and self.model.isDir(index) else ''
        if not index.isValid():
            parent = self.root_edit.text()
        create = menu.addAction('新しいフォルダ')
        create.setEnabled(bool(parent))
        refresh = menu.addAction('更新')
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen == copy and index.isValid():
            from PySide6.QtWidgets import QApplication
            selected = self.tree.selectionModel().selectedRows(0)
            paths = sorted({self.model.filePath(item) for item in selected if item.isValid()},
                           key=str.casefold)
            QApplication.clipboard().setText("\n".join(paths or [self.model.filePath(index)]))
        elif chosen == create:
            self.create_folder(Path(parent), index)
        elif chosen == refresh:
            root = self.root_edit.text()
            if root:
                self.set_root(root)


    def create_folder(self, parent: Path, index):
        title = '新しいフォルダ'
        name, accepted = QInputDialog.getText(self, title, f'作成先: {parent}\nフォルダ名:')
        if not accepted:
            return
        if (not name.strip() or name in ('.', '..')
                or name.endswith((' ', '.')) or PureWindowsPath(name).is_reserved()
                or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)):
            QMessageBox.warning(self, title, '有効なフォルダ名を入力してください。')
            return
        try:
            (parent / name).mkdir()
        except FileExistsError:
            QMessageBox.warning(self, title, '同じ名前のファイルまたはフォルダが既にあります。')
        except OSError as exc:
            QMessageBox.warning(self, title, f'フォルダを作成できませんでした。\n{exc}')
        else:
            if index.isValid():
                self.tree.expand(index.siblingAtColumn(0))


class PathDropFilter(QObject):
    """Replace, rather than append, a path in any existing QLineEdit.

    Qt's built-in QLineEdit drop may insert text at the cursor; this filter is
    active only for drags originating from the shared file tree.
    """
    MIME = "application/x-inspectionsuite-path"

    def eventFilter(self, obj, event):  # noqa: N802
        if not isinstance(obj, QLineEdit) or obj.isReadOnly():
            return False
        if event.type() not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            return False
        mime = event.mimeData()
        if not mime.hasFormat(self.MIME):
            return False
        if not obj.property("inspectionsuite_path"):
            event.ignore()
            return True
        if event.type() == QEvent.Drop:
            paths = bytes(mime.data(self.MIME)).decode('utf-8', errors='replace')
            values = split_path_text(paths)
            if len(values) > 1 and not obj.property("inspectionsuite_multiple_paths"):
                shell = self.parent()
                status = getattr(shell, "status", None)
                if status is not None:
                    status.showMessage("この入力欄は1件のパスのみ受け付けます。複数入力欄へドロップしてください。", 5000)
                event.ignore()
                return True
            if values:
                obj.setText(join_path_text(values))
        event.acceptProposedAction()
        return True
