# -*- coding: utf-8 -*-
"""Standalone CSV row editor, logical deletions and safe Save As.

Only row deletion/undo is in scope; CSV strings remain unchanged.
Large files are streamed into an indexed SQLite scratch database instead of
retaining an editable Python matrix in memory. All UI model fetches are paged.
"""
from __future__ import annotations
import csv
import os
import sqlite3
import tempfile
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableView, QVBoxLayout, QWidget)

from core.toolbase import ToolTab


class _CsvModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.conn = None
        self.columns = 0
        self.header = []
        self.line_count = 0
        self.deleted = set()
        self.visible = []
        self._cache = {}
        self._undo = []

    def reset_data(self, conn, header, row_count, columns):
        self.beginResetModel()
        self.conn = conn
        self.header = list(header)
        self.line_count = row_count
        self.columns = columns
        self.deleted.clear()
        self._undo.clear()
        self.visible = list(range(row_count))
        self._cache.clear()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.columns

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self.header[section] if section < len(self.header) else str(section + 1)
        return str(self.visible[section] + 1) if section < len(self.visible) else ''

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role != Qt.DisplayRole or not self.conn:
            return None
        real = self.visible[index.row()]
        if real not in self._cache:
            import json
            found = self.conn.execute('SELECT cells FROM rows WHERE id=?', (real,)).fetchone()
            if not found:
                return ''
            self._cache[real] = json.loads(found[0])
            if len(self._cache) > 200:
                self._cache.pop(next(iter(self._cache)))
        cells = self._cache[real]
        return cells[index.column()] if index.column() < len(cells) else ''

    def delete_rows(self, selected):
        real_ids = {self.visible[i] for i in selected if 0 <= i < len(self.visible)}
        if not real_ids:
            return
        self.beginResetModel()
        self.deleted.update(real_ids)
        self._undo.append(real_ids)
        self.visible = [x for x in self.visible if x not in real_ids]
        self.endResetModel()

    def undo(self):
        if not self._undo:
            return
        removed = self._undo.pop()
        self.beginResetModel()
        self.deleted.difference_update(removed)
        self.visible = [x for x in range(self.line_count) if x not in self.deleted]
        self.endResetModel()


class _CsvLoader(QThread):
    loaded = Signal(object, object, int, int, str)
    failed = Signal(str)
    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        import json
        conn = None
        scratch = None
        try:
            fd, scratch = tempfile.mkstemp(prefix='inspectionsuite_csv_', suffix='.db')
            os.close(fd)
            conn = sqlite3.connect(scratch)
            conn.execute('PRAGMA journal_mode=OFF')
            conn.execute('PRAGMA synchronous=OFF')
            conn.execute('CREATE TABLE rows (id INTEGER PRIMARY KEY, cells TEXT NOT NULL)')
            # Determine encoding from a small binary sample: do not load the entire file.
            with open(self.path, 'rb') as probe:
                sample_bytes = probe.read(256 * 1024)
            if sample_bytes.startswith(b'\xef\xbb\xbf'):
                encoding = 'utf-8-sig'
            else:
                try:
                    sample_bytes.decode('utf-8')
                    encoding = 'utf-8'
                except UnicodeDecodeError:
                    encoding = 'cp932'
            with open(self.path, 'r', encoding=encoding, newline='') as f:
                sample = f.read(8192)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample)
                except csv.Error:
                    dialect = csv.excel
                reader = csv.reader(f, dialect)
                # Industrial CSVs may have NO header. Every physical CSV row is
                # visible/deletable; use numbered column labels instead.
                header = []
                width = 0
                batch = []
                count = 0
                for values in reader:
                    width = max(width, len(values))
                    batch.append((count, json.dumps(values, ensure_ascii=False)))
                    count += 1
                    if len(batch) == 3000:
                        conn.executemany('INSERT INTO rows VALUES (?,?)', batch)
                        batch.clear()
                if batch:
                    conn.executemany('INSERT INTO rows VALUES (?,?)', batch)
                conn.commit()
            conn.close()
            self.encoding = encoding
            self.loaded.emit(scratch, header, count, width, dialect.delimiter)
        except Exception as exc:
            if conn:
                conn.close()
            if scratch and os.path.exists(scratch):
                os.remove(scratch)
            self.failed.emit(str(exc))


class _CsvSaver(QThread):
    saved = Signal(str, object)
    failed = Signal(str)

    def __init__(self, database, output, delimiter, deleted, encoding='utf-8-sig'):
        super().__init__()
        self.database, self.output = database, output
        self.delimiter = delimiter
        self.encoding = encoding
        self.deleted = frozenset(deleted)

    def run(self):
        import json
        tmp = None
        conn = None
        try:
            fd, tmp = tempfile.mkstemp(prefix='.csv_editor_', suffix='.tmp',
                                        dir=str(Path(self.output).parent))
            conn = sqlite3.connect(self.database)
            with os.fdopen(fd, 'w', encoding=self.encoding, newline='') as f:
                writer = csv.writer(f, delimiter=self.delimiter)
                for id_, cells in conn.execute('SELECT id, cells FROM rows ORDER BY id'):
                    if id_ not in self.deleted:
                        writer.writerow(json.loads(cells))
            conn.close()
            conn = None
            os.replace(tmp, self.output)
            self.saved.emit(self.output, self.deleted)
        except Exception as exc:
            if conn:
                conn.close()
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
            self.failed.emit(str(exc))


