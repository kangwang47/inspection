"""Record replacement positions on a fixed Pallet during photography."""

from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QIODevice, QLockFile, QSaveFile, QSignalBlocker, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.paths import data_path
from core.toolbase import ToolTab
from tools.pallet_tracker.tracker import (
    P5_DEFAULT_HEIGHT as HEIGHT, P5_DEFAULT_WIDTH as WIDTH, apply_flip,
)


class PalletReplacementTool(ToolTab):
    TITLE = "Pallet補充位置記録"

    def build(self):
        self.directory = Path(data_path("pallet_replacement_records"))
        self.path = None
        self.lock = None
        self.record = None

        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self._button(toolbar, "新規記録", self._new_record)
        self._button(toolbar, "記録を開く", self._open_record)
        self.name = QLabel()
        self.name.setTextFormat(Qt.PlainText)
        toolbar.addWidget(self.name, 1)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        round_label = QLabel()
        self.bind(round_label.setText, "撮影輪")
        controls.addWidget(round_label)
        self.round = QSpinBox()
        self.round.valueChanged.connect(self._change_round)
        controls.addWidget(self.round)
        self.flip_all = self._button(controls, "全行反転", lambda: self._set_rows(list(range(1, HEIGHT + 1))))
        self.clear_flips = self._button(controls, "反転解除", lambda: self._set_rows([]))
        self.summary = QLabel()
        controls.addWidget(self.summary, 1)

        self.grid = QTableWidget(HEIGHT, WIDTH + 1)
        self.grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.grid.setSelectionMode(QAbstractItemView.NoSelection)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.grid.horizontalHeader().setMinimumSectionSize(26)
        self.grid.verticalHeader().setDefaultSectionSize(26)
        self.grid.cellClicked.connect(self._click_cell)
        layout.addWidget(self.grid, 1)
        self.bind_hook(self._render)

        try:
            latest = max(self.directory.glob("*.json"), key=lambda path: path.stat().st_mtime, default=None)
            if latest is not None:
                self._load(latest)
        except (OSError, ValueError) as exc:
            self._show_error(exc)

    def _button(self, layout, label, action):
        button = QPushButton()
        self.bind(button.setText, label)
        button.clicked.connect(action)
        layout.addWidget(button)
        return button

    def _new_record(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("新規記録"))
        form = QFormLayout(dialog)
        name = QLineEdit()
        form.addRow(self.tr("記録名"), name)
        flows = QSpinBox()
        flows.setRange(1, 999)
        form.addRow(self.tr("流動回数"), flows)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setEnabled(False)
        name.textChanged.connect(lambda value: ok.setEnabled(bool(value.strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return

        path = self.directory / f"{uuid4().hex}.json"
        lock = None
        record = {
            "schema_version": 1,
            "name": name.text().strip(),
            "flow_count": flows.value(),
            "current_round": 1,
            "rounds": [{"flipped_rows": [], "positions": []} for _ in range(flows.value() + 1)],
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            lock = self._lock_record(path)
            self._write(path, record)
        except (OSError, ValueError) as exc:
            if lock is not None:
                lock.unlock()
            self._show_error(exc)
            return
        self._activate(path, lock, record)

    def _open_record(self):
        selected, _ = QFileDialog.getOpenFileName(
            self, self.tr("記録を開く"), str(self.directory), "JSON (*.json)"
        )
        if selected:
            try:
                self._load(Path(selected))
            except (OSError, ValueError) as exc:
                self._show_error(exc)

    def _load(self, path):
        path = path.resolve()
        if path == self.path:
            return
        lock = self._lock_record(path)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            self._validate(record)
        except (OSError, ValueError):
            lock.unlock()
            raise
        self._activate(path, lock, record)

    @staticmethod
    def _validate(record):
        try:
            if record["schema_version"] != 1 or not isinstance(record["name"], str):
                raise ValueError
            count = record["flow_count"]
            current = record["current_round"]
            rounds = record["rounds"]
            if not (type(count) is int and 1 <= count <= 999 and type(current) is int
                    and 1 <= current <= count + 1 and isinstance(rounds, list)
                    and len(rounds) == count + 1):
                raise ValueError
            for round_data in rounds:
                rows = round_data["flipped_rows"]
                positions = round_data["positions"]
                if not isinstance(rows, list) or not isinstance(positions, list):
                    raise ValueError
                if any(type(row) is not int or not 1 <= row <= HEIGHT for row in rows):
                    raise ValueError
                seen = set()
                for position in positions:
                    row, column = position["row"], position["column"]
                    base = position["base_column"]
                    if not (type(row) is int and 1 <= row <= HEIGHT and
                            type(column) is int and 1 <= column <= WIDTH and
                            type(base) is int and base == apply_flip(column, row, WIDTH, HEIGHT, row in rows)[0]
                            and (row, column) not in seen):
                        raise ValueError
                    seen.add((row, column))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid Pallet replacement record.") from exc

    def _lock_record(self, path):
        lock = QLockFile(str(path) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise OSError(self.tr("記録をロックできません。別の画面で開いていないか確認してください。"))
        return lock

    def _activate(self, path, lock, record):
        if self.lock is not None:
            self.lock.unlock()
        self.path, self.lock, self.record = path, lock, record
        self._render()

    @staticmethod
    def _write(path, record):
        payload = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        file = QSaveFile(str(path))
        if not file.open(QIODevice.WriteOnly):
            raise OSError(file.errorString())
        if file.write(payload) != len(payload):
            error = file.errorString()
            file.cancelWriting()
            raise OSError(error)
        if not file.commit():
            raise OSError(file.errorString())

    def _save(self, record):
        try:
            self._write(self.path, record)
        except OSError as exc:
            self._render()
            self._show_error(exc)
            return
        self.record = record
        self._render()

    def _show_error(self, exc):
        QMessageBox.warning(self, self.tr("記録エラー"), str(exc))

    def _change_round(self, number):
        record = dict(self.record, current_round=number)
        self._save(record)

    def _set_rows(self, rows):
        record = deepcopy(self.record)
        current = record["rounds"][record["current_round"] - 1]
        current["flipped_rows"] = rows
        for position in current["positions"]:
            row = position["row"]
            position["base_column"] = apply_flip(position["column"], row, WIDTH, HEIGHT, row in rows)[0]
        self._save(record)

    def _click_cell(self, grid_row, column):
        row = grid_row + 1
        current = self.record["rounds"][self.record["current_round"] - 1]
        if column == 0:
            rows = set(current["flipped_rows"])
            rows.symmetric_difference_update({row})
            self._set_rows(sorted(rows))
            return

        record = deepcopy(self.record)
        current = record["rounds"][record["current_round"] - 1]
        positions = current["positions"]
        existing = next((item for item in positions if (item["row"], item["column"]) == (row, column)), None)
        if existing is None:
            base, _ = apply_flip(column, row, WIDTH, HEIGHT, row in current["flipped_rows"])
            positions.append({"row": row, "column": column, "base_column": base})
        else:
            positions.remove(existing)
        self._save(record)

    def _render(self):
        enabled = self.record is not None
        for widget in (self.round, self.grid, self.flip_all, self.clear_flips):
            widget.setEnabled(enabled)
        self.grid.setHorizontalHeaderLabels([self.tr("反転")] + [str(i) for i in range(1, WIDTH + 1)])
        if not enabled:
            self.name.setText(self.tr("記録を作成するか、保存済みの記録を開いてください。"))
            return
        record = self.record
        self.name.setText(record["name"])
        self.name.setToolTip(str(self.path))
        with QSignalBlocker(self.round):
            self.round.setRange(1, record["flow_count"] + 1)
            self.round.setValue(record["current_round"])
        current = record["rounds"][record["current_round"] - 1]
        positions = {(item["row"], item["column"]) for item in current["positions"]}
        flipped = set(current["flipped_rows"])
        self.summary.setText(self.tr("第1輪は基準 ｜ この輪の補充 {count} 件").format(count=len(positions)))

        for row in range(1, HEIGHT + 1):
            for column in range(WIDTH + 1):
                item = self.grid.item(row - 1, column)
                if item is None:
                    item = QTableWidgetItem()
                    item.setTextAlignment(Qt.AlignCenter)
                    self.grid.setItem(row - 1, column, item)
                if column == 0:
                    item.setText("↔" if row in flipped else "→")
                    item.setToolTip(self.tr("クリックでこの行の反転を切り替え"))
                    continue
                marked = (row, column) in positions
                item.setText("●" if marked else "")
                item.setBackground(QBrush(QColor("#fbbf24")) if marked else QBrush())
                if marked:
                    item.setForeground(QBrush(QColor("#422006")))
                base, _ = apply_flip(column, row, WIDTH, HEIGHT, row in flipped)
                item.setToolTip(self.tr("現場 {row}行{col}列 / 基準 {row}行{base}列").format(
                    row=row, col=column, base=base
                ))

    def on_dispose(self):
        if self.lock is not None:
            self.lock.unlock()
