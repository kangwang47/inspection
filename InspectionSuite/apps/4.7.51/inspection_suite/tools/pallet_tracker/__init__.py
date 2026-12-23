# -*- coding: utf-8 -*-
"""Pallet探針追跡CSV修正（原版【模块11】の移植）。

  tracker.py  Probe追跡そのもの（画面に依存しない）
  csv_ops.py  CSVの読み書き・同期修正（画面に依存しない）
  __init__.py 画面

やること
--------
1. 2〜5枚のCSVを選ぶ（1枚目が基準）
2. 「読み込み・基準作成」で Probe_ID を振る
3. Pallet盤で、そのラウンドに取り出せなかった位置をクリック
4. 「このラウンドを確定して次へ」で前方圧縮し、次のラウンドへ
5. 全ラウンド確定後、修正済みCSVと failure_log を出力

Qt版で良くなったところ
----------------------
* Pallet盤はボタンの上をドラッグしてまとめて選べる
  （原版は1つずつクリック。50個失敗すれば50回クリックだった）
* 座標をまとめて打ち込める（"3,5" / "1-20,3" / "1-5,1-3"）
* 直前のクリックを取り消せる（Ctrl+Z）
* 各行に行番号と読み取り方向（→ / ←）を出したので、蛇行の向きが分かる
* 次のCSVを選んでおけば「あと何個クリックが必要か」を常に表示する
* 出力はバックグラウンドで走り、途中で止められる
"""

from __future__ import annotations

import os
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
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
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.constants import COLOR_MISMATCH
from core.settings import JsonStore
from core.responsive_layout import FlowLayout
from core.toolbase import ToolTab, run_standalone
from core.widgets import (
    LogPanel,
    SectionBox,
    ask_yes_no,
    busy_cursor,
    error,
    hint_label,
    info,
    warn,
)
from core.worker import BackgroundTask

from .csv_ops import process_all_csvs, read_csv_file, count_csv_rows
from .tracker import (
    P5_DEFAULT_HEIGHT,
    P5_DEFAULT_WIDTH,
    P5_ROUND_DEFAULT_FLIPPED,
    ProbeTracker,
)

__all__ = ["PalletTrackerTool"]

COLOR_EMPTY = "#cccccc"

ROUND_NAMES = {1: "第1次（基準）", 2: "第2次", 3: "第3次", 4: "第4次", 5: "第5次"}


# ---------------------------------------------------------------------------
# 座標のまとめ指定（原版には無い）
# ---------------------------------------------------------------------------
_PAIR_RE = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s*,\s*(\d+)(?:\s*-\s*(\d+))?\s*$")


def parse_coord_spec(text: str, width: int, height: int):
    """"3,5" / "1-20,3" / "1-5,1-3" のような指定を座標の集合にする。

    戻り値: (座標の集合, 解釈できなかった断片のリスト)
    区切りは「;」または改行。範囲は X, Y のどちらにも書ける。
    """
    positions = set()
    bad = []
    for chunk in re.split(r"[;\n]+", str(text)):
        if not chunk.strip():
            continue
        m = _PAIR_RE.match(chunk)
        if not m:
            bad.append(chunk.strip())
            continue
        x1, x2, y1, y2 = m.groups()
        x_start, x_end = int(x1), int(x2 or x1)
        y_start, y_end = int(y1), int(y2 or y1)
        if x_start > x_end:
            x_start, x_end = x_end, x_start
        if y_start > y_end:
            y_start, y_end = y_end, y_start
        if not (1 <= x_start and x_end <= width and 1 <= y_start and y_end <= height):
            bad.append(chunk.strip())
            continue
        for y in range(y_start, y_end + 1):
            for x in range(x_start, x_end + 1):
                positions.add((x, y))
    return positions, bad


# ---------------------------------------------------------------------------
# Pallet盤のセル（押したままなぞると連続で選べる）
# ---------------------------------------------------------------------------
class _CellButton(QPushButton):
    def __init__(self, x: int, y: int, owner: "PalletTrackerTool", parent=None):
        super().__init__(f"{x},{y}", parent)
        self.x_pos = x
        self.y_pos = y
        self._owner = owner
        self.setFixedSize(46, 30)
        self.setFocusPolicy(Qt.NoFocus)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._owner.begin_paint(self.x_pos, self.y_pos)
            event.accept()
            return
        super().mousePressEvent(event)

    def enterEvent(self, event):  # noqa: N802
        self._owner.continue_paint(self.x_pos, self.y_pos)
        super().enterEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._owner.end_paint()
        event.accept()


