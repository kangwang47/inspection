# -*- coding: utf-8 -*-
"""Pallet漏検補正（原版【模块04】の移植）。

実物のPalletで製品が入っていなかった位置をクリックしておくと、
CSVのその位置に空白レコードを挿入して corrected CSV を出力する。
これで「CSVの行番号」と「Pallet上の位置」がずれなくなる。

蛇行順の作り方、位置→レコード番号の対応、空白行の挿入位置、
出力時の文字コード・区切り文字の維持は、すべて原版と同じ。

Qt版で良くなったところ
----------------------
* ボタンの上をドラッグすると、なぞった位置をまとめて選べる
  （原版は1つずつクリックするしかなく、100点欠品だと100回クリックが必要だった）
* 「1-20,35,40-45」のように範囲を打ち込んで指定できる
* 行の左端に行番号と読み取り方向（→ / ←）を出したので、蛇行の向きが分かる
* 選択内容はCSVを読み込む前でも操作でき、生成時にまとめて検証する

補足：原版には _insert_blank_rows というほぼ同じ処理の関数もあったが、
ボタンから呼ばれていない死んだコードだったので移植していない。
実際に使われている _generate_csv 側の計算だけを移してある。
"""

from __future__ import annotations

import csv
import os
import re
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.constants import COLOR_MISMATCH, DATE_TEXT_RE
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import PathRow, SectionBox, ask_yes_no, busy_cursor, error, hint_label, info, warn
from core.worker import BackgroundTask

__all__ = ["PalletCorrectTool"]

MAX_POSITIONS = 500