class CsvEditorTool(ToolTab):
    TITLE = 'CSV Editor'
    def build(self):
        self.conn = None
        self.scratch = None
        self.path = ''
        self.delimiter = ','
        self.encoding = 'utf-8-sig'
        self.loader = None
        self.saver = None
        self._saved_deleted = set()
        self.model = _CsvModel(self)
        root = QVBoxLayout(self)
        self._shell_path_section = QWidget()
        bar = QHBoxLayout(self._shell_path_section)
        bar.setContentsMargins(3, 3, 3, 3)
        self.path_edit = QLineEdit()
        self.path_edit.setProperty("inspectionsuite_path", True)
        self.path_edit.setMinimumWidth(0)
        self.path_edit.textChanged.connect(self.path_edit.setToolTip)
        self.path_edit.setPlaceholderText('CSV パス（ファイルツリーからドラッグ可能）')
        bar.addWidget(self.path_edit, 1)
        choose = QPushButton('参照')
        choose.clicked.connect(self.choose)
        bar.addWidget(choose)
        load = QPushButton('開く')
        load.clicked.connect(lambda: self.load_path(self.path_edit.text().strip()))
        bar.addWidget(load)
        root.addWidget(self._shell_path_section)
        controls = QHBoxLayout()
        self.delete_btn = QPushButton('選択行を削除')
        self.delete_btn.clicked.connect(self.delete_selected)
        controls.addWidget(self.delete_btn)
        undo = QPushButton('元に戻す (Ctrl+Z)')
        undo.clicked.connect(self.undo)
        controls.addWidget(undo)
        save = QPushButton('名前を付けて保存')
        save.clicked.connect(self.save_as)
        controls.addWidget(save)
        controls.addStretch()
        self.stats = QLabel('CSV 未読込')
        controls.addWidget(self.stats)
        root.addLayout(controls)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setSortingEnabled(False)
        root.addWidget(self.table, 1)
        QShortcut(QKeySequence('Ctrl+Z'), self, activated=self.undo)

    def prepare_file_shell(self):
        """CSV selection is part of the editor workspace, like CSV 結合."""
        pass

    def file_settings_widget(self):
        return None

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, 'CSVを開く', self.path_edit.text(), 'CSV (*.csv);;すべて (*)')
        if path:
            self.load_path(path)

    def load_path(self, path):
        if not os.path.isfile(path):
            QMessageBox.warning(self, 'CSV Editor', 'CSV ファイルが見つかりません。')
            return
        if self.model.deleted != self._saved_deleted:
            if QMessageBox.question(self, '未保存の変更', '削除した行は保存されていません。別のCSVを開きますか？') != QMessageBox.Yes:
                return
        if (self.loader and self.loader.isRunning()) or (self.saver and self.saver.isRunning()):
            return
        self.path_edit.setText(path)
        self.stats.setText('CSV 読込中...')
        self.loader = _CsvLoader(path)
        self.loader.loaded.connect(lambda db, head, count, width, delim: self._loaded(path, db, head, count, width, delim, self.loader.encoding))
        self.loader.failed.connect(lambda msg: (self.stats.setText('読込失敗'), QMessageBox.critical(self, 'CSV読込', msg)))
        self.loader.start()

    def _loaded(self, path, db, head, count, width, delimiter, encoding):
        self._dispose_database()
        self.scratch = db
        self.conn = sqlite3.connect(db)
        self.path = path
        self.delimiter = delimiter
        self.encoding = encoding
        self.model.reset_data(self.conn, head, count, width)
        self._saved_deleted = set()
        self._status()
        self.mark_file_workspace_ready()

    def _status(self):
        self.stats.setText(f'元の行数: {self.model.line_count:,}  削除: {len(self.model.deleted):,}  残り: {len(self.model.visible):,}')

    def delete_selected(self):
        if self.saver and self.saver.isRunning():
            return
        rows = {ix.row() for ix in self.table.selectionModel().selectedRows()}
        self.model.delete_rows(rows)
        self._status()

    def undo(self):
        if self.saver and self.saver.isRunning():
            return
        self.model.undo()
        self._status()

    def save_as(self):
        if not self.conn or (self.saver and self.saver.isRunning()):
            return
        suggestion = str(Path(self.path).with_name(Path(self.path).stem + '_edited.csv'))
        target, _ = QFileDialog.getSaveFileName(self, 'CSV保存', suggestion, 'CSV (*.csv)')
        if not target:
            return
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(self.path)):
            if QMessageBox.question(self, '上書き確認', '元のCSVを上書きします。よろしいですか？') != QMessageBox.Yes:
                return
        self.stats.setText('CSV 保存中...')
        self.saver = _CsvSaver(self.scratch, target, self.delimiter, self.model.deleted, self.encoding)
        self.saver.saved.connect(self._on_saved)
        self.saver.failed.connect(self._on_save_failed)
        self.saver.start()

    def _on_saved(self, target, deleted):
        self._saved_deleted = set(deleted)
        self._status()
        self.set_status(f'保存完了: {target}')
        QMessageBox.information(self, 'CSV保存', f'保存しました。\n{target}')

    def _on_save_failed(self, message):
        self._status()
        QMessageBox.critical(self, 'CSV保存', message)

    def _dispose_database(self):
        if self.conn:
            self.conn.close()
            self.conn = None
        if self.scratch:
            try:
                os.unlink(self.scratch)
            except OSError:
                pass
            self.scratch = None

    def on_close(self):
        if (self.loader and self.loader.isRunning()) or (self.saver and self.saver.isRunning()):
            QMessageBox.warning(self, 'CSV Editor', '読み込み・保存完了後に閉じてください。')
            return False
        if self.model.deleted != self._saved_deleted and QMessageBox.question(self, '未保存の変更', '未保存の削除があります。閉じますか？') != QMessageBox.Yes:
            return False
        return True

    def on_dispose(self):
        self._dispose_database()
