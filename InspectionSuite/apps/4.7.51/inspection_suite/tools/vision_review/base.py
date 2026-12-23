# -*- coding: utf-8 -*-
"""画像仕分け・精度UP の共通画面（原版【模块06】VisionReviewTabApp に相当）。

原版との一番大きな違い
----------------------
原版は「フル装備の画面を作ってから、ウィジェットツリーを走査して
いらない部分を pack_forget() で隠す」「同じく走査してラベル文字列を
差し替える」という作りだった（_simplify_for_manual / _retitle_accuracy_ui）。
動くが、どこが隠れるのかコードから読み取れず、文言を1文字変えると壊れる。

こちらでは **クラス変数のフラグ** で宣言する。派生クラスの先頭を見れば
2つのタブの違いが全部分かる::

    class PureManualTool(VisionReviewTool):
        SHOW_STATS_PANEL = False
        SHOW_TOOL_STATS = False
        SHOW_WORK_METRICS = True
        ...

判定ロジックと統計は core.py 側にあり、この画面は表示と操作だけを持つ。
"""

from __future__ import annotations

import os
import time
import json
from collections import Counter
from copy import deepcopy

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QSplitter,
    QSpinBox,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.imageloader import ImageLoader
from core.viewport_prefetch import ViewportPrefetchController
from core.settings import JsonStore
from core.tablemodel import NumericSortProxyModel, SimpleTableModel
from core.responsive_layout import FlowLayout, constrain_combo
from core.toolbase import ToolTab
from core.widgets import SectionBox, hint_label, error, info, warn
from core.worker import BackgroundTask
from .save_queue import SaveQueue

from . import core as C
from .imagepanel import SampleImagePanel
from .report_excel import export_accuracy_report

__all__ = ["VisionReviewTool"]

# 行の色（原版の Treeview タグと同じ）
ROW_COLORS = {
    "miss": "#ffb3b3",     # 見逃し
    "false": "#fff2b3",    # 過検出
    "gray": "#eeeeee",     # GRAY
    "manual_ok": "#d9ead3", # OK按钮同色
    "manual_ng": "#ffd9d9", # NG按钮同色
    "unclassified": None,    # 未分类无底色
    "ok": None,
}

ALL_COLUMNS = (
    ("no", "No."),
    ("csv_ts", "CSVタイムスタンプ"),
    ("img_ts", "画像タイムスタンプ"),
    ("csv_result", "装置判定"),
    ("manual_result", "目視判定"),
    ("miss", "見逃し"),
    ("false_alarm", "過検出"),
    ("gray", "GRAY除外"),
    ("ng_tools", "NGツール"),
)

COLUMN_WIDTHS = {
    "no": 55, "csv_ts": 150, "img_ts": 150, "csv_result": 80,
    "manual_result": 90, "miss": 70, "false_alarm": 70, "gray": 80, "ng_tools": 240,
}