# ---------------------------------------------------------------------------
# ロジック（原版からそのまま移植）
# ---------------------------------------------------------------------------
def snake_display_order(columns: int, reverse: bool, max_positions: int = MAX_POSITIONS) -> list[int]:
    """Pallet上で見たときの左→右の並びを返す。

    反転は「各行ブロックの順番を逆にする」だけで、左右全体のミラーではない。

    正常  1×20 -> 1..20 / 40..21 / 41..60 ...
    反転  1×20 -> 20..1 / 21..40 / 60..41 ...
    """
    result: list[int] = []
    for r in range(max_positions // columns):
        start = r * columns + 1
        block = list(range(start, start + columns))
        if r % 2 == 1:
            block.reverse()
        if reverse:
            block = list(reversed(block))
        result.extend(block)
    return result


def load_pallet_csv(path: str):
    """CSVを読み、製品レコード行の位置を割り出す。

    戻り値: (rows, record_row_indices, encoding, dialect)
    日時を含む行を製品レコードとみなす。見つからなければ全行をレコード扱い。
    """
    last_error = None
    rows = None
    encoding = "cp932"
    dialect = csv.excel

    for enc in ("cp932", "utf-8-sig", "utf-8"):
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                sample = f.read(8192)
                f.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
                except csv.Error:
                    dialect = csv.excel
                rows = list(csv.reader(f, dialect))
            encoding = enc
            break
        except UnicodeDecodeError as exc:
            last_error = exc
    else:
        raise ValueError(f"対応可能な文字コードで読めませんでした: {last_error}")

    if not rows:
        raise ValueError("CSVが空です。")

    record_row_indices = [
        idx for idx, row in enumerate(rows)
        if any(DATE_TEXT_RE.match(str(cell).strip()) for cell in row)
    ]
    if not record_row_indices:
        record_row_indices = list(range(len(rows)))

    return rows, record_row_indices, encoding, dialect


def build_corrected_rows(rows, record_row_indices, missing, columns: int, reverse: bool):
    """欠品位置に空白レコードを挿入した行リストを作る。

    戻り値: (結果の行リスト, 対応付けできなかった位置のリスト)
    非製品行（ヘッダー等）は原CSVのまま残す。原版 _generate_csv と同じ計算。
    """
    order = snake_display_order(columns, reverse)
    pos_to_record = {position: i for i, position in enumerate(order)}

    unresolved = [p for p in missing if p not in pos_to_record]
    if unresolved:
        return [], unresolved

    insert_set = {pos_to_record[p] for p in missing}
    max_cols = max((len(row) for row in rows), default=0)
    blank_row = [""] * max_cols

    result = []
    record_cursor = 0
    record_index_set = set(record_row_indices)

    for raw_index, row in enumerate(rows):
        if raw_index in record_index_set:
            while record_cursor in insert_set:
                result.append(blank_row.copy())
                insert_set.remove(record_cursor)
            result.append(row.copy())
            record_cursor += 1
        else:
            result.append(row.copy())

    # CSVの製品レコード数より後ろの欠品位置は、末尾にまとめて追加する
    while insert_set:
        result.append(blank_row.copy())
        insert_set.remove(min(insert_set))

    return result, []


def parse_position_ranges(text: str, max_positions: int = MAX_POSITIONS) -> tuple[set[int], list[str]]:
    """「1-20, 35, 40-45」のような指定を位置の集合にする。

    戻り値: (位置の集合, 解釈できなかった断片)
    """
    positions: set[int] = set()
    bad: list[str] = []
    for chunk in re.split(r"[,、\s]+", text.strip()):
        if not chunk:
            continue
        m = re.fullmatch(r"(\d+)\s*[-~〜]\s*(\d+)", chunk)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            if 1 <= a and b <= max_positions:
                positions.update(range(a, b + 1))
            else:
                bad.append(chunk)
            continue
        if chunk.isdigit() and 1 <= int(chunk) <= max_positions:
            positions.add(int(chunk))
        else:
            bad.append(chunk)
    return positions, bad


# ---------------------------------------------------------------------------
# 位置ボタン（ドラッグでまとめて選べる）
# ---------------------------------------------------------------------------
class _PositionButton(QPushButton):
    """1つのPallet位置。押した状態のままなぞると連続で選択できる。"""

    def __init__(self, position: int, owner: "PalletCorrectTool", parent=None):
        super().__init__(str(position), parent)
        self.position = position
        self._owner = owner
        self.setFixedSize(46, 34)
        self.setFocusPolicy(Qt.NoFocus)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._owner.begin_paint(self.position)
            event.accept()
            return
        super().mousePressEvent(event)

    def enterEvent(self, event):  # noqa: N802
        self._owner.continue_paint(self.position)
        super().enterEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._owner.end_paint()
        event.accept()


# ---------------------------------------------------------------------------
# 画面
# ---------------------------------------------------------------------------
class PalletCorrectTool(ToolTab):
    TITLE = "Pallet漏検補正"
    DESCRIPTION = ("実物Palletで欠品していた位置を選ぶと、CSVのその位置に空白レコードを挿入して"
                   "corrected CSV を出力します。CSVの行とPallet位置のずれを直すためのものです。")

    SETTINGS_FILE = "pallet_corrector_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)

        self.csv_path = ""
        self.rows: list[list[str]] = []
        self.record_row_indices: list[int] = []
        self.encoding = "cp932"
        self.dialect = csv.excel
        self.columns = 20
        self.missing: set[int] = set()
        self.buttons: dict[int, _PositionButton] = {}
        self._task = None

        self._painting = False
        self._paint_value = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        layout.addWidget(self._build_csv_box())
        layout.addWidget(self._build_output_box())
        layout.addWidget(self._build_pallet_settings())
        layout.addWidget(self._build_model_box(), 1)
        layout.addLayout(self._build_bottom_row())

        self._restore_settings()
        self._rebuild_model()

    # -- CSV ----------------------------------------------------------------
    def _build_csv_box(self) -> SectionBox:
        box = SectionBox("CSV設定", horizontal=True)
        self.bind(box.setTitle, "CSV設定")

        self.csv_label = QLabel()
        self.bind(self.csv_label.setText, "CSVファイル：未選択")
        box.add(self.csv_label)
        box.body().addStretch(1)

        self.btn_csv = QPushButton()
        self.bind(self.btn_csv.setText, "参照")
        self.btn_csv.clicked.connect(self.choose_csv)
        box.add(self.btn_csv)
        return box

    def _build_output_box(self) -> SectionBox:
        box = SectionBox("出力設定")
        self.bind(box.setTitle, "出力設定")

        self.output_path = PathRow("出力フォルダ", mode="folder",
                                   caption="出力フォルダを選択", label_width=110)
        box.add(self.output_path)

        self.use_fixed_dir = QCheckBox()
        self.bind(self.use_fixed_dir.setText, "固定フォルダに自動保存する（保存先を毎回聞かない）")
        box.add(self.use_fixed_dir)
        return box

    # -- Pallet設定 ---------------------------------------------------------
    def _build_pallet_settings(self) -> SectionBox:
        box = SectionBox("Pallet設定")
        self.bind(box.setTitle, "Pallet設定")

        row = QHBoxLayout()
        self.columns_label = QLabel()
        self.bind(self.columns_label.setText, "Pallet列数")
        row.addWidget(self.columns_label)

        self.columns_combo = QComboBox()
        self.columns_combo.addItems(["1×20", "1×25"])
        self.columns_combo.setMaximumWidth(100)
        self.columns_combo.currentTextChanged.connect(self._on_columns_changed)
        row.addWidget(self.columns_combo)

        self.reverse_check = QCheckBox()
        self.bind(self.reverse_check.setText, "読み取り方向を反転する")
        self.reverse_check.toggled.connect(self._on_reverse_changed)
        row.addWidget(self.reverse_check)
        row.addSpacing(16)

        self.range_label = QLabel()
        self.bind(self.range_label.setText, "範囲で指定：")
        row.addWidget(self.range_label)

        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("1-20, 35, 40-45")
        self.range_edit.setMaximumWidth(220)
        self.range_edit.returnPressed.connect(self._apply_range)
        row.addWidget(self.range_edit)

        self.btn_range_add = QPushButton()
        self.bind(self.btn_range_add.setText, "追加")
        self.btn_range_add.clicked.connect(self._apply_range)
        row.addWidget(self.btn_range_add)

        self.btn_range_remove = QPushButton()
        self.bind(self.btn_range_remove.setText, "解除")
        self.btn_range_remove.clicked.connect(lambda: self._apply_range(remove=True))
        row.addWidget(self.btn_range_remove)
        row.addStretch(1)
        box.add(row)

        status_row = QHBoxLayout()
        self.total_label = QLabel()
        self.bind(self.total_label.setText, "CSVレコード数：0")
        status_row.addWidget(self.total_label)

        self.missing_label = QLabel()
        self.bind(self.missing_label.setText, "欠品位置：0")
        self.missing_label.setStyleSheet("font-weight: bold;")
        status_row.addWidget(self.missing_label)
        status_row.addStretch(1)

        self.status_label = QLabel()
        self.bind(self.status_label.setText, "CSVを選択してください")
        status_row.addWidget(self.status_label)
        box.add(status_row)

        self.model_hint = hint_label("")
        self.bind(
            self.model_hint.setText,
            "欠品していた位置をクリック（ドラッグでまとめて選択できます）。"
            "行の左端の → / ← は、その行の読み取り方向です。",
        )
        box.add(self.model_hint)
        return box

    # -- Pallet模型 ---------------------------------------------------------
    def _build_model_box(self) -> SectionBox:
        box = SectionBox("500点Pallet盤面")
        self.bind(box.setTitle, "500点Pallet盤面")

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.grid_holder = QWidget()
        self.grid = QGridLayout(self.grid_holder)
        self.grid.setSpacing(3)
        self.scroll.setWidget(self.grid_holder)
        box.add(self.scroll)
        return box

    def _build_bottom_row(self) -> QHBoxLayout:
        row = QHBoxLayout()

        self.btn_clear = QPushButton()
        self.bind(self.btn_clear.setText, "全部「存在」に戻す")
        self.btn_clear.clicked.connect(self._clear_missing)
        row.addWidget(self.btn_clear)

        self.btn_invert = QPushButton()
        self.bind(self.btn_invert.setText, "選択を反転")
        self.btn_invert.clicked.connect(self._invert_missing)
        row.addWidget(self.btn_invert)
        row.addStretch(1)

        self.btn_generate = QPushButton()
        self.bind(self.btn_generate.setText, "corrected CSV を生成")
        self.btn_generate.setStyleSheet("QPushButton { font-weight: bold; padding: 6px 16px; }")
        self.btn_generate.clicked.connect(self.generate_csv)
        row.addWidget(self.btn_generate)
        return row

    # ------------------------------------------------------------------
    # 模型の組み立て
    # ------------------------------------------------------------------
    def _on_columns_changed(self, text: str) -> None:
        self.columns = 20 if text == "1×20" else 25
        self.missing.clear()
        self._rebuild_model()

    def _on_reverse_changed(self, _checked: bool) -> None:
        self._rebuild_model()

    def _rebuild_model(self) -> None:
        with busy_cursor():
            while self.grid.count():
                item = self.grid.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self.buttons.clear()

            order = snake_display_order(self.columns, self.reverse_check.isChecked())
            row_count = len(order) // self.columns

            for r in range(row_count):
                block = order[r * self.columns:(r + 1) * self.columns]
                # 行頭に行番号と読み取り方向を出す（原版には無い。蛇行の向きが分かる）
                direction = "→" if block[0] < block[-1] else "←"
                head = QLabel(f"{r + 1:>2} {direction}")
                head.setStyleSheet("color: #666666; font-size: 11px;")
                self.grid.addWidget(head, r, 0)

                for c, position in enumerate(block):
                    button = _PositionButton(position, self)
                    self.grid.addWidget(button, r, c + 1)
                    self.buttons[position] = button
                    self._refresh_button(position)

            # 余白は右端の空列に寄せる。これをしないとボタンが右寄せになる。
            self.grid.setColumnMinimumWidth(0, 46)
            self.grid.setColumnStretch(self.columns + 1, 1)
            self.grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)

        self._update_missing_label()

    def _refresh_button(self, position: int) -> None:
        button = self.buttons.get(position)
        if button is None:
            return
        if position in self.missing:
            button.setText(f"{position}\n欠")
            button.setStyleSheet(
                f"QPushButton {{ background: {COLOR_MISMATCH}; border: 2px solid #c00000;"
                f" font-weight: bold; font-size: 10px; }}"
            )
        else:
            button.setText(str(position))
            button.setStyleSheet("QPushButton { font-size: 11px; }")

    def _update_missing_label(self) -> None:
        self.missing_label.setText(f"{self.tr('欠品位置')}：{len(self.missing)}")

    # -- ドラッグ選択 -------------------------------------------------------
    def begin_paint(self, position: int) -> None:
        self._painting = True
        self._paint_value = position not in self.missing
        self._set_missing(position, self._paint_value)

    def continue_paint(self, position: int) -> None:
        if self._painting:
            self._set_missing(position, self._paint_value)

    def end_paint(self) -> None:
        self._painting = False

    def _set_missing(self, position: int, value: bool) -> None:
        if value:
            self.missing.add(position)
        else:
            self.missing.discard(position)
        self._refresh_button(position)
        self._update_missing_label()

    def _apply_range(self, remove: bool = False) -> None:
        text = self.range_edit.text()
        if not text.strip():
            return
        positions, bad = parse_position_ranges(text)
        if bad:
            warn(self, "入力エラー",
                 self.tr("解釈できない指定があります：") + " " + ", ".join(bad[:10]))
        if not positions:
            return
        for position in positions:
            if remove:
                self.missing.discard(position)
            else:
                self.missing.add(position)
            self._refresh_button(position)
        self._update_missing_label()
        self.range_edit.clear()

    def _clear_missing(self) -> None:
        self.missing.clear()
        for position in self.buttons:
            self._refresh_button(position)
        self._update_missing_label()

    def _invert_missing(self) -> None:
        self.missing = set(range(1, MAX_POSITIONS + 1)) - self.missing
        for position in self.buttons:
            self._refresh_button(position)
        self._update_missing_label()

    # ------------------------------------------------------------------
    # CSV
    # ------------------------------------------------------------------
    def choose_csv(self) -> None:
        if self._task is not None:
            return
        start = self.store.get("last_csv_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("Pallet補正対象CSVを選択"), start,
            "CSV (*.csv);;すべてのファイル (*.*)"
        )
        if not path:
            return

        self.btn_csv.setEnabled(False)
        self.btn_generate.setEnabled(False)
        self.status_label.setText(self.tr("CSVをバックグラウンドで読み込み中..."))
        self.set_status(self.status_label.text())

        def work(report, csv_path):
            report("CSV読込中...")
            return csv_path, load_pallet_csv(csv_path)

        self._task = BackgroundTask(work, path, parent=self, workload="heavy_io")
        self._task.finished_ok.connect(self._on_csv_loaded)
        self._task.failed.connect(self._on_csv_load_failed)
        self._task.start()

    def _on_csv_loaded(self, payload) -> None:
        self._task = None
        self.btn_csv.setEnabled(True)
        self.btn_generate.setEnabled(True)
        path, data = payload
        rows, record_indices, encoding, dialect = data
        self.csv_path = path
        self.rows = rows
        self.record_row_indices = record_indices
        self.encoding = encoding
        self.dialect = dialect
        self.csv_label.setText(f"{self.tr('CSVファイル')}：{path}")
        self.total_label.setText(
            f"{self.tr('CSVレコード数')}：{len(record_indices)} / {self.tr('CSV行数')}：{len(rows)}"
        )
        self.status_label.setText(self.tr("読込完了。欠品位置を選んでください。"))
        self.set_status(self.status_label.text())
        self.store.set("last_csv_dir", os.path.dirname(path))
        self.store.save()

    def _on_csv_load_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_csv.setEnabled(True)
        self.btn_generate.setEnabled(True)
        self.status_label.setText(self.tr("CSV読込失敗"))
        error(self, "CSV読込エラー", self.tr("CSVの読み込みに失敗しました。") + f"\n{message}")

    def generate_csv(self) -> None:
        if self._task is not None:
            return
        if not self.csv_path or not self.rows:
            warn(self, "確認", self.tr("先にCSVを選択してください。"))
            return
        if not self.record_row_indices:
            warn(self, "確認", self.tr("CSV中に製品レコードが見つかりません。"))
            return

        missing = sorted(self.missing)
        if not missing:
            if not ask_yes_no(self, "確認",
                              self.tr("欠品位置が1件も選択されていません。")
                              + "\n\n" + self.tr("それでも corrected CSV を別名保存しますか？")):
                return

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        default_name = (os.path.splitext(os.path.basename(self.csv_path))[0]
                        + f"_corrected_{timestamp}.csv")
        fixed_dir = self.output_path.value()
        if self.use_fixed_dir.isChecked():
            if not fixed_dir:
                warn(self, "確認",
                     self.tr("「固定フォルダに自動保存する」が有効ですが、出力フォルダが未設定です。"))
                return
            try:
                os.makedirs(fixed_dir, exist_ok=True)
            except Exception as exc:
                error(self, "出力エラー",
                      self.tr("出力フォルダを作成できません。") + f"\n{fixed_dir}\n{exc}")
                return
            output = os.path.join(fixed_dir, default_name)
        else:
            initial = fixed_dir if fixed_dir and os.path.isdir(fixed_dir) else os.path.dirname(self.csv_path)
            output, _ = QFileDialog.getSaveFileName(
                self, self.tr("corrected CSVを保存"),
                os.path.join(initial, default_name), "CSV (*.csv);;すべてのファイル (*.*)")
            if not output:
                return

        rows = self.rows
        record_indices = list(self.record_row_indices)
        columns = self.columns
        reverse = self.reverse_check.isChecked()
        encoding = self.encoding
        dialect = self.dialect
        original_count = len(record_indices)
        self.btn_generate.setEnabled(False)
        self.btn_csv.setEnabled(False)
        self.status_label.setText(self.tr("corrected CSV をバックグラウンドで生成中..."))
        self.set_status(self.status_label.text())

        def work(report, source_rows, indices, missing_positions, cols, rev, out, enc, dia):
            report("補正行を計算中...")
            result, unresolved = build_corrected_rows(source_rows, indices, missing_positions, cols, rev)
            if unresolved:
                return {"unresolved": unresolved}
            report("CSV保存中...")
            with open(out, "w", encoding=enc, newline="") as f:
                writer = csv.writer(f, dialect=dia, lineterminator="\n")
                for idx, row in enumerate(result, start=1):
                    writer.writerow(row)
                    if idx % 5000 == 0:
                        report.cooperate()
            return {"unresolved": [], "output": out, "original": len(indices),
                    "missing": len(missing_positions)}

        self._task = BackgroundTask(
            work, rows, record_indices, missing, columns, reverse,
            output, encoding, dialect, parent=self, workload="heavy_io")
        self._task.finished_ok.connect(self._on_generate_done)
        self._task.failed.connect(self._on_generate_failed)
        self._task.start()

    def _on_generate_done(self, result: dict) -> None:
        self._task = None
        self.btn_generate.setEnabled(True)
        self.btn_csv.setEnabled(True)
        unresolved = result.get("unresolved", [])
        if unresolved:
            error(self, "位置の対応エラー",
                  self.tr("以下の欠品位置を現在のPallet盤面に対応付けられません：")
                  + "\n" + ", ".join(map(str, unresolved)))
            return
        output = result["output"]
        original_count = result["original"]
        missing_count = result["missing"]
        self.status_label.setText(f"{self.tr('生成完了')}：{output}")
        self.set_status(self.status_label.text())
        missing_text = ", ".join(map(str, sorted(self.missing))) if self.missing else self.tr("なし")
        info(self, "corrected CSV 生成完了",
             self.tr("保存しました。") + "\n\n"
             + f"{self.tr('元の製品レコード数')}：{original_count}\n"
             + f"{self.tr('挿入した空白行数')}：{missing_count}\n"
             + f"{self.tr('補正後の製品レコード数')}：{original_count + missing_count}\n\n"
             + f"{self.tr('欠品位置')}：{missing_text}\n\n"
             + f"{self.tr('保存先')}：\n{output}")

    def _on_generate_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_generate.setEnabled(True)
        self.btn_csv.setEnabled(True)
        self.status_label.setText(self.tr("生成失敗"))
        error(self, "保存失敗", self.tr("corrected CSVの保存に失敗しました。") + f"\n{message}")

    # ------------------------------------------------------------------
    def _restore_settings(self) -> None:
        self.output_path.set_value(self.store.get("output_dir", ""))
        self.use_fixed_dir.setChecked(bool(self.store.get("use_fixed_dir", False)))
        size = self.store.get("size", "1×20")
        if self.columns_combo.findText(size) >= 0:
            self.columns_combo.setCurrentText(size)
        self.columns = 20 if self.columns_combo.currentText() == "1×20" else 25

    def on_close(self) -> bool:
        if self._task is not None:
            self._task.cancel()
        self.store.update({
            "output_dir": self.output_path.value(),
            "use_fixed_dir": self.use_fixed_dir.isChecked(),
            "size": self.columns_combo.currentText(),
        })
        self.store.save()
        return True


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(PalletCorrectTool))