# ---------------------------------------------------------------------------
# 画面
# ---------------------------------------------------------------------------
class PalletTrackerTool(ToolTab):
    TITLE = "プローブ追跡データ補正"
    DESCRIPTION = ("複数回撮影したPallet CSVを突き合わせ、途中で取り出せなかった探針を"
                   "全CSVから同期削除し、座標を基準位置へ揃えます。")

    SETTINGS_FILE = "pallet_tracker_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)
        self.tracker: ProbeTracker | None = None
        self.width = P5_DEFAULT_WIDTH
        self.height = P5_DEFAULT_HEIGHT
        self.current_round = 1
        self.buttons: dict[tuple[int, int], _CellButton] = {}
        self._painting = False
        self._paint_value = True
        self._paint_batch: list[tuple[int, int]] = []
        self._undo_stack: list[list[tuple[int, int]]] = []
        self._task = None
        self._row_count_tasks = {}
        self._row_count_cache = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        self._shell_path_section = self._build_csv_box()
        layout.addWidget(self._shell_path_section)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_pallet_panel())
        splitter.addWidget(self._build_side_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([1100, 420])
        layout.addWidget(splitter, 1)

        self.log = LogPanel()
        self.log.setMaximumHeight(120)
        log_box = SectionBox("ログ")
        self.bind(log_box.setTitle, "ログ")
        log_box.add(self.log)
        layout.addWidget(log_box)

        undo = QShortcut(QKeySequence.Undo, self)
        undo.activated.connect(self.undo_last)

        self._restore_settings()
        self._on_csv_count_changed()

    # ------------------------------------------------------------------
    def prepare_file_shell(self):
        from core.file_workspace import detach_existing_path_panel
        detach_existing_path_panel(self, self._shell_path_section)

    def file_settings_widget(self):
        return self._shell_path_section

    # Step 1: CSV
    # ------------------------------------------------------------------
    def _build_csv_box(self) -> SectionBox:
        box = SectionBox("Step 1: CSVの枚数と各CSVを選択")
        self.bind(box.setTitle, "Step 1: CSVの枚数と各CSVを選択")

        # Header is vertically grouped so the settings remain usable at 250px.
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)
        count_row = QHBoxLayout()
        count_label = QLabel()
        self.bind(count_label.setText, "CSVの枚数（2〜5）")
        count_row.addWidget(count_label)
        self.count_combo = QComboBox()
        self.count_combo.addItems(["2", "3", "4", "5"])
        self.count_combo.setCurrentText("5")
        self.count_combo.currentTextChanged.connect(lambda _t: self._on_csv_count_changed())
        count_row.addWidget(self.count_combo)
        count_row.addStretch(1)
        header_layout.addLayout(count_row)

        dimensions = QHBoxLayout()
        size_x = QLabel()
        self.bind(size_x.setText, "列数(X)")
        dimensions.addWidget(size_x)
        self.width_edit = QLineEdit(str(P5_DEFAULT_WIDTH))
        self.width_edit.setFixedWidth(60)
        dimensions.addWidget(self.width_edit)
        size_y = QLabel()
        self.bind(size_y.setText, "行数(Y)")
        dimensions.addWidget(size_y)
        self.height_edit = QLineEdit(str(P5_DEFAULT_HEIGHT))
        self.height_edit.setFixedWidth(60)
        dimensions.addWidget(self.height_edit)
        dimensions.addStretch(1)
        header_layout.addLayout(dimensions)
        self.btn_init = QPushButton()
        self.bind(self.btn_init.setText, "Step 2: 読み込み・基準作成")
        self.btn_init.clicked.connect(self.initialize_baseline)
        header_layout.addWidget(self.btn_init)
        box.add(header)

        from core.file_workspace import AdaptivePathRows
        self.path_rows = AdaptivePathRows(threshold=480)
        self.csv_edits: dict[int, QLineEdit] = {}
        self.csv_labels: dict[int, QLabel] = {}
        self.csv_buttons: dict[int, QPushButton] = {}
        for r in range(1, 6):
            label = QLabel()
            self.bind(label.setText, ROUND_NAMES[r])
            edit = QLineEdit()
            edit.setPlaceholderText(self.tr("CSVのパス"))
            edit.textChanged.connect(lambda _t: self._update_round_label())
            button = QPushButton()
            self.bind(button.setText, "参照")
            button.clicked.connect(lambda _c=False, rr=r: self.choose_csv(rr))
            self.csv_labels[r] = label
            self.csv_edits[r] = edit
            self.csv_buttons[r] = button
            self.path_rows.add_row(label, edit, button)
        box.add(self.path_rows)

        self.status_label = QLabel()
        self.bind(self.status_label.setText, "CSVの枚数を選び、使用するCSVを選択してください。")
        self.status_label.setStyleSheet("color: #444444;")
        self.status_label.setWordWrap(True)
        box.add(self.status_label)
        return box

    # ------------------------------------------------------------------
    # Pallet盤
    # ------------------------------------------------------------------
    def _build_pallet_panel(self) -> QWidget:
        box = SectionBox("Pallet盤")
        self.bind(box.setTitle, "Pallet盤")
        self.bind(box.setToolTip, "Pallet盤（クリック／ドラッグで失敗位置を記録、もう一度で取消）")

        tools = FlowLayout()
        coord_label = QLabel()
        self.bind(coord_label.setText, "座標でまとめて指定")
        tools.addWidget(coord_label)

        self.coord_edit = QLineEdit()
        self.coord_edit.setPlaceholderText('3,5 ; 1-20,3 ; 1-5,1-3')
        self.coord_edit.returnPressed.connect(lambda: self._apply_coords(False))
        tools.addWidget(self.coord_edit, 1)

        self.btn_add_coords = QPushButton()
        self.bind(self.btn_add_coords.setText, "失敗にする")
        self.btn_add_coords.clicked.connect(lambda: self._apply_coords(False))
        tools.addWidget(self.btn_add_coords)

        self.btn_del_coords = QPushButton()
        self.bind(self.btn_del_coords.setText, "取消する")
        self.btn_del_coords.clicked.connect(lambda: self._apply_coords(True))
        tools.addWidget(self.btn_del_coords)

        self.btn_undo = QPushButton()
        self.bind(self.btn_undo.setText, "元に戻す (Ctrl+Z)")
        self.btn_undo.clicked.connect(self.undo_last)
        tools.addWidget(self.btn_undo)

        self.btn_clear = QPushButton()
        self.bind(self.btn_clear.setText, "このラウンドの記録を全消し")
        self.btn_clear.clicked.connect(self.clear_round)
        tools.addWidget(self.btn_clear)
        box.add(tools)

        self.grid_holder = QWidget()
        self.grid = QGridLayout(self.grid_holder)
        self.grid.setSpacing(2)
        self.grid.setContentsMargins(4, 4, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.grid_holder)
        box.add(scroll)
        return box

    # ------------------------------------------------------------------
    # 右パネル
    # ------------------------------------------------------------------
    def _build_side_panel(self) -> QWidget:
        holder = QWidget()
        holder.setMaximumWidth(430)
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        round_box = SectionBox("現在のラウンド")
        self.bind(round_box.setTitle, "現在のラウンド")

        self.round_label = QLabel()
        self.bind(self.round_label.setText, "（未開始）")
        self.round_label.setWordWrap(True)
        self.round_label.setStyleSheet("font-size: 12px;")
        round_box.add(self.round_label)

        self.flip_check = QCheckBox()
        self.bind(self.flip_check.setText, "このラウンドの前に回収端から供給端へ鏡像反転して戻された")
        self.flip_check.toggled.connect(self._on_flip_changed)
        round_box.add(self.flip_check)

        self.btn_finalize = QPushButton()
        self.bind(self.btn_finalize.setText, "Step 3: このラウンドを確定して次へ")
        self.btn_finalize.clicked.connect(self.finalize_current_round)
        round_box.add(self.btn_finalize)
        layout.addWidget(round_box)

        stat_box = SectionBox("統計")
        self.bind(stat_box.setTitle, "統計")
        self.stat_label = QLabel("")
        self.stat_label.setWordWrap(True)
        self.stat_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        stat_box.add(self.stat_label)
        layout.addWidget(stat_box, 1)

        out_box = SectionBox("Step 4: 出力")
        self.bind(out_box.setTitle, "Step 4: 出力")

        out_hint = QLabel()
        self.bind(out_hint.setText, "出力フォルダ（未指定ならCSV1の隣に Corrected/ を作る）")
        out_hint.setWordWrap(True)
        out_hint.setStyleSheet("color: #666666; font-size: 11px;")
        out_box.add(out_hint)

        out_row = QHBoxLayout()
        from core.file_workspace import file_path_line
        self.out_edit = file_path_line()
        out_row.addWidget(self.out_edit, 1)
        btn_out = QPushButton()
        self.bind(btn_out.setText, "参照")
        btn_out.clicked.connect(self.choose_output_dir)
        out_row.addWidget(btn_out)
        out_box.add(out_row)

        self.btn_export = QPushButton()
        self.bind(self.btn_export.setText, "修正済みCSVとfailure_logを出力")
        self.btn_export.clicked.connect(self.export_results)
        out_box.add(self.btn_export)

        self.btn_stop = QPushButton()
        self.bind(self.btn_stop.setText, "停止")
        self.btn_stop.clicked.connect(self.stop_export)
        self.btn_stop.setEnabled(False)
        out_box.add(self.btn_stop)
        layout.addWidget(out_box)
        return holder

    # ------------------------------------------------------------------
    # CSVの枚数・選択
    # ------------------------------------------------------------------
    def _csv_count(self) -> int:
        try:
            n = int(self.count_combo.currentText())
        except ValueError:
            n = 5
        return max(2, min(5, n))

    @staticmethod
    def _shooting_round_label(internal_round_no: int) -> int:
        """内部の round_no（CSV(N)→CSV(N+1)遷移の番号）を現場用語の「第N輪」に直す。

        第N輪失敗工件 = 第(N-1)輪で撮影済み（CSV(N-1)にある）だが、鏡像を経て
        第N輪供給端に入った後、取り出せず CSV(N) 以降に存在しなくなる工件。
        つまり round_no=1（CSV1→CSV2）は「第2輪失敗」になる。
        """
        return internal_round_no + 1

    def _on_csv_count_changed(self) -> None:
        """枚数が変わったら使わない行を無効化する（ロジック自体は枚数に依存しない）。"""
        count = self._csv_count()
        for r in range(1, 6):
            enabled = r <= count
            self.csv_edits[r].setEnabled(enabled)
            self.csv_buttons[r].setEnabled(enabled)
            self.csv_labels[r].setStyleSheet("" if enabled else "color: #999999;")
            if not enabled:
                self.csv_edits[r].clear()

        if self.tracker is not None:
            self.tracker = None
            self.current_round = 1
            self._clear_grid()
            self.status_label.setText(
                self.tr("CSVの枚数を変更しました。もう一度「読み込み・基準作成」を行ってください。"))
        self._update_round_label()
        self._update_stats()

    def choose_csv(self, round_no: int) -> None:
        start = self.store.get("last_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr(f"第{round_no}次CSVを選択"), start, "CSV (*.csv);;すべてのファイル (*.*)")
        if not path:
            return
        self.csv_edits[round_no].setText(path)
        self._row_count_cache.pop(round_no, None)
        self.store.set("last_dir", os.path.dirname(path))
        self.store.save()
        self._start_row_count(round_no, path)
        self._update_round_label()

    def choose_output_dir(self) -> None:
        start = self.out_edit.text().strip() or self.store.get("last_dir", os.path.expanduser("~"))
        folder = QFileDialog.getExistingDirectory(self, self.tr("出力フォルダを選択"), start)
        if folder:
            self.out_edit.setText(folder)
            self.store.set("output_dir", folder)
            self.store.save()

    # ------------------------------------------------------------------
    # Step 2: 基準作成
    # ------------------------------------------------------------------
    def _start_row_count(self, round_no: int, path: str, callback=None) -> None:
        old = self._row_count_tasks.get(round_no)
        if old is not None:
            old.cancel()

        def work(report, csv_path):
            report(f"CSV{round_no} 行数を確認中...")
            return count_csv_rows(csv_path)

        task = BackgroundTask(work, path, parent=self, workload="heavy_io")
        self._row_count_tasks[round_no] = task

        def done(payload, t=task, r=round_no, p=path):
            if self._row_count_tasks.get(r) is not t:
                return
            self._row_count_tasks.pop(r, None)
            if self.csv_edits[r].text().strip() != p:
                return
            count, enc = payload
            self._row_count_cache[r] = (p, count, enc)
            if callback is not None:
                callback(count, enc)
            self._update_round_label()

        def failed(_message, _detail, t=task, r=round_no):
            if self._row_count_tasks.get(r) is t:
                self._row_count_tasks.pop(r, None)

        task.finished_ok.connect(done)
        task.failed.connect(failed)
        task.start()

    def initialize_baseline(self) -> None:
        csv_count = self._csv_count()
        csv1 = self.csv_edits[1].text().strip()
        if not csv1 or not os.path.isfile(csv1):
            warn(self, "入力エラー", self.tr("第1次（基準）CSVを選択してください。"))
            return

        try:
            width = int(self.width_edit.text())
            height = int(self.height_edit.text())
            if width <= 0 or height <= 0:
                raise ValueError
        except ValueError:
            warn(self, "入力エラー", self.tr("列数・行数は正の整数で指定してください。"))
            return

        cached = self._row_count_cache.get(1)
        if cached and cached[0] == csv1:
            self._complete_baseline(width, height, csv_count, cached[1], cached[2])
            return

        self.status_label.setText(self.tr("CSV1の行数をバックグラウンドで確認中..."))
        self.set_status(self.tr("基準CSVを読み込み中..."))
        self._start_row_count(
            1, csv1,
            callback=lambda count, enc, w=width, h=height, c=csv_count:
                self._complete_baseline(w, h, c, count, enc))

    def _complete_baseline(self, width: int, height: int, csv_count: int,
                           probe_count: int, encoding: str) -> None:
        capacity = width * height
        if probe_count > capacity:
            warn(self, "入力エラー",
                 self.tr("CSV1の行数がPallet容量を超えています。列数・行数の設定を確認してください。")
                 + f"\n{probe_count} > {capacity} (X{width}×Y{height})")
            return

        self.width, self.height = width, height
        self.tracker = ProbeTracker(width=width, height=height, csv_count=csv_count)
        self.tracker.initialize_baseline(probe_count=probe_count)
        self.current_round = 1
        self._undo_stack.clear()

        self.flip_check.blockSignals(True)
        self.flip_check.setChecked(P5_ROUND_DEFAULT_FLIPPED[1])
        self.flip_check.blockSignals(False)

        self.log.append_line(
            f"基準作成完了: CSV1={probe_count}行 (encoding={encoding}), "
            f"CSV枚数={csv_count}, Probe_ID P001〜P{probe_count:03d}")
        self.status_label.setText(
            self.tr("基準作成完了") + f"（{probe_count}）。"
            + self.tr(f"第{self._shooting_round_label(1)}輪の失敗位置をPallet盤で記録してください。"))

        self._draw_pallet()
        self._update_round_label()
        self._update_stats()
        self.mark_file_workspace_ready()

    # ------------------------------------------------------------------
    # Pallet盤の描画
    # ------------------------------------------------------------------
    def _clear_grid(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.buttons.clear()

    def _draw_pallet(self) -> None:
        with busy_cursor():
            self._clear_grid()
            if self.tracker is None:
                return

            physical_map = self.tracker.current_physical_map(self.flip_check.isChecked())

            for y in range(1, self.height + 1):
                # 行頭に行番号と読み取り方向を出す（原版には無い。蛇行の向きが分かる）
                direction = "→" if y % 2 == 1 else "←"
                if self.flip_check.isChecked():
                    direction = "←" if direction == "→" else "→"
                head = QLabel(f"{y:>2} {direction}")
                head.setStyleSheet("color: #666666; font-size: 11px;")
                self.grid.addWidget(head, y - 1, 0)

                for x in range(1, self.width + 1):
                    button = _CellButton(x, y, self)
                    self.grid.addWidget(button, y - 1, x)
                    self.buttons[(x, y)] = button
                    self._refresh_cell(x, y, physical_map.get((x, y)))

            # 余白は右端の空列へ。これをしないとボタンが右寄せになる。
            self.grid.setColumnMinimumWidth(0, 46)
            self.grid.setColumnStretch(self.width + 1, 1)
            self.grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)

    def _refresh_cell(self, x: int, y: int, probe_id=None) -> None:
        button = self.buttons.get((x, y))
        if button is None or self.tracker is None:
            return
        if probe_id is None:
            probe_id = self.tracker.current_physical_map(
                self.flip_check.isChecked()).get((x, y))

        if probe_id is None:
            button.setText("")
            button.setToolTip("")
            button.setEnabled(False)
            button.setStyleSheet(f"QPushButton {{ background: {COLOR_EMPTY}; }}")
            return

        button.setEnabled(True)
        button.setToolTip(f"({x},{y})  {probe_id}")
        failed = probe_id in self.tracker.round_failed_probe_ids.get(self.current_round, set())
        if failed:
            button.setText(f"{x},{y}\n×")
            button.setStyleSheet(
                f"QPushButton {{ background: {COLOR_MISMATCH}; border: 2px solid #c00000;"
                f" font-weight: bold; font-size: 10px; }}")
        else:
            button.setText(f"{x},{y}")
            button.setStyleSheet("QPushButton { font-size: 11px; }")

    # ------------------------------------------------------------------
    # クリック・ドラッグ
    # ------------------------------------------------------------------
    def begin_paint(self, x: int, y: int) -> None:
        if self.tracker is None or self.current_round not in self.tracker.failure_rounds:
            return
        probe_id = self.tracker.probe_id_at_physical(x, y, self.flip_check.isChecked())
        if probe_id is None:
            return
        # なぞり始めた位置が「失敗でない」なら、なぞる先は全部「失敗にする」
        self._paint_value = probe_id not in self.tracker.round_failed_probe_ids[self.current_round]
        self._painting = True
        self._paint_batch = []
        self._set_failed(x, y, self._paint_value)

    def continue_paint(self, x: int, y: int) -> None:
        if self._painting:
            self._set_failed(x, y, self._paint_value)

    def end_paint(self) -> None:
        self._painting = False
        if self._paint_batch:
            self._undo_stack.append(self._paint_batch)
            self._paint_batch = []
            self._update_round_label()
            self._update_stats()

    def _set_failed(self, x: int, y: int, value: bool) -> None:
        """(x,y) の失敗フラグを value にする。実際に変わったときだけ記録する。"""
        if self.tracker is None or self.current_round not in self.tracker.failure_rounds:
            return
        flipped = self.flip_check.isChecked()
        probe_id = self.tracker.probe_id_at_physical(x, y, flipped)
        if probe_id is None:
            return

        failed_now = probe_id in self.tracker.round_failed_probe_ids[self.current_round]
        if failed_now == value:
            return

        self.tracker.toggle_failure(self.current_round, x, y, flipped)
        self._paint_batch.append((x, y))
        self._refresh_cell(x, y, probe_id)

    def undo_last(self) -> None:
        """直前の一連の操作（1クリック、または1回のドラッグ）を取り消す。"""
        if self.tracker is None or not self._undo_stack:
            return
        batch = self._undo_stack.pop()
        flipped = self.flip_check.isChecked()
        for x, y in batch:
            probe_id = self.tracker.probe_id_at_physical(x, y, flipped)
            if probe_id is None:
                continue
            self.tracker.toggle_failure(self.current_round, x, y, flipped)
            self._refresh_cell(x, y, probe_id)
        self.log.append_line(self.tr("元に戻しました。") + f" ({len(batch)})")
        self._update_round_label()
        self._update_stats()

    def clear_round(self) -> None:
        if self.tracker is None or self.current_round not in self.tracker.failure_rounds:
            return
        failed = set(self.tracker.round_failed_probe_ids[self.current_round])
        if not failed:
            return
        if not ask_yes_no(self, "確認",
                          self.tr("このラウンドの失敗記録をすべて消します。よろしいですか？")
                          + f"\n{len(failed)}"):
            return
        self.tracker.round_failed_probe_ids[self.current_round] = set()
        self.tracker.failures = [f for f in self.tracker.failures
                                 if f["round"] != self.current_round]
        self._undo_stack.clear()
        self._draw_pallet()
        self._update_round_label()
        self._update_stats()

    def _apply_coords(self, remove: bool) -> None:
        if self.tracker is None:
            warn(self, "提示", self.tr("先に基準を作成してください。"))
            return
        text = self.coord_edit.text()
        if not text.strip():
            return
        positions, bad = parse_coord_spec(text, self.width, self.height)
        if bad:
            warn(self, "入力エラー",
                 self.tr("解釈できない指定があります：") + " " + ", ".join(bad[:10]))
        if not positions:
            return

        self._paint_batch = []
        for x, y in sorted(positions):
            self._set_failed(x, y, not remove)
        if self._paint_batch:
            self._undo_stack.append(self._paint_batch)
            self._paint_batch = []
        self.coord_edit.clear()
        self._update_round_label()
        self._update_stats()

    def _on_flip_changed(self, _checked: bool) -> None:
        """翻転を切り替えたら盤の並びが変わるので、描き直す。

        失敗記録はProbe_IDで持っているので、翻転を変えても消えない。
        """
        if self.tracker is not None:
            self._draw_pallet()

    # ------------------------------------------------------------------
    # 表示の更新
    # ------------------------------------------------------------------
    def _update_round_label(self) -> None:
        if self.tracker is None:
            self.round_label.setText(self.tr("（未開始）"))
            return
        if self.current_round not in self.tracker.failure_rounds:
            self.round_label.setText(self.tr("（全ラウンド確定済み）"))
            return

        n_failed = len(self.tracker.round_failed_probe_ids.get(self.current_round, set()))
        # このラウンド開始時点の行数＝CSV{current_round}自体の行数。
        # このラウンドでクリックした数だけ、次のCSVの行数が減る。
        start_rows = len(self.tracker.round_start_sequence.get(self.current_round, []))
        next_round = self.current_round + 1
        computed_next = start_rows - n_failed

        lines = [
            f"{self.tr('第')}{self._shooting_round_label(self.current_round)}"
            f"{self.tr('輪の失敗位置')}： CSV{self.current_round} "
            f"{self.tr('にあり')} / CSV{next_round} {self.tr('に無い')}",
            f"CSV{self.current_round} {self.tr('の行数（比較の基準）')}： {start_rows}",
            f"{self.tr('このラウンドでクリックした失敗')}： {n_failed}",
            f"→ {self.tr('確定すると残り')} {computed_next}",
        ]

        # 次のCSVが既に選ばれていれば、その実際の行数と突き合わせる
        # （行数は「予測」ではなく、実際に収集済みのCSVと一致させるべきもの）
        if next_round <= self.tracker.csv_count:
            next_path = self.csv_edits[next_round].text().strip()
            if next_path and os.path.isfile(next_path):
                cached = self._row_count_cache.get(next_round)
                if cached and cached[0] == next_path:
                    actual_next = cached[1]
                    lines.append(f"CSV{next_round} {self.tr('の実際の行数')}： {actual_next}")
                    diff = computed_next - actual_next
                    if diff == 0:
                        lines.append("✓ " + self.tr("クリック数と実際の行数が一致しています"))
                    elif diff > 0:
                        lines.append("⚠ " + self.tr("あと") + f" {diff} "
                                     + self.tr("個、クリックが足りない可能性があります"))
                    else:
                        lines.append("⚠ " + self.tr("クリックが") + f" {-diff} "
                                     + self.tr("個多い可能性があります"))
                else:
                    lines.append(f"CSV{next_round} {self.tr('の実際の行数')}： {self.tr('読み込み中...')}")
                    if next_round not in self._row_count_tasks:
                        self._start_row_count(next_round, next_path)

        self.round_label.setText("\n".join(lines))

    def _update_stats(self) -> None:
        if self.tracker is None:
            self.stat_label.setText("")
            return
        total = len(self.tracker.probes)
        lines = [f"{self.tr('初期Probe')}: {total}（CSV{self.tracker.csv_count}）"]
        for r in self.tracker.failure_rounds:
            label = self._shooting_round_label(r)
            count = len(self.tracker.round_failed_probe_ids[r])
            if r in self.tracker._compacted_rounds:
                lines.append(f"{self.tr('第')}{label}{self.tr('輪の失敗')}: {count}")
            elif r == self.current_round:
                lines.append(f"{self.tr('第')}{label}{self.tr('輪の失敗')}"
                             f"（{self.tr('記録中')}）: {count}")

        if set(self.tracker.failure_rounds).issubset(self.tracker._compacted_rounds):
            keep, failed = self.tracker.compute_keep_and_failed()
            lines.append("")
            lines.append(f"{self.tr('失敗したことのあるProbe')}: {len(failed)}")
            lines.append(f"{self.tr('最終保持')}: {len(keep)}")
            lines.append(f"{self.tr('最終削除')}: {len(failed)}")
        self.stat_label.setText("\n".join(lines))

    # ------------------------------------------------------------------
    # Step 3: ラウンド確定
    # ------------------------------------------------------------------
    def finalize_current_round(self) -> None:
        if self.tracker is None:
            warn(self, "提示", self.tr("先に基準を作成してください。"))
            return
        if self.current_round not in self.tracker.failure_rounds:
            info(self, "提示", self.tr("全ラウンドが確定済みです。"))
            return

        n_failed = len(self.tracker.round_failed_probe_ids.get(self.current_round, set()))
        n_before = len(self.tracker.current_sequence)
        next_csv = self.current_round + 1
        shooting = self._shooting_round_label(self.current_round)

        if not ask_yes_no(
                self, "確認",
                f"{self.tr('第')}{shooting}{self.tr('輪の失敗位置を確定します。')}\n"
                f"{self.tr('このラウンドの失敗')}: {n_failed}\n"
                f"{self.tr('確定後、CSV1〜CSV')}{self.current_round}"
                f"{self.tr('から削除され、CSV')}{next_csv}"
                f"{self.tr('には')} {n_before - n_failed} {self.tr('個だけが残ります。')}\n\n"
                + self.tr("よろしいですか？（確定後は変更できません）")):
            return

        self.tracker.finalize_round(self.current_round)
        self._undo_stack.clear()
        self.log.append_line(
            f"第{shooting}輪の失敗位置を確定: 失敗{n_failed}個を破棄, "
            f"{len(self.tracker.current_sequence)}個が次ラウンドへ")

        last_round = self.tracker.csv_count - 1
        if self.current_round == last_round:
            self.status_label.setText(
                self.tr("全ラウンド確定済み。Step 4でCSVを出力してください。"))
            # failure_rounds の外の値にして「終了」を表す
            self.current_round = self.tracker.csv_count
            for button in self.buttons.values():
                button.setEnabled(False)
        else:
            self.current_round += 1
            # 鏡像は自己逆変換なので、翻転あり／なしが交互に切り替わる。
            # 実際と違えば手動でチェックを変える。
            default_flipped = P5_ROUND_DEFAULT_FLIPPED[self.current_round]
            self.flip_check.blockSignals(True)
            self.flip_check.setChecked(default_flipped)
            self.flip_check.blockSignals(False)
            flip_hint = self.tr("翻転あり") if default_flipped else self.tr("翻転なし")
            next_shooting = self._shooting_round_label(self.current_round)
            self.status_label.setText(
                f"{self.tr('第')}{next_shooting}{self.tr('輪の失敗位置を記録してください')}"
                f"（{self.tr('既定')}: {flip_hint}）。")
            self._draw_pallet()

        self._update_round_label()
        self._update_stats()

    # ------------------------------------------------------------------
    # Step 4: 出力
    # ------------------------------------------------------------------
    def export_results(self) -> None:
        if self.tracker is None:
            warn(self, "提示", self.tr("先に基準を作成してください。"))
            return
        if not set(self.tracker.failure_rounds).issubset(self.tracker._compacted_rounds):
            warn(self, "提示", self.tr("すべてのラウンドを確定してから出力してください。"))
            return

        csv_paths = {}
        for r in range(1, self.tracker.csv_count + 1):
            path = self.csv_edits[r].text().strip()
            if not path or not os.path.isfile(path):
                warn(self, "入力エラー",
                     self.tr("CSVが未指定、または存在しません。") + f"\n{ROUND_NAMES[r]}")
                return
            csv_paths[r] = path

        output_dir = self.out_edit.text().strip()
        if not output_dir:
            output_dir = os.path.join(os.path.dirname(csv_paths[1]), "Corrected")
            self.out_edit.setText(output_dir)

        self.btn_export.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.set_status(self.tr("出力中..."))

        def work(report, paths, tracker, out_dir):
            return process_all_csvs(paths, tracker, out_dir, correct_xy=True,
                                    report=report, cancelled=lambda: report.cancelled)

        self._task = BackgroundTask(work, csv_paths, self.tracker, output_dir, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_exported)
        self._task.failed.connect(self._on_export_failed)
        self._task.start()

    def stop_export(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.set_status(self.tr("停止しています..."))

    def _on_exported(self, result) -> None:
        self._task = None
        self.btn_export.setEnabled(True)
        self.btn_stop.setEnabled(False)

        lines = [f"{self.tr('初期Probe')}: {len(self.tracker.probes)}"
                 f"（CSV{self.tracker.csv_count}）"]
        for r in self.tracker.failure_rounds:
            lines.append(f"{self.tr('第')}{self._shooting_round_label(r)}{self.tr('輪の失敗')}: "
                         f"{len(self.tracker.round_failed_probe_ids[r])}")
        lines.append(f"{self.tr('失敗したことのあるProbe')}: {len(result['failed_probe_ids'])}")
        lines.append(f"{self.tr('最終保持')}: {len(result['keep_probe_ids'])}")
        lines.append("")
        lines.append(self.tr("出力ファイル:"))
        for r in range(1, self.tracker.csv_count + 1):
            detail = result["csv_results"][r]
            lines.append(f"  {ROUND_NAMES[r]}: {detail['output_path']} "
                         f"({detail['output_rows']})")
        lines.append(f"  failure_log: {result['failure_log_path']}")

        summary = "\n".join(lines)
        self.log.append_line(summary)
        self.set_status(self.tr("出力完了"))
        info(self, "出力完了", summary)

    def _on_export_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_export.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.set_status(self.tr("出力に失敗しました。"))
        error(self, "出力エラー", self.tr("CSV出力に失敗しました。") + f"\n{message}")

    # ------------------------------------------------------------------
    def _restore_settings(self) -> None:
        self.out_edit.setText(self.store.get("output_dir", ""))
        self.count_combo.setCurrentText(str(self.store.get("csv_count", 5)))
        self.width_edit.setText(str(self.store.get("width", P5_DEFAULT_WIDTH)))
        self.height_edit.setText(str(self.store.get("height", P5_DEFAULT_HEIGHT)))

    def on_close(self) -> bool:
        for task in list(self._row_count_tasks.values()):
            task.cancel()
        if self._task is not None:
            self._task.cancel()
        self.store.update({
            "output_dir": self.out_edit.text().strip(),
            "csv_count": self._csv_count(),
            "width": self.width_edit.text().strip(),
            "height": self.height_edit.text().strip(),
        })
        self.store.save()
        return True


if __name__ == "__main__":
    raise SystemExit(run_standalone(PalletTrackerTool))