class VisionReviewTool(ToolTab):
    """CSV参考つき画像レビューの共通画面。単体では使わず、派生させて使う。"""

    # ---- 派生クラスで切り替える表示内容 --------------------------------
    INPUT_BOX_TITLE = "画像仕分け（画像フォルダ必須、CSVは任意）"
    CSV_BUTTON_TEXT = "任意：確認用CSVを読み込む"
    CSV_SELECT_LABEL = "参考CSV（未選択なら画像仕分け）："
    CSV_COMPARE_TEXT = "参考CSV精度比較"
    IMAGE_BOX_TITLE = "現在のSampleの画像（日付とCSVエラーツールは画像の上に表示）"

    SHOW_CSV_SECTION = True       # CSV選択と読み取り方式の設定
    SHOW_ORDER_CHECK = True       # 「CSV/画像順序確認」ボタン
    SHOW_STATS_PANEL = True       # 8個の基本統計
    SHOW_TOOL_STATS = True        # NGツール統計表
    SHOW_NG_REASON = True         # 判定理由のテキスト欄
    SHOW_WORK_METRICS = False     # 人工作業メトリクス（速度・残り時間）
    SHOW_ANALYSIS_DASH = False    # CSV分析ダッシュボード
    SHOW_IMAGE_REPORT = False     # NG / GRAY画像つきExcelレポート
    REQUIRE_CSV = False           # CSV必須か
    PREPARE_MANUAL_FOLDERS = False

    TABLE_COLUMNS = tuple(key for key, _ in ALL_COLUMNS)
    SPLIT_SIZES = (760, 900)      # 左（表） : 右（画像）の初期幅
    LEFT_MAX_WIDTH = 0            # 0 なら制限なし。画像仕分けタブだけ左を細く固定する。

    SETTINGS_FILE = "vision_review_settings.json"

    # ------------------------------------------------------------------
    # 組み立て
    # ------------------------------------------------------------------
    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)

        self.image_dir: str = ""
        self.csv_paths: list[str] = []
        self.csv_names: list[str] = []
        self.all_csv_records: list[list] = []
        self.selected_csv_index = 0
        self.image_groups: list[dict] = []
        self.samples: list[dict] = []
        self._save_queue = SaveQueue(self)
        self._save_queue.completed.connect(self._on_save_completed)
        self._saving = set()
        self._category_counts = Counter()
        self.current_row = -1
        self._visible_indices: list[int] = []
        self._task = None

        # 人工作業メトリクス用
        self.session_start = time.time()
        self.action_times: list[float] = []
        self.action_count = 0
        self.last_action_time: float | None = None

        self.loader = ImageLoader(self, cache_size=512, max_threads=4)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        self.review_progress = QLabel('未確認 0 / 確認済み 0 / 保存中 0')
        self.review_toolbar=QHBoxLayout();self.review_toolbar.addWidget(self.review_progress,1)
        self.trace_toggle=QPushButton("詳細情報");self.trace_toggle.setCheckable(True)
        self.trace_toggle.toggled.connect(self._toggle_trace_columns);self.review_toolbar.addWidget(self.trace_toggle)
        layout.addLayout(self.review_toolbar)
        self._main_input_box = self._build_input_box()
        layout.addWidget(self._main_input_box)
        if self.SHOW_ANALYSIS_DASH:
            self._analysis_dash = self._build_analysis_dash()
            layout.addWidget(self._analysis_dash)
        if self.SHOW_STATS_PANEL:
            layout.addWidget(self._fold_panel("詳細統計", self._build_stats_panel()))

        left = self._build_left()
        self.sample_list=left
        list_toggle=QPushButton('一覧');list_toggle.setCheckable(True);list_toggle.setChecked(True)
        list_toggle.toggled.connect(left.setVisible);self.review_toolbar.addWidget(list_toggle)
        # No fixed left-pane cap: the user can drag the divider continuously.
        # SPLIT_SIZES still provides a sensible first-open default.

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(self._build_right())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes(list(self.SPLIT_SIZES))
        layout.addWidget(splitter, 1)

        self._install_shortcuts()
        self._restore_settings()
        self._on_read_mode_changed()

        if self.SHOW_WORK_METRICS:
            self._metric_timer = QTimer(self)
            self._metric_timer.timeout.connect(self._update_work_metrics)
            self._metric_timer.start(1000)

    def _fold_panel(self, title, panel):
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        toggle = QPushButton(title + ' ▾')
        toggle.setCheckable(True)
        toggle.toggled.connect(panel.setVisible)
        toggle.toggled.connect(lambda opened: toggle.setText(title + (' ▴' if opened else ' ▾')))
        inline = self.review_toolbar if title == '詳細統計' else (getattr(self, '_review_image_actions', None) if title == '判定理由・検査ツール' else None)
        if inline is not None:
            inline.addWidget(toggle)
            box.addWidget(panel);panel.show();holder.hide()
            toggle.toggled.connect(holder.setVisible)
        else:
            box.addWidget(toggle);box.addWidget(panel);panel.hide()
        return holder

    def prepare_file_shell(self):
        """Shell-only: remove large input area from foreground, without losing controls."""
        if getattr(self, '_main_input_box', None) is not None:
            self.layout().removeWidget(self._main_input_box)
            self._main_input_box.hide()
        if getattr(self, '_analysis_dash', None) is not None:
            self.layout().removeWidget(self._analysis_dash)
            self._analysis_dash.hide()

    def file_settings_widget(self):
        from .file_panel import ReviewFilePanel
        if not hasattr(self, '_file_panel'):
            self._file_panel = ReviewFilePanel(self)
        return self._file_panel

    # -- 入力 ---------------------------------------------------------------
    def _build_input_box(self) -> SectionBox:
        box = SectionBox(self.INPUT_BOX_TITLE)
        self.bind(box.setTitle, self.INPUT_BOX_TITLE)

        # 画像フォルダ（どちらのタブでも必須）
        image_row = QHBoxLayout()
        self.image_dir_label = QLabel()
        self.bind(self.image_dir_label.setText, "画像：未選択")
        image_row.addWidget(self.image_dir_label, 1)

        self.btn_image_dir = QPushButton()
        self.bind(self.btn_image_dir.setText, "JPG画像フォルダを選択")
        self.btn_image_dir.clicked.connect(self.choose_image_dir)
        image_row.addWidget(self.btn_image_dir)
        box.add(image_row)

        if self.SHOW_CSV_SECTION:
            csv_row = QHBoxLayout()
            self.csv_path_label = QLabel()
            self.bind(self.csv_path_label.setText, "CSV：未選択")
            csv_row.addWidget(self.csv_path_label, 1)

            self.btn_csv = QPushButton()
            self.bind(self.btn_csv.setText, self.CSV_BUTTON_TEXT)
            self.btn_csv.clicked.connect(self.choose_csv)
            csv_row.addWidget(self.btn_csv)
            box.add(csv_row)

            select_row = QHBoxLayout()
            self.csv_select_label = QLabel()
            self.bind(self.csv_select_label.setText, self.CSV_SELECT_LABEL)
            select_row.addWidget(self.csv_select_label)

            self.csv_combo = QComboBox()
            constrain_combo(self.csv_combo, 18)
            self.csv_combo.currentIndexChanged.connect(self._on_csv_selection_changed)
            select_row.addWidget(self.csv_combo, 1)

            self.btn_compare = QPushButton()
            self.bind(self.btn_compare.setText, self.CSV_COMPARE_TEXT)
            self.btn_compare.clicked.connect(self.show_csv_accuracy_comparison)
            select_row.addWidget(self.btn_compare)
            box.add(select_row)

            mode_row = QHBoxLayout()
            self.mode_label = QLabel()
            self.bind(self.mode_label.setText, "CSVと画像の対応方式：")
            mode_row.addWidget(self.mode_label)

            self.mode_group = QButtonGroup(self)
            self.radio_timestamp = QRadioButton()
            self.bind(self.radio_timestamp.setText, "タイムスタンプで直接照合")
            self.radio_timestamp.setChecked(True)
            self.mode_group.addButton(self.radio_timestamp, 0)
            mode_row.addWidget(self.radio_timestamp)

            self.radio_anchor = QRadioButton()
            self.bind(self.radio_anchor.setText, "先頭画像を指定して順番に対応")
            self.mode_group.addButton(self.radio_anchor, 1)
            mode_row.addWidget(self.radio_anchor)
            self.mode_group.idToggled.connect(lambda _i, on: on and self._on_read_mode_changed())

            self.anchor_label = QLabel()
            self.bind(self.anchor_label.setText, "先頭画像タイムスタンプ：")
            mode_row.addWidget(self.anchor_label)

            self.anchor_combo = QComboBox()
            self.anchor_combo.setEditable(True)
            constrain_combo(self.anchor_combo, 15)
            mode_row.addWidget(self.anchor_combo)

            self.btn_use_current = QPushButton()
            self.bind(self.btn_use_current.setText, "選択中の画像を使う")
            self.btn_use_current.clicked.connect(self._use_current_as_anchor)
            mode_row.addWidget(self.btn_use_current)
            mode_row.addStretch(1)
            box.add(mode_row)

        action_row = QHBoxLayout()
        self.status_label = QLabel()
        self.bind(self.status_label.setText, "データ読み込み待機中")
        action_row.addWidget(self.status_label, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(160)
        self.progress.hide()
        action_row.addWidget(self.progress)

        save_text = "作業状態をバックアップ" if self.SHOW_IMAGE_REPORT else "選択状態を保存"
        self.btn_workspace_save = QPushButton(save_text)
        self.btn_workspace_save.setToolTip("現在の精度UP作業状態を工程フォルダーへバックアップします" if self.SHOW_IMAGE_REPORT else "画像・CSVの選択状態を保存します")
        self.btn_workspace_save.clicked.connect(self.save_workspace_state)
        action_row.addWidget(self.btn_workspace_save)

        restore_text = "作業状態を復元" if self.SHOW_IMAGE_REPORT else "選択状態を復元"
        self.btn_workspace_restore = QPushButton(restore_text)
        self.btn_workspace_restore.setToolTip("現在の検証主フォルダーに保存した精度UPバックアップから復元します" if self.SHOW_IMAGE_REPORT else "保存した画像/CSVのパスを復元し、そのまま読み込みます")
        self.btn_workspace_restore.clicked.connect(self.restore_workspace_backup if self.SHOW_IMAGE_REPORT else self.restore_workspace_state)
        action_row.addWidget(self.btn_workspace_restore)

        self.btn_load = QPushButton()
        self.bind(self.btn_load.setText, "読み込み")
        self.btn_load.clicked.connect(self.load_data)
        action_row.addWidget(self.btn_load)

        if self.SHOW_ORDER_CHECK:
            self.btn_check = QPushButton()
            self.bind(self.btn_check.setText, "CSV/画像順序確認")
            self.btn_check.clicked.connect(self.timestamp_check)
            action_row.addWidget(self.btn_check)

        self.btn_export = QPushButton()
        self.bind(self.btn_export.setText, "目視判定を出力")
        self.btn_export.clicked.connect(self.export_manual)
        action_row.addWidget(self.btn_export)

        if self.SHOW_IMAGE_REPORT:
            self.btn_image_report = QPushButton()
            self.bind(self.btn_image_report.setText, "精度評価Excelレポート")
            self.btn_image_report.clicked.connect(self.export_image_report)
            action_row.addWidget(self.btn_image_report)

        self.btn_import = QPushButton()
        self.bind(self.btn_import.setText, "目視判定を読み込み（画像振り分け）")
        self.btn_import.clicked.connect(self.import_manual_result)
        action_row.addWidget(self.btn_import)
        box.add(action_row)
        return box

    # -- CSV分析ダッシュボード（精度UPのみ） --------------------------------
    def _build_analysis_dash(self) -> SectionBox:
        box = SectionBox("CSV分析サマリ", horizontal=True)
        self.bind(box.setTitle, "CSV分析サマリ")

        self.analysis_label = QLabel()
        self.bind(self.analysis_label.setText, "CSVと画像を読み込むと分析サマリを表示します")
        box.add(self.analysis_label)
        box.body().addStretch(1)

        for ja_label, mode in (
            ("全部", "all"), ("不一致のみ", "mismatch"),
            ("見逃しのみ", "miss"), ("過検出のみ", "false_alarm"), ("CSV NG", "csv_ng"),
        ):
            button = QPushButton()
            self.bind(button.setText, ja_label)
            button.clicked.connect(lambda _c=False, m=mode: self._show_filtered_rows(m))
            box.add(button)
        return box

    # -- 基本統計 -----------------------------------------------------------
    STAT_NAMES = [
        "総Sample", "目視結果 NG", "VTV9000判定 NG", "見逃し", "過検出",
        "GRAY", "有効Sample", "有効Sample 見逃し", "有効Sample 過検出",
    ]

    def _build_stats_panel(self) -> SectionBox:
        box = SectionBox("基本統計")
        self.bind(box.setTitle, "基本統計")

        grid = QGridLayout()
        grid.setSpacing(4)
        self.stat_labels: dict[str, QLabel] = {}

        for i, name in enumerate(self.STAT_NAMES):
            cell = QWidget()
            mini = QVBoxLayout(cell)
            mini.setContentsMargins(2, 0, 2, 0)
            mini.setSpacing(3)
            title = QLabel(name.replace("VTV9000判定", "装置判定").replace("目視結果", "目視判定"))
            title.setAlignment(Qt.AlignCenter)
            title.setStyleSheet('font-size:13px;color:#334155;font-weight:500')
            mini.addWidget(title)
            value = QLabel('0')
            value.setAlignment(Qt.AlignCenter)
            value.setStyleSheet('font-size:18px;font-weight:700;color:#0f172a')
            mini.addWidget(value)
            self.stat_labels[name] = value
            grid.addWidget(cell, 0, i)
            grid.setColumnStretch(i, 1)

        box.add(grid)
        return box

    # -- 左側（Sample表・判定ボタン・ツール統計） ---------------------------
    def _build_left(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.model = SimpleTableModel(row_color=self._row_color)
        self.proxy = NumericSortProxyModel()
        self.proxy.setSourceModel(self.model)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        # Qtの既定は降順。明示しないと No が逆順に並び、行の対応もずれる。
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._on_row_selected())
        self._viewport_prefetch = ViewportPrefetchController(
            self.table, self.loader, self._paths_for_proxy_row, self.image_panel_size_for_prefetch,
            parent=self, visible_delay_ms=300, expanded_delay_ms=500, window_multiplier=3,
            max_visible_rows=64,
        )
        # Sample list and NG tool statistics are independently adjustable.
        # Judgement buttons stay with the list, never buried in a scroll view.
        sample_area = QWidget()
        sample_layout = QVBoxLayout(sample_area)
        sample_layout.setContentsMargins(0, 0, 0, 0)
        sample_layout.setSpacing(4)
        if self.SHOW_ANALYSIS_DASH:
            filter_bar = FlowLayout()
            filter_bar.setSpacing(3)
            for label, mode in (("全部", "all"), ("未確認", "unreviewed"), ("不一致", "mismatch"),
                                ("見逃し", "miss"), ("過検出", "false_alarm"), ("CSV NG", "csv_ng")):
                btn = QPushButton(label)
                btn.clicked.connect(lambda _c=False, m=mode: self._show_filtered_rows(m))
                filter_bar.addWidget(btn)
            sample_layout.addLayout(filter_bar)
        sample_layout.addWidget(self.table, 1)
        # Judgement controls live next to the image, not below the sample table.

        if self.SHOW_TOOL_STATS:
            layout.addWidget(sample_area, 1)
            layout.addWidget(self._fold_panel("検査ツール別集計", self._build_tool_stats()))
        else:
            layout.addWidget(sample_area, 1)

        self.bind_hook(self._rebuild_headers)
        return holder

    def _build_judge_row(self) -> QVBoxLayout:
        wrap = QVBoxLayout()
        wrap.setSpacing(4)

        self.judge_hint = hint_label("")
        self.bind(
            self.judge_hint.setText,
            "目視判定：1=OK / 2=NG / 3=GRAY（Spaceで次へ）",
        )
        wrap.addWidget(self.judge_hint)

        # 1段目：判定と移動。ここは左パネルを細くしても潰れないよう最小限に絞る。
        row = FlowLayout()
        row.setSpacing(4)
        for ja_label, value, color in (
            ("OK (1)", "OK", "#d9ead3"),
            ("NG (2)", "NG", "#ffd9d9"),
            ("GRAY (3)", "GRAY", "#e8e8e8"),
        ):
            button = QPushButton()
            self.bind(button.setText, ja_label)
            button.setMinimumWidth(66)
            button.setStyleSheet(f"QPushButton {{ background: {color}; font-weight: bold; padding: 6px 8px; }}")
            button.clicked.connect(lambda _c=False, v=value: self.set_manual_result(v))
            row.addWidget(button)

        row.addSpacing(8)
        self.btn_prev = QPushButton("←")
        self.btn_prev.setMaximumWidth(38)
        self.btn_prev.setToolTip(self.tr("前へ"))
        self.btn_prev.clicked.connect(lambda: self._move_selection(-1))
        row.addWidget(self.btn_prev)

        self.btn_next = QPushButton("→")
        self.btn_next.setMaximumWidth(38)
        self.btn_next.setToolTip(self.tr("次へ"))
        self.btn_next.clicked.connect(lambda: self._move_selection(1))
        row.addWidget(self.btn_next)
        row.addStretch(1)
        wrap.addLayout(row)

        # 2段目：連続作業のオプションと絞り込み。
        row2 = FlowLayout()
        row2.setSpacing(4)

        # 原版には無い。連続分類のとき、判定したら自動で次へ送る。
        self.auto_advance = QCheckBox()
        self.bind(self.auto_advance.setText, "判定したら自動で次へ")
        self.auto_advance.setChecked(True)
        row2.addWidget(self.auto_advance)
        row2.addStretch(1)

        # CSVを使わないタブでは「CSVエラーのみ」は意味を持たないので出さない。
        if self.SHOW_CSV_SECTION:
            self.btn_csv_error_only = QPushButton()
            self.bind(self.btn_csv_error_only.setText, "CSVエラーのみ")
            self.btn_csv_error_only.clicked.connect(lambda: self._show_filtered_rows("csv_ng"))
            row2.addWidget(self.btn_csv_error_only)

        self.btn_show_all = QPushButton()
        self.bind(self.btn_show_all.setText, "全部表示")
        self.btn_show_all.clicked.connect(lambda: self._show_filtered_rows("all"))
        row2.addWidget(self.btn_show_all)

        wrap.addLayout(row2)
        return wrap

    def _build_tool_stats(self) -> SectionBox:
        box = SectionBox("NGツール統計")
        self.bind(box.setTitle, "NGツール統計")
        self.bind(box.setToolTip, "NGツール統計（同一Sample内の同一ツールは1回のみ）")

        self.tool_model = SimpleTableModel()
        self.tool_model.set_left_align_columns([0])
        self.tool_proxy = NumericSortProxyModel()
        self.tool_proxy.setSourceModel(self.tool_model)

        self.tool_table = QTableView()
        self.tool_table.setModel(self.tool_proxy)
        self.tool_table.setSortingEnabled(True)
        self.tool_table.sortByColumn(1, Qt.DescendingOrder)  # NG件数の多い順
        self.tool_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tool_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tool_table.verticalHeader().setVisible(False)
        self.tool_table.doubleClicked.connect(self._on_tool_double_clicked)
        box.add(self.tool_table)

        hint = hint_label("")
        self.bind(hint.setText, "行をダブルクリックすると、そのツールでNGになったSampleだけを表に絞り込みます。")
        box.add(hint)

        self.bind_hook(self._rebuild_tool_headers)
        return box

    # -- 右側（作業メトリクス・情報・画像・理由） ---------------------------
    def _build_right(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        if self.SHOW_WORK_METRICS:
            metric_box = SectionBox("画像仕分けの作業データ")
            self.bind(metric_box.setTitle, "画像仕分けの作業データ")
            self.metric_label = QLabel()
            self.bind(self.metric_label.setText, "人工作業：分類待ち")
            self.metric_label.setStyleSheet("color: #1F4E78; font-weight: bold;")
            self.metric_label.setWordWrap(True)
            metric_box.add(self.metric_label)
            layout.addWidget(self._fold_panel("作業状況", metric_box))

        self.info_label = QLabel()
        self.bind(self.info_label.setText, "左側のSampleを選択してください")
        self.info_label.setStyleSheet("font-weight: bold;")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        image_box = SectionBox("画像プレビュー")
        self.bind(image_box.setTitle, "画像プレビュー")
        self.bind(image_box.setToolTip, self.IMAGE_BOX_TITLE)
        self.image_panel = SampleImagePanel(self.loader)
        self.preview_empty=QLabel('データを読み込み、確認するサンプルを選択してください。')
        self.preview_empty.setWordWrap(True);self.preview_empty.setAlignment(Qt.AlignCenter)
        image_box.add(self.preview_empty)
        self.image_panel.hide()
        image_box.add(self.image_panel)
        layout.addWidget(image_box, 1)
        self.judgement_controls = QWidget()
        self.judgement_controls.setLayout(self._build_judge_row())
        layout.addWidget(self.judgement_controls)

        image_actions = FlowLayout()
        self._review_image_actions=image_actions
        image_hint = hint_label("")
        self.bind(image_hint.setText, "ダブルクリックで拡大")
        image_actions.addWidget(image_hint, 1)
        self.btn_four_image_viewer = QPushButton()
        self.bind(self.btn_four_image_viewer.setText, "4枚を別ウィンドウで拡大")
        self.btn_four_image_viewer.clicked.connect(self.image_panel.open_four_image_viewer)
        image_actions.addWidget(self.btn_four_image_viewer)
        layout.addLayout(image_actions)

        if self.SHOW_NG_REASON:
            reason_box = SectionBox("現在のSampleのNGツール / 判定理由")
            self.bind(reason_box.setTitle, "現在のSampleのNGツール / 判定理由")
            self.reason_text = QTextEdit()
            self.reason_text.setReadOnly(True)
            self.reason_text.setMaximumHeight(160)
            reason_box.add(self.reason_text)
            layout.addWidget(self._fold_panel("判定理由・検査ツール", reason_box))

        return holder

    def _install_shortcuts(self) -> None:
        QShortcut(QKeySequence("1"), self, activated=lambda: self.set_manual_result("OK"))
        QShortcut(QKeySequence("2"), self, activated=lambda: self.set_manual_result("NG"))
        QShortcut(QKeySequence("3"), self, activated=lambda: self.set_manual_result("GRAY"))
        QShortcut(QKeySequence(Qt.Key_Space), self, activated=lambda: self._move_selection(1))
        QShortcut(QKeySequence("F5"), self, activated=self.load_data)

    # ------------------------------------------------------------------
    # 表
    # ------------------------------------------------------------------
    def _rebuild_headers(self) -> None:
        labels = dict(ALL_COLUMNS)
        headers = [self.tr(labels[key]) for key in self.TABLE_COLUMNS]
        self.model.set_headers(headers)
        if "ng_tools" in self.TABLE_COLUMNS:
            self.model.set_left_align_columns([self.TABLE_COLUMNS.index("ng_tools")])

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        for i, key in enumerate(self.TABLE_COLUMNS):
            self.table.setColumnWidth(i, COLUMN_WIDTHS.get(key, 90))
        self._toggle_trace_columns(self.trace_toggle.isChecked())
        header.setStretchLastSection(True)

    def _toggle_trace_columns(self,expanded):
        for key in ('img_ts','csv_ts','ng_tools','gray'):
            if key in self.TABLE_COLUMNS:self.table.setColumnHidden(self.TABLE_COLUMNS.index(key),not expanded)

    def _rebuild_tool_headers(self) -> None:
        if not self.SHOW_TOOL_STATS:
            return
        self.tool_model.set_headers([
            self.tr("ツール名"), self.tr("NG Sample数"),
            self.tr("総Sampleに対する割合"), self.tr("GRAY除外後の割合"),
        ])
        self.tool_table.setColumnWidth(0, 240)
        for i in (1, 2, 3):
            self.tool_table.setColumnWidth(i, 140)

    @staticmethod
    def _row_color(_row: int, values):
        # 末尾2つは表示しない隠し値： [..., tag, sample_index]
        return ROW_COLORS.get(values[-2] if len(values) >= 2 else "ok")

    def _sample_row_values(self, idx: int, sample: dict) -> list:
        miss, false_alarm, gray = C.row_status(sample)
        sample["excluded"] = gray
        names = C.ng_tool_names(sample)

        manual_result = sample.get("manual_result", "")
        all_values = {
            "no": idx + 1,
            "csv_ts": sample["timestamp"],
            "img_ts": sample["image_timestamp"],
            "csv_result": sample["csv_result"],
            "manual_result": (manual_result or self.tr("未分類")) + {"saving": " / 保存中", "failed": " / 保存失敗"}.get(sample.get("save_state"), ""),
            "miss": "✓" if miss else "",
            "false_alarm": "✓" if false_alarm else "",
            "gray": "✓" if gray else "",
            "ng_tools": "、".join(names),
        }
        row = [all_values[key] for key in self.TABLE_COLUMNS]
        if self.PREPARE_MANUAL_FOLDERS:
            row.append({"OK": "manual_ok", "NG": "manual_ng", "GRAY": "gray"}
                       .get(manual_result, "unclassified"))
        else:
            row.append(C.row_tag(sample))
        row.append(idx)                 # Sample本体への参照
        return row

    def _populate_table(self, indices=None) -> None:
        if indices is None:
            indices = range(len(self.samples))
        self._visible_indices = list(indices)
        self._row_indices = {idx: row for row, idx in enumerate(self._visible_indices)}
        rows = [self._sample_row_values(i, self.samples[i]) for i in self._visible_indices]
        self.model.set_rows(rows)
        if hasattr(self, "_viewport_prefetch"):
            self._viewport_prefetch.warm_now()

    def _refresh_visible_row(self, sample_index: int) -> None:
        """1行だけ更新する。

        set_rows() で全体を作り直すとモデルがリセットされ、選択・スクロール
        位置・並べ替えが毎回飛ぶ。「判定してすぐ次へ」を何百回も繰り返す
        画面なので、ここは1行更新でなければならない。
        """
        row = self._row_indices.get(sample_index, -1)
        if row >= 0:
            self.model.update_row(row, self._sample_row_values(sample_index, self.samples[sample_index]))

    def _show_filtered_rows(self, mode: str) -> None:
        """原版の「只看CSV错误」「全部」および精度UPの絞り込みボタン。"""
        keep = []
        for idx, sample in enumerate(self.samples):
            manual = sample.get("manual_result")
            csv_result = sample.get("csv_result")
            if mode == "unreviewed":
                if manual in ("OK", "NG", "GRAY"): continue
            elif mode == "mismatch":
                if manual == csv_result or manual == "GRAY" or csv_result not in ("OK", "NG"):
                    continue
            elif mode == "miss":
                if not (manual == "NG" and csv_result == "OK"):
                    continue
            elif mode == "false_alarm":
                if not (manual == "OK" and csv_result == "NG"):
                    continue
            elif mode == "csv_ng":
                if csv_result != "NG":
                    continue
            keep.append(idx)

        self._populate_table(keep)
        if self.proxy.rowCount():
            self.table.selectRow(0)
        self.mark_file_workspace_ready()
        self.set_status(self.tr("表示件数") + f": {len(keep)} / {len(self.samples)}")

    def _selected_sample_indices(self) -> list[int]:
        result = []
        for index in self.table.selectionModel().selectedRows():
            source = self.proxy.mapToSource(index)
            row = self.model.rows()[source.row()]
            result.append(row[-1])
        return sorted(set(result))

    def _current_sample_index(self) -> int:
        indices = self._selected_sample_indices()
        return indices[0] if indices else -1

    # ------------------------------------------------------------------
    # 共通Workspace（手動レビュー / 精度UP 共用）
    # ------------------------------------------------------------------
    WORKSPACE_STATE_FILE = "vision_review_workspace.json"

    def _workspace_project_key(self) -> str:
        from core.project_state import project_key
        return project_key([self.image_dir, *self.csv_paths])

    def _workspace_current_project_key(self) -> str:
        from core.paths import data_path
        key = self._workspace_project_key()
        if key != "default":
            return key
        pointer = data_path("projects", "vision_review", self.SETTINGS_FILE + ".json")
        try:
            with open(pointer, "r", encoding="utf-8") as f:
                return str(json.load(f).get("project", "default"))
        except Exception:
            return "default"

    def _workspace_state_path(self) -> str:
        from core.paths import data_path
        from core.project_state import project_data_path
        from core.project_state import project_key
        key = self._workspace_current_project_key()
        path = project_data_path(key, "vision_review", self.WORKSPACE_STATE_FILE)
        legacy = data_path(self.WORKSPACE_STATE_FILE)
        if not os.path.isfile(path) and os.path.isfile(legacy):
            try:
                with open(legacy, "r", encoding="utf-8-sig") as f:
                    old = json.load(f)
                old_key = project_key([old.get("image_dir", ""), *old.get("csv_paths", [])])
                if old_key == key:
                    return legacy
            except Exception:
                pass
        return path

    def _backup_workspace_state(self, payload: dict, main_folder: str) -> str:
        from core.project_state import validation_backup_root
        from datetime import datetime
        root = validation_backup_root(main_folder, "AccuracyUP")
        os.makedirs(root, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        snapshot = os.path.join(root, stamp + ".json")
        with open(snapshot, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        snapshots = sorted(
            (os.path.join(root, name) for name in os.listdir(root) if name.endswith(".json")),
            key=os.path.getmtime,
            reverse=True,
        )
        for old in snapshots[20:]:
            try:
                os.remove(old)
            except OSError:
                pass
        return snapshot

    def save_workspace_state(self) -> None:
        payload = {
            "image_dir": self.image_dir,
            "csv_paths": list(self.csv_paths),
            "selected_csv_index": int(self.selected_csv_index),
            "read_mode": self._read_mode(),
            "anchor_timestamp": self._anchor_timestamp() if self.SHOW_CSV_SECTION else "",
            "saved_at": time.strftime("%Y/%m/%d %H:%M:%S"),
        }
        path = self._workspace_state_path()
        tmp = path + ".tmp"
        try:
            from core.project_state import project_main_folder
            main_folder = project_main_folder([payload["image_dir"], *payload["csv_paths"]])
            if not main_folder and os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8-sig") as f:
                        old = json.load(f)
                    main_folder = project_main_folder([old.get("image_dir", ""), *old.get("csv_paths", [])])
                except Exception:
                    pass
            if not main_folder:
                main_folder = QFileDialog.getExistingDirectory(self, self.tr("精度UPの主フォルダーを選択"))
                if not main_folder:
                    return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            snapshot = self._backup_workspace_state(payload, main_folder)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            from core.paths import data_path
            pointer = data_path("projects", "vision_review", self.SETTINGS_FILE + ".json")
            os.makedirs(os.path.dirname(pointer), exist_ok=True)
            from core.project_state import project_key
            saved_key = project_key([payload.get("image_dir", ""), *payload.get("csv_paths", [])])
            with open(pointer, "w", encoding="utf-8") as f:
                json.dump({"project": saved_key}, f)
        except Exception as exc:
            try:
                if os.path.isfile(tmp): os.remove(tmp)
            except Exception:
                pass
            error(self, "状態保存失敗", str(exc))
            return
        self.set_status(self.tr("現在の作業状態を工程フォルダーへバックアップしました") + "：" + snapshot)

    def restore_workspace_state(self, backup_path: str | None = None) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了していません。しばらくしてから再試行してください。")
            return
        path = backup_path or self._workspace_state_path()
        if not os.path.isfile(path):
            warn(self, "状態復元", self.tr("保存済みのファイル選択状態がありません。"))
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                payload = json.load(f)
        except Exception as exc:
            error(self, "状態復元失敗", str(exc)); return

        missing = []
        image_dir = str(payload.get("image_dir", "") or "")
        csv_paths = [str(x) for x in payload.get("csv_paths", []) if str(x)]
        if image_dir and os.path.isdir(image_dir):
            self.image_dir = image_dir
            self.image_dir_label.setText(f"{self.tr('画像')}：{image_dir}")
        elif image_dir:
            missing.append("画像: " + image_dir)

        valid_csv = []
        for csv_path in csv_paths:
            if os.path.isfile(csv_path): valid_csv.append(csv_path)
            else: missing.append("CSV: " + csv_path)
        if self.SHOW_CSV_SECTION:
            self.csv_paths = valid_csv
            self.csv_names = [f"{i + 1}. {os.path.basename(x)}" for i, x in enumerate(valid_csv)]
            self.selected_csv_index = min(int(payload.get("selected_csv_index", 0) or 0), max(0, len(valid_csv)-1))
            self._refresh_csv_combo()
            self.csv_path_label.setText(
                f"CSV：{len(valid_csv)}  |  " + " / ".join(os.path.basename(x) for x in valid_csv)
                if valid_csv else "CSV：未選択"
            )
            mode = str(payload.get("read_mode", "timestamp"))
            if mode == "anchor_sequence": self.radio_anchor.setChecked(True)
            else: self.radio_timestamp.setChecked(True)
            anchor = str(payload.get("anchor_timestamp", "") or "")
            if anchor: self.anchor_combo.setCurrentText(anchor)

        if missing:
            warn(self, "一部のパスを復元できません", "\n".join(missing))
        can_load = bool(self.image_dir and os.path.isdir(self.image_dir)) and (not self.REQUIRE_CSV or bool(self.csv_paths))
        if can_load:
            self.set_status(self.tr("前回のファイル選択状態を復元しました。読み込みを開始します..."))
            QTimer.singleShot(0, self.load_data)
        else:
            self.set_status(self.tr("復元できるパスだけ反映しました"))

    def restore_workspace_backup(self) -> None:
        from core.project_state import project_data_path, project_main_folder, validation_backup_root
        main_folder = project_main_folder([self.image_dir, *self.csv_paths])
        if not main_folder:
            state_path = self._workspace_state_path()
            try:
                with open(state_path, "r", encoding="utf-8-sig") as f:
                    payload = json.load(f)
                main_folder = project_main_folder([payload.get("image_dir", ""), *payload.get("csv_paths", [])])
            except Exception:
                pass
        if not main_folder:
            main_folder = QFileDialog.getExistingDirectory(self, self.tr("精度UPの主フォルダーを選択"))
            if not main_folder:
                return
        root = validation_backup_root(main_folder, "AccuracyUP")
        if not os.path.isdir(root) or not any(name.endswith(".json") for name in os.listdir(root)):
            legacy = project_data_path(self._workspace_current_project_key(), "vision_review", "backups")
            if os.path.isdir(legacy) and any(name.endswith(".json") for name in os.listdir(legacy)):
                root = legacy
        if not os.path.isdir(root) or not any(name.endswith(".json") for name in os.listdir(root)):
            warn(self, "作業状態を復元", self.tr("この精度UPフォルダーにバックアップがありません。") + "\n\n" + root)
            return
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("作業状態バックアップを選択"), root,
            self.tr("JSONファイル (*.json)"),
        )
        if path:
            self.restore_workspace_state(backup_path=path)

    # ------------------------------------------------------------------
    # ファイル選択
    # ------------------------------------------------------------------
    def choose_image_dir(self) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了していません。しばらくしてから再試行してください。")
            return
        start = self.image_dir or self.store.get("last_image_dir", os.path.expanduser("~"))
        path = QFileDialog.getExistingDirectory(
            self, self.tr("JPG/JPEG画像フォルダを選択（BMP・TXT等は無視されます）"), start
        )
        if path:
            if self.PREPARE_MANUAL_FOLDERS:
                try:
                    for category in ("OK", "NG", "GRAY"):
                        os.makedirs(os.path.join(path, category), exist_ok=True)
                except OSError as exc:
                    error(self, "フォルダ作成失敗", f"{path}\n{exc}")
                    return
            self.image_dir = path
            self.image_dir_label.setText(f"{self.tr('画像')}：{path}")
            self.store.set("last_image_dir", path)
            self.store.save()

    def choose_csv(self) -> None:
        start = self.store.get("last_csv_dir", os.path.expanduser("~"))
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("同じ画像と比較するCSVを複数選択"), start,
            "CSV (*.csv);;すべてのファイル (*.*)"
        )
        if not paths:
            return
        self.csv_paths = list(paths)
        self.csv_names = [f"{i + 1}. {os.path.basename(x)}" for i, x in enumerate(self.csv_paths)]
        self.selected_csv_index = 0
        self._refresh_csv_combo()
        self.csv_path_label.setText(
            f"CSV：{len(self.csv_paths)}  |  " + " / ".join(os.path.basename(x) for x in self.csv_paths)
        )
        self.store.set("last_csv_dir", os.path.dirname(paths[0]))
        self.store.save()
        # CSVを選び直した時点で、画面下部の既存結果は旧読込結果であることを明示する。
        self.set_status(self.tr("CSVを選択しました。対応方法と先頭画像を設定し、「読み込み」をクリックして再度関連付けてください。"))
        self.btn_load.setStyleSheet("QPushButton { background: #fff2b3; font-weight: bold; }")

    def _refresh_csv_combo(self) -> None:
        if not self.SHOW_CSV_SECTION:
            return
        self.csv_combo.blockSignals(True)
        self.csv_combo.clear()
        if self.csv_names:
            self.csv_combo.addItems(self.csv_names)
            self.csv_combo.setCurrentIndex(min(self.selected_csv_index, len(self.csv_names) - 1))
        else:
            self.csv_combo.addItem(self.tr("CSV未選択（画像仕分け）"))
        self.csv_combo.blockSignals(False)

    def _read_mode(self) -> str:
        if not self.SHOW_CSV_SECTION:
            return "timestamp"
        return "anchor_sequence" if self.mode_group.checkedId() == 1 else "timestamp"

    def _anchor_timestamp(self) -> str:
        return self.anchor_combo.currentText().strip() if self.SHOW_CSV_SECTION else ""

    def _on_read_mode_changed(self) -> None:
        if not self.SHOW_CSV_SECTION:
            return
        is_anchor = self._read_mode() == "anchor_sequence"
        self.anchor_combo.setEnabled(is_anchor)
        self.btn_use_current.setEnabled(is_anchor)
        mode_text = self.tr("タイムスタンプで直接照合") if not is_anchor else self.tr("先頭画像を指定して順番に対応")
        self.set_status(self.tr("読み取り方式") + "：" + mode_text)

    def _use_current_as_anchor(self) -> None:
        idx = self._current_sample_index()
        if idx < 0:
            info(self, "先頭タイムスタンプ", self.tr("先に画像を読み込み、Sampleを選択してください。"))
            return
        ts = self.samples[idx].get("image_timestamp", "")
        if not ts:
            return
        self.anchor_combo.setCurrentText(ts)
        self.radio_anchor.setChecked(True)
        self._on_read_mode_changed()

    # ------------------------------------------------------------------
    # 読み込み
    # ------------------------------------------------------------------
    def load_data(self) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了していません。しばらくしてから再試行してください。")
            return
        if self.REQUIRE_CSV and not self.csv_paths:
            warn(self, "精度UP", self.tr("先にCSVを1つ以上選んでください。"))
            return
        if not self.image_dir or not os.path.isdir(self.image_dir):
            warn(self, "読み込み", self.tr("画像フォルダが存在しません。"))
            return
        if self.csv_paths and any(not os.path.isfile(x) for x in self.csv_paths):
            warn(self, "読み込み", self.tr("選択した参考CSVに存在しないファイルがあります。"))
            return

        self.btn_load.setEnabled(False)
        self.progress.show()
        self.set_status(self.tr("読み込み中..."))

        paths = list(self.csv_paths)
        image_dir = self.image_dir
        read_mode = self._read_mode()
        include_root = self.PREPARE_MANUAL_FOLDERS

        def work(report):
            records = []
            for i, path in enumerate(paths, start=1):
                report(f"CSV {i}/{len(paths)}")
                recs, _enc = C.vr_parse_csv(path)
                records.append(recs)

            # 通常のtimestamp照合ではCSVに画像キーが既にある。全画像走査は不要。
            # CSV無しの画像仕分け、または画像順を基準にするanchor_sequenceだけ
            # 従来の走査を互換フォールバックとして残す。
            if any(records) and read_mode == "timestamp" and self.REQUIRE_CSV:
                report("画像パスを準備中...")
                groups = C.vr_resolve_images_from_records(image_dir, records, report=report)
            else:
                report("画像フォルダを走査中（互換モード）...")
                groups = C.vr_scan_images(image_dir, report=report, include_root=include_root)
            return records, groups

        self._task = BackgroundTask(work, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_loaded)
        self._task.failed.connect(self._on_load_failed)
        self._task.start()

    def _on_loaded(self, payload) -> None:
        self._task = None
        records, groups = payload
        self.btn_load.setEnabled(True)
        self.btn_load.setStyleSheet("")
        self.progress.hide()

        if not groups:
            error(self, "読み込み失敗",
                  self.tr("選択したフォルダに命名規則に合うJPG/JPEG画像がありません。") + "\n"
                  + self.tr("認識するのは 15桁タイムスタンプ_1.jpg 〜 _4.jpg のみです。"))
            return

        self.all_csv_records = records
        self.image_groups = groups
        self.loader.clear()
        # 読み込みに使ったフォルダを必ず表示に反映する
        self.image_dir_label.setText(f"{self.tr('画像')}：{self.image_dir}")
        if self.SHOW_CSV_SECTION and self.csv_paths:
            self.csv_path_label.setText(
                f"CSV：{len(self.csv_paths)}  |  " + " / ".join(os.path.basename(x) for x in self.csv_paths)
            )

        if self.SHOW_CSV_SECTION:
            timestamps = sorted({g.get("timestamp", "") for g in groups if g.get("timestamp")})
            self.anchor_combo.blockSignals(True)
            current = self.anchor_combo.currentText().strip()
            self.anchor_combo.clear()
            self.anchor_combo.addItems(timestamps)
            self.anchor_combo.setCurrentText(current or (timestamps[0] if timestamps else ""))
            self.anchor_combo.blockSignals(False)

        self._refresh_csv_combo()

        try:
            self.samples = C.build_samples(
                self.image_groups, self.all_csv_records,
                mode=self._read_mode(), anchor_timestamp=self._anchor_timestamp(),
            )
        except Exception as exc:
            error(self, "読み込み失敗", str(exc))
            return

        C.apply_selected_csv(self.samples, self.all_csv_records, self.selected_csv_index)
        self._populate_table()
        self.refresh_statistics()

        # 作業メトリクスをリセット
        self.session_start = time.time()
        self.action_times = []
        self.action_count = 0
        self.last_action_time = None

        counts = " / ".join(str(len(x)) for x in self.all_csv_records) if self.all_csv_records else self.tr("なし")
        matched = sum(1 for x in self.samples if x.get("csv_result") in ("OK", "NG"))
        unmatched = max(0, len(self.samples) - matched)
        csv_ng = sum(1 for x in self.samples if x.get("csv_result") == "NG")
        specific_tool_ng = sum(
            1 for x in self.samples
            if x.get("csv_result") == "NG" and x.get("ng_tools")
        )
        unresolved_tool_ng = sum(
            1 for x in self.samples
            if x.get("csv_result") == "NG" and x.get("unresolved_ng_reason")
        )
        mode_text = "順番に対応" if self._read_mode() == "anchor_sequence" else "タイムスタンプで照合"
        self.set_status(
            f"{self.tr('読み込み完了')} | {self.tr('画像Sample')}={len(self.image_groups)}"
            f" | CSV={counts} | {self.tr('CSV照合')}={matched} | "
            f"{self.tr('未照合')}={unmatched} | CSV NG={csv_ng} | "
            f"{self.tr('具体NG工具あり')}={specific_tool_ng} | "
            f"{self.tr('主判定NGのみ')}={unresolved_tool_ng} | {mode_text}"
        )
        if self.all_csv_records and matched == 0:
            warn(self, "CSV対応警告",
                 self.tr("CSVを読み込みましたが、画像に関連付けられたレコードがありません。対応方法と先頭画像を確認してから、再度読み込んでください。"))

        if self.proxy.rowCount():
            self.table.selectRow(0)

    def _on_load_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_load.setEnabled(True)
        self.progress.hide()
        error(self, "読み込み失敗", message)

    # ------------------------------------------------------------------
    # CSV切り替え・比較
    # ------------------------------------------------------------------
    def _on_csv_selection_changed(self, index: int) -> None:
        if not self.csv_names or index < 0:
            return
        self.selected_csv_index = index
        if not self.samples:
            return
        C.apply_selected_csv(self.samples, self.all_csv_records, self.selected_csv_index)
        self._populate_table(self._visible_indices)
        self.refresh_statistics()
        self.set_status(self.tr("表示対象") + f"：{self.csv_names[index]}")

    def show_csv_accuracy_comparison(self) -> None:
        if not self.all_csv_records:
            warn(self, "参考CSV精度比較",
                 self.tr("現在は画像仕分けモードです。先に参考CSVを選んでください。"))
            return
        from .dialogs import CsvComparisonDialog

        rows = []
        for i, name in enumerate(self.csv_names):
            total, match, miss, false_alarm, csv_ng = C.accuracy_for_csv(self.samples, i)
            rate = match / total if total else 0
            rows.append([name, total, match, f"{rate:.2%}", miss, false_alarm, csv_ng, rate])
        CsvComparisonDialog(rows, self).exec()

    # ------------------------------------------------------------------
    # 判定
    # ------------------------------------------------------------------
    def set_manual_result(self, result: str) -> None:
        indices = self._selected_sample_indices()
        if not indices:
            warn(self, "確認", self.tr("先にSampleを選択してください。"))
            return

        if result not in ("OK", "NG", "GRAY"):
            return
        if any(idx in self._saving for idx in indices):
            warn(self, "保存中", "選択したサンプルを保存中です。しばらくしてから再判定してください。")
            return
        if self._task is not None and self._task.is_running:
            return

        now = time.time()
        if self.last_action_time is not None:
            dt = now - self.last_action_time
            if 0.05 <= dt <= 600:
                self.action_times.append(dt)
        self.last_action_time = now
        self.action_count += len(indices)

        for idx in indices:
            sample = self.samples[idx]
            if sample.get("manual_result") == result and sample.get("save_state") != "failed":
                continue
            sample["save_state"] = "saving"
            sample["requested_result"] = result
            self._saving.add(idx)
            self._refresh_visible_row(idx)
            self._save_queue.submit(idx, deepcopy(sample), self.image_dir, result)

        self._update_review_progress()
        if self.auto_advance.isChecked() and len(indices) == 1:
            self._move_selection(1)
        else:
            self._on_row_selected()

    def _on_save_completed(self, idx, moved, result, message):
        sample = self.samples[idx]
        sample["images"] = moved["images"]
        self._saving.discard(idx)
        if message:
            sample["save_state"] = "failed"
            sample["save_error"] = message
            self.set_status("保存に失敗しました：" + message + "。再度判定して保存をやり直してください。")
        else:
            old = sample.get("manual_result", "")
            self._category_counts[old] -= 1
            self._category_counts[result] += 1
            sample["manual_result"] = result
            sample["excluded"] = result == "GRAY"
            sample["save_state"] = "saved"
            sample.pop("save_error", None)
        self._refresh_visible_row(idx)
        self.refresh_statistics(recount=False)
        if self._current_sample_index() == idx:
            self._on_row_selected()

    def _move_selection(self, offset: int) -> None:
        count = self.proxy.rowCount()
        if not count:
            return
        rows = self.table.selectionModel().selectedRows()
        current = rows[0].row() if rows else -1
        target = max(0, min(count - 1, current + offset)) if current >= 0 else 0
        self.table.selectRow(target)
        self.table.scrollTo(self.proxy.index(target, 0))

    # ------------------------------------------------------------------
    # 選択時の表示
    # ------------------------------------------------------------------
    def _on_row_selected(self) -> None:
        idx = self._current_sample_index()
        if idx < 0 or idx >= len(self.samples):
            self.image_panel.clear()
            self.image_panel.hide();self.preview_empty.show()
            return

        self.preview_empty.hide();self.image_panel.show()
        self.current_row = idx
        sample = self.samples[idx]
        self.loader.cancel_pending()
        self.image_panel.show_sample(sample)
        self._update_info_label(idx, sample)
        if self.SHOW_NG_REASON:
            self._update_reason_text(sample)
        self._viewport_prefetch.schedule()

    def _update_info_label(self, idx: int, sample: dict) -> None:
        csv_result = sample.get("csv_result", "")
        manual_result = sample.get("manual_result", "")
        if manual_result == "GRAY":
            status = "⚪ GRAY"
        elif csv_result == manual_result:
            status = self.tr("正常")
        elif not csv_result:
            status = self.tr("画像仕分け")
        else:
            status = self.tr("その他")

        self.info_label.setText(
            f"No. {idx + 1}/{len(self.samples)}   装置判定：{csv_result or '-'}   目視判定：{manual_result}   {status}"
        )
        self.info_label.setToolTip(
            f"CSVタイムスタンプ：{sample.get('timestamp') or '-'}\n画像タイムスタンプ：{sample.get('image_timestamp') or '-'}"
        )

    def _update_reason_text(self, sample: dict) -> None:
        names = C.ng_tool_names(sample)
        csv_result = sample.get("csv_result", "")
        manual_result = sample.get("manual_result", "")

        if names:
            text = f"【{self.tr('NGツール')}】\n\n" + "\n".join(f"・{name}" for name in names)
        elif csv_result == "NG":
            text = f"【{self.tr('参考CSV')}】\n\n" + self.tr("CSV判定はNGですが、具体的なエラーツールを解析できませんでした。")
        elif csv_result:
            text = f"【{self.tr('参考CSV')}】\n\n" + self.tr("CSV判定はOKで、エラーツールはありません。")
        else:
            text = f"【{self.tr('画像仕分け')}】\n\n" + self.tr("CSV未読み込みです。4枚の画像を見て OK / NG / GRAY を選んでください。")

        if csv_result == "OK" and manual_result == "NG":
            text += "\n\n🔴 " + self.tr("判定理由：見逃し")
        elif csv_result == "NG" and manual_result == "OK":
            text += "\n\n🟨 " + self.tr("判定理由：過検出")
        elif manual_result == "GRAY":
            text += "\n\n⚪ " + self.tr("判定理由：GRAY（統計から除外）")

        self.reason_text.setPlainText(text)

    def image_panel_size_for_prefetch(self) -> tuple[int, int]:
        if hasattr(self, "image_panel"):
            return self.image_panel._tile_size()
        return (420, 260)

    def _paths_for_proxy_row(self, proxy_row: int) -> list[str]:
        if not (0 <= proxy_row < self.proxy.rowCount()):
            return []
        source = self.proxy.mapToSource(self.proxy.index(proxy_row, 0))
        rows = self.model.rows()
        if not source.isValid() or not (0 <= source.row() < len(rows)):
            return []
        try:
            sample_index = int(rows[source.row()][-1])
            sample = self.samples[sample_index]
        except (TypeError, ValueError, IndexError):
            return []
        paths = []
        for info in (sample.get("images", {}) or {}).values():
            if isinstance(info, dict) and info.get("path"):
                paths.append(info["path"])
        return paths

    def _prefetch_around(self, idx: int) -> None:
        """次の数Sampleを先読みしておく。連続分類が体感で速くなる。"""
        ahead = [self.samples[i] for i in range(idx + 1, min(idx + 4, len(self.samples)))]
        if idx > 0:
            ahead.append(self.samples[idx - 1])
        if ahead:
            self.image_panel.prefetch_samples(ahead)

    # ------------------------------------------------------------------
    # 統計
    # ------------------------------------------------------------------
    def _update_review_progress(self):
        done = sum(self._category_counts[value] for value in ('OK', 'NG', 'GRAY'))
        self.review_progress.setText(f'未確認 {max(0, len(self.samples)-done)} / 確認済み {done} / 保存中 {len(self._saving)}')

    def refresh_statistics(self, recount=True) -> None:
        if recount:
            self._category_counts = Counter(x.get("manual_result", "") for x in self.samples)
        self._update_review_progress()
        if self.SHOW_STATS_PANEL:
            values = C.calculate_statistics(self.samples)
            for name, text in values.items():
                if name in self.stat_labels:
                    self.stat_labels[name].setText(text)

        if self.SHOW_TOOL_STATS:
            self.tool_model.set_rows(C.calculate_tool_statistics(self.samples))

        if self.SHOW_WORK_METRICS:
            self._update_work_metrics()

        if self.SHOW_ANALYSIS_DASH:
            self._update_analysis_dash()

    def _update_analysis_dash(self) -> None:
        if self.samples and self.all_csv_records:
            total, match, miss, false_alarm, csv_ng = C.accuracy_for_csv(self.samples, self.selected_csv_index)
        else:
            total = match = miss = false_alarm = csv_ng = 0
        accuracy = match / total if total else 0
        self.analysis_label.setText(
            f"{self.tr('有効Sample')} {total}  |  {self.tr('一致率')} {accuracy:.2%}  |  "
            f"{self.tr('一致')} {match}  |  {self.tr('見逃し')} {miss}  |  "
            f"{self.tr('過検出')} {false_alarm}  |  CSV NG {csv_ng}"
        )

    @staticmethod
    def _format_elapsed(seconds) -> str:
        seconds = max(0, int(seconds))
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    def _update_work_metrics(self) -> None:
        if not self.SHOW_WORK_METRICS:
            return
        elapsed = max(0.001, time.time() - self.session_start)
        total = len(self.samples)
        ok, ng, gray = (self._category_counts[k] for k in ("OK", "NG", "GRAY"))
        done = ok + ng + gray
        avg = (sum(self.action_times) / len(self.action_times)) if self.action_times else 0
        speed = (self.action_count / (elapsed / 60)) if self.action_count else 0
        remaining = max(0, total - done)
        eta = remaining * avg if avg > 0 else ((remaining / speed * 60) if speed > 0 else 0)

        self.metric_label.setText(
            f"{self.tr('経過')} {self._format_elapsed(elapsed)}  |  "
            f"{self.tr('操作')} {self.action_count}  |  "
            f"{self.tr('平均')} {avg:.2f}{self.tr('秒/組')}  |  "
            f"{self.tr('速度')} {speed:.1f}{self.tr('組/分')}  |  "
            f"{self.tr('画像Sample')} {total}  |  OK {ok} / NG {ng} / GRAY {gray} / "
            f"{self.tr('未分類')} {remaining}  |  "
            f"{self.tr('残り見込み')} "
            f"{self._format_elapsed(eta) if eta > 0 else ('00:00:00' if remaining == 0 else '--:--:--')}"
        )

    # ------------------------------------------------------------------
    # NGツール表からの絞り込み
    # ------------------------------------------------------------------
    def _on_tool_double_clicked(self, index) -> None:
        source = self.tool_proxy.mapToSource(index)
        rows = self.tool_model.rows()
        if source.row() >= len(rows):
            return
        tool_name = rows[source.row()][0]

        keep = [
            i for i, sample in enumerate(self.samples)
            if sample["manual_result"] != "GRAY"
            and any(tool["name"] == tool_name for tool in sample["ng_tools"])
        ]
        if not keep:
            return
        self._populate_table(keep)
        self.table.selectAll()
        self.set_status(f"{tool_name}: {len(keep)} " + self.tr("件を絞り込みました"))

    # ------------------------------------------------------------------
    # 確認・出力・読み込み
    # ------------------------------------------------------------------
    def timestamp_check(self) -> None:
        if not self.samples:
            warn(self, "確認", self.tr("先に画像フォルダを読み込んでください。CSVは無くても構いません。"))
            return
        try:
            lines = C.timestamp_check_lines(
                self.samples, self.image_groups, self.all_csv_records,
                self.csv_names, self._read_mode(), self._anchor_timestamp(),
            )
        except Exception as exc:
            error(self, "確認", str(exc))
            return
        info(self, "CSV / 画像の対応確認", "\n".join(lines))

    def export_manual(self) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了してから出力してください。")
            return
        if not self.samples:
            warn(self, "出力", self.tr("データがありません。"))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("目視判定結果を出力"), "manual_result.csv", "CSV (*.csv)"
        )
        if not path:
            return
        try:
            C.export_manual_csv(path, self.samples)
        except Exception as exc:
            error(self, "出力失敗", str(exc))
            return
        info(self, "出力完了", self.tr("目視判定結果を保存しました：") + f"\n{path}")

    def export_image_report(self) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了してから出力してください。")
            return
        """精度UPの総覧・混同行列・NGツール統計・代表画像をExcelへ出力する。"""
        if not self.samples:
            warn(self, "出力", self.tr("データがありません。")); return
        miss_total=sum(1 for s in self.samples if s.get("manual_result")=="NG" and s.get("csv_result")=="OK")
        false_total=sum(1 for s in self.samples if s.get("manual_result")=="OK" and s.get("csv_result")=="NG")
        gray_total=sum(1 for s in self.samples if s.get("manual_result")=="GRAY")
        dialog=QDialog(self);dialog.setWindowTitle(self.tr("精度評価Excel評価報告書出力"));form=QFormLayout(dialog)
        miss_spin=QSpinBox(dialog);miss_spin.setRange(0,miss_total);miss_spin.setValue(min(20,miss_total));miss_spin.setSpecialValueText(self.tr("出力しない"));form.addRow(self.tr("見逃し画像Case")+f"（{self.tr('最大')} {miss_total}）",miss_spin)
        false_spin=QSpinBox(dialog);false_spin.setRange(0,false_total);false_spin.setValue(min(20,false_total));false_spin.setSpecialValueText(self.tr("出力しない"));form.addRow(self.tr("過検出画像Case")+f"（{self.tr('最大')} {false_total}）",false_spin)
        gray_spin=QSpinBox(dialog);gray_spin.setRange(0,gray_total);gray_spin.setValue(min(10,gray_total));gray_spin.setSpecialValueText(self.tr("出力しない"));form.addRow(self.tr("GRAY画像Case")+f"（{self.tr('最大')} {gray_total}）",gray_spin)
        note_edit=QPlainTextEdit(dialog);note_edit.setPlaceholderText(self.tr("変更内容・考察など（任意）"));note_edit.setMaximumHeight(90);form.addRow(self.tr("備考 / 変更内容"),note_edit)
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel,parent=dialog);buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);form.addRow(buttons)
        if dialog.exec()!=QDialog.Accepted:return
        default_name=time.strftime("inspection_accuracy_report_%Y%m%d_%H%M%S.xlsx")
        path,_=QFileDialog.getSaveFileName(self,self.tr("精度評価レポートを保存"),default_name,"Excel (*.xlsx)")
        if not path:return
        if not path.lower().endswith('.xlsx'):path+='.xlsx'
        samples=list(self.samples);csv_name=self.csv_names[self.selected_csv_index] if self.csv_names else ""
        miss_limit=miss_spin.value();false_limit=false_spin.value();gray_limit=gray_spin.value();note=note_edit.toPlainText().strip()
        self.btn_image_report.setEnabled(False);self.progress.show();self.set_status(self.tr("精度評価レポートを作成中..."))
        def work(report):
            return export_accuracy_report(path,samples,miss_limit=miss_limit,false_limit=false_limit,gray_limit=gray_limit,source_csv=csv_name,note=note,report=report)
        self._report_task=BackgroundTask(work,parent=self,workload="interactive");self._report_task.progress.connect(self.set_status);self._report_task.finished_ok.connect(self._on_image_report_exported);self._report_task.failed.connect(self._on_image_report_failed);self._report_task.start()

    def _on_image_report_exported(self,payload) -> None:
        self.btn_image_report.setEnabled(True);self.progress.hide();self._report_task=None
        path,miss_count,false_count,gray_count,missing_count=payload;self.set_status(self.tr("精度評価評価報告書出力完了"))
        text=self.tr("精度評価レポートを保存しました：")+f"\n{path}\n見逃し: {miss_count} / 過検出: {false_count} / GRAY: {gray_count}"
        if missing_count:text+="\n"+self.tr("読み込めなかった画像")+f": {missing_count}"
        info(self,"出力完了",text)

    def _on_image_report_failed(self,message: str,_detail: str) -> None:
        self.btn_image_report.setEnabled(True);self.progress.hide();self._report_task=None;error(self,"出力失敗",message)

    def import_manual_result(self) -> None:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了していません。しばらくしてから再試行してください。")
            return
        if not self.samples:
            warn(self, "確認", self.tr("先に画像（必要ならCSVも）を読み込んでください。"))
            return
        if not self.image_dir or not os.path.isdir(self.image_dir):
            warn(self, "確認", self.tr("画像フォルダが設定されていません。"))
            return

        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("目視判定結果（CSV / Excel）を選択"), "",
            "CSV / Excel (*.csv *.xlsx *.xlsm);;CSV (*.csv);;Excel (*.xlsx *.xlsm);;すべてのファイル (*.*)"
        )
        if not path:
            return

        try:
            records = C.read_manual_result_file(path)
        except Exception as exc:
            error(self, "読み込みエラー", self.tr("ファイルの読み込みに失敗しました。") + f"\n{exc}")
            return

        if not records:
            info(self, "読み込み完了",
                 self.tr("有効な目視判定レコード（Manual_Result列がOK/NG/GRAYの行）が見つかりませんでした。"))
            return

        updated, move_errors, _changed = C.apply_imported_records(self.samples, self.image_dir, records)
        self.loader.clear()
        self._populate_table(self._visible_indices)
        self.refresh_statistics()

        summary = f"{updated} " + self.tr("件のSampleに目視判定を適用し、画像を振り分けました。")
        if move_errors:
            summary += "\n" + self.tr("画像移動でエラーが発生したSample：") + f"{move_errors}"
        info(self, "読み込み完了", summary)

    # ------------------------------------------------------------------
    def _restore_settings(self) -> None:
        last_dir = self.store.get("last_image_dir", "")
        if last_dir and os.path.isdir(last_dir):
            self.image_dir = last_dir
            self.image_dir_label.setText(f"{self.tr('画像')}：{last_dir}")

    def on_dispose(self):
        self._save_queue.shutdown()
        self.loader.close()
        if hasattr(self, "_metric_timer"):
            self._metric_timer.stop()

    def on_close(self) -> bool:
        if self._saving:
            warn(self, "保存中", "画像の移動が完了するまでタブを閉じられません。")
            return False
        self.store.set("last_image_dir", self.image_dir)
        self.store.save()
        return True

