# -*- coding: utf-8 -*-
"""検査ツール別解析（原版【模块03】の移植）。

検査機CSVの R ブロックからツールごとの測定値を取り出し、
ツール／メトリクス単位で統計・グラフ・異常値検出を行う。

  core.py   解析・統計・異常値検出（画面に依存しない）
  chart.py  グラフ描画（matplotlib の Figure に描くだけ）

Qt版で良くなったところ
----------------------
* CSVの解析はバックグラウンドで走る（大きいCSVは数秒かかるため）
* グラフに matplotlib の標準ツールバーが付き、拡大・移動・PNG保存ができる
* 統計値・異常値の表は列見出しクリックで並べ替えできる
* ツリーの検索がインクリメンタル（打つそばから絞り込まれる）
"""

from __future__ import annotations

import os
import re
import tempfile
import time

from PySide6.QtCore import Qt, QCoreApplication, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import lazy
from core.settings import JsonStore
from core.tablemodel import NumericSortProxyModel, SimpleTableModel
from core.responsive_layout import FlowLayout, constrain_combo
from core.toolbase import ToolTab, run_standalone
from core.widgets import SectionBox, busy_cursor, error, hint_label, info, warn
from core.worker import BackgroundTask

from . import core as C
from .chart import (
    CHART_TYPES, FIT_TYPES, OUTLIER_METHODS,
    draw_chart, draw_tool_time_ranking, draw_performance_overview, draw_tool_judgement_format,
)

__all__ = ["ToolMetricTool"]

ALL = "すべて"
PERFORMANCE_OVERVIEW_KEY = ("__all_tools__", "__performance_overview__")
TIME_RANKING_KEY = ("__all_tools__", "__time_ranking__")
JUDGEMENT_LADDER_KEY = ("__all_tools__", "__judgement_ladder__")


class ToolMetricTool(ToolTab):
    TITLE = "検査ツール別解析"
    DESCRIPTION = ("検査機CSVからツールごとの測定値を取り出し、統計・グラフ・異常値を確認します。"
                   "左のツリーでツールとメトリクスを選んでください。")

    SETTINGS_FILE = "tool_metric_analyzer_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)
        self.csv_path = ""
        self.records: list[dict] = []
        self.by_tool_metric: dict = {}
        self.tool_judgement_format: list[dict] = []
        self.selected_tool = ""
        self.selected_metric = ""
        self.machine_models: list[str] = list(self.store.get("machine_models", []))
        self._task = None
        self._figure = None
        self._canvas = None
        self._drawing = False
        self._tree_build_generation = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        self._shell_path_section = self._build_file_box()
        layout.addWidget(self._shell_path_section)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_tree_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 1200])
        layout.addWidget(splitter, 1)

        self._restore_settings()

    def prepare_file_shell(self):
        from core.file_workspace import detach_existing_path_panel
        detach_existing_path_panel(self, self._shell_path_section)

    def file_settings_widget(self):
        return self._shell_path_section

    # -- ファイル・機種 -----------------------------------------------------
    def _build_file_box(self) -> SectionBox:
        box = SectionBox("CSVファイル")
        self.bind(box.setTitle, "CSVファイル")

        from core.file_workspace import AdaptivePathRows, file_path_line
        self.path_label = QLabel(self)
        self.path_label.hide()  # retained for status updates, not duplicated in the form
        self.csv_path_edit = file_path_line()
        self.csv_path_edit.setPlaceholderText(self.tr("CSVのパス"))
        self.csv_path_edit.textChanged.connect(self._on_docked_path_changed)
        self.btn_choose = QPushButton()
        self.bind(self.btn_choose.setText, "CSVを選択")
        self.btn_choose.clicked.connect(self.choose_csv)
        self.path_rows = AdaptivePathRows(controls=False, label_width=55)
        self.path_rows.add_row(QLabel("CSV"), self.csv_path_edit, self.btn_choose)
        box.add(self.path_rows)

        meta = FlowLayout()
        self.btn_reparse = QPushButton()
        self.bind(self.btn_reparse.setText, "再解析")
        self.btn_reparse.clicked.connect(self.reparse)
        meta.addWidget(self.btn_reparse)
        self.model_label = QLabel()
        self.bind(self.model_label.setText, "機種")
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        constrain_combo(self.model_combo, 10)
        self.model_combo.addItems(self.machine_models)
        meta.add_field(self.model_label, self.model_combo)
        self.btn_register = QPushButton()
        self.bind(self.btn_register.setText, "機種登録")
        self.btn_register.clicked.connect(self._register_model)
        meta.addWidget(self.btn_register)
        self.btn_delete_model = QPushButton()
        self.bind(self.btn_delete_model.setText, "選択機種を削除")
        self.btn_delete_model.clicked.connect(self._delete_model)
        meta.addWidget(self.btn_delete_model)
        self.side_label = QLabel()
        self.bind(self.side_label.setText, "検査側")

        self.side_combo = QComboBox()
        self.side_combo.addItems(["A側", "B側"])
        meta.add_field(self.side_label, self.side_combo)
        meta.addStretch(1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(160)
        self.progress.hide()
        meta.addWidget(self.progress)

        self.btn_export = QPushButton()
        self.bind(self.btn_export.setText, "分析評価報告書出力")
        self.btn_export.clicked.connect(self.export_report)
        meta.addWidget(self.btn_export)
        box.add(meta)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.bind(self.status_label.setText, "CSVを選択してください")
        box.add(self.status_label)
        return box

    # -- 左：ツール／メトリクスのツリー -------------------------------------
    def _build_tree_panel(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("ツール名・メトリクス名で検索"))
        self.search_edit.textChanged.connect(lambda _t: self._populate_tree())
        search_row.addWidget(self.search_edit, 1)

        self.btn_clear_search = QPushButton()
        self.bind(self.btn_clear_search.setText, "クリア")
        self.btn_clear_search.clicked.connect(self.search_edit.clear)
        search_row.addWidget(self.btn_clear_search)
        layout.addLayout(search_row)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.itemSelectionChanged.connect(self._on_tree_select)
        layout.addWidget(self.tree, 1)

        self.tree_count = hint_label("")
        layout.addWidget(self.tree_count)
        return holder

    # -- 右：フィルタ・グラフ・統計 -----------------------------------------
    def _build_right_panel(self) -> QWidget:
        """右側：上段に条件筛选、下段は左に表、右にグラフを配置する。"""
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.selection_label = QLabel()
        self.bind(self.selection_label.setText, "未選択")
        self.selection_label.setStyleSheet("font-weight: bold;")
        self.selection_label.setWordWrap(True)
        layout.addWidget(self.selection_label)
        layout.addWidget(self._build_filter_box())

        # 下段：左列は統計値/異常値、右列は縦方向いっぱいのグラフ。
        content_splitter = QSplitter(Qt.Horizontal)
        content_splitter.addWidget(self._build_stats_box())
        content_splitter.addWidget(self._build_chart_box())
        content_splitter.setStretchFactor(0, 0)
        content_splitter.setStretchFactor(1, 1)
        content_splitter.setSizes([360, 900])
        content_splitter.setChildrenCollapsible(False)
        layout.addWidget(content_splitter, 1)
        return holder

    def _build_filter_box(self) -> SectionBox:
        box = SectionBox("表示条件")
        self.bind(box.setTitle, "表示条件")

        row = FlowLayout()

        def add_combo(ja_label: str, items: list[str], width: int = 120) -> QComboBox:
            label = QLabel()
            self.bind(label.setText, ja_label)
            combo = QComboBox()
            constrain_combo(combo, 8)
            combo.setMaximumWidth(width)
            self.tr_.bind_items(lambda values, c=combo: _fill_combo(c, values), items)
            combo.currentIndexChanged.connect(lambda _i: self.refresh_analysis())
            row.add_field(label, combo)
            return combo

        self.judge_combo = add_combo("判定", [ALL, "OK", "NG"], 90)
        self.occurrence_combo = add_combo("第何回", [ALL], 90)
        self.chart_combo = add_combo("グラフ", CHART_TYPES, 130)
        self.outlier_combo = add_combo("異常値条件", OUTLIER_METHODS, 100)
        self.fit_combo = add_combo("近似", FIT_TYPES, 100)

        self.ma_label = QLabel()
        self.bind(self.ma_label.setText, "移動平均")
        self.ma_edit = QLineEdit("10")
        self.ma_edit.setMaximumWidth(60)
        self.ma_edit.editingFinished.connect(self.refresh_analysis)
        row.add_field(self.ma_label, self.ma_edit)

        self.bins_label = QLabel()
        self.bind(self.bins_label.setText, "ビン数")
        self.bins_edit = QLineEdit("20")
        self.bins_edit.setMaximumWidth(60)
        self.bins_edit.editingFinished.connect(self.refresh_analysis)
        row.add_field(self.bins_label, self.bins_edit)

        # σ表示数：0なら非表示、1～5で統計表とグラフに同じ本数を表示。
        # 小さいコンボ1個だけなので画面をほとんど消費しない。
        self.sigma_label = QLabel("σ表示")
        self.sigma_combo = QComboBox()
        self.sigma_combo.addItems(["0", "1", "2", "3", "4", "5"])
        self.sigma_combo.setMaximumWidth(55)
        self.sigma_combo.setCurrentText(str(self.store.get("sigma_count", 3)))
        self.sigma_combo.currentIndexChanged.connect(lambda _i: self.refresh_analysis())
        row.add_field(self.sigma_label, self.sigma_combo)

        self.sigma_mode_label = QLabel("σ線")
        self.sigma_mode_combo = QComboBox()
        self.sigma_mode_combo.addItem("全表示", "all")
        self.sigma_mode_combo.addItem("最外層のみ", "outer")
        self.sigma_mode_combo.setMaximumWidth(95)
        saved_sigma_mode = str(self.store.get("sigma_mode", "all"))
        idx_mode = self.sigma_mode_combo.findData(saved_sigma_mode)
        if idx_mode >= 0:
            self.sigma_mode_combo.setCurrentIndex(idx_mode)
        self.sigma_mode_combo.currentIndexChanged.connect(lambda _i: self.refresh_analysis())
        row.add_field(self.sigma_mode_label, self.sigma_mode_combo)

        row.addStretch(1)
        box.add(row)
        return box

    def _build_chart_box(self) -> SectionBox:
        box = SectionBox("グラフ")
        self.bind(box.setTitle, "グラフ")

        self.chart_holder = QWidget()
        self.chart_layout = QVBoxLayout(self.chart_holder)
        self.chart_layout.setContentsMargins(0, 0, 0, 0)

        self.chart_placeholder = hint_label("")
        self.bind(self.chart_placeholder.setText,
                  "CSVを読み込み、左のツリーでメトリクスを選ぶとグラフが出ます。")
        self.chart_placeholder.setAlignment(Qt.AlignCenter)
        self.chart_layout.addWidget(self.chart_placeholder)

        box.add(self.chart_holder)
        return box

    def _ensure_chart(self) -> bool:
        """matplotlib は重いので、実際にグラフを描く直前に読み込む。"""
        if self._canvas is not None:
            return True
        if not lazy.ensure_matplotlib():
            return False

        self._figure = lazy.Figure(figsize=(7, 4.2), dpi=100)
        self._canvas = lazy.FigureCanvas(self._figure)
        toolbar = lazy.NavigationToolbar(self._canvas, self.chart_holder)

        self.chart_placeholder.hide()
        self.chart_scroll = QScrollArea()
        self.chart_scroll.setWidget(self._canvas)
        self.chart_scroll.setWidgetResizable(False)
        self.chart_scroll.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.chart_layout.addWidget(toolbar)
        self.chart_layout.addWidget(self.chart_scroll, 1)
        return True

    def _build_stats_box(self) -> QSplitter:
        """左列：統計値を上、異常値一覧を下に配置する。"""
        splitter = QSplitter(Qt.Vertical)

        stats_box = SectionBox("統計値")
        self.bind(stats_box.setTitle, "統計値")
        self.stats_model = SimpleTableModel()
        self.stats_model.set_left_align_columns([0])
        self.stats_table = QTableView()
        self.stats_table.setModel(self.stats_model)
        self.stats_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stats_table.verticalHeader().setVisible(False)
        self.stats_table.horizontalHeader().setStretchLastSection(True)
        stats_box.add(self.stats_table)
        splitter.addWidget(stats_box)

        outlier_box = SectionBox("異常値一覧")
        self.bind(outlier_box.setTitle, "異常値一覧")
        self.outlier_model = SimpleTableModel()
        self.outlier_proxy = NumericSortProxyModel()
        self.outlier_proxy.setSourceModel(self.outlier_model)
        self.outlier_table = QTableView()
        self.outlier_table.setModel(self.outlier_proxy)
        self.outlier_table.setSortingEnabled(True)
        self.outlier_table.sortByColumn(0, Qt.AscendingOrder)
        self.outlier_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.outlier_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.outlier_table.verticalHeader().setVisible(False)
        self.outlier_table.horizontalHeader().setStretchLastSection(True)
        outlier_box.add(self.outlier_table)
        splitter.addWidget(outlier_box)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 360])
        splitter.setChildrenCollapsible(False)
        splitter.setMinimumWidth(0)
        self.bind_hook(self._rebuild_table_headers)
        return splitter

    def _rebuild_table_headers(self) -> None:
        if (self.selected_tool, self.selected_metric) == PERFORMANCE_OVERVIEW_KEY:
            self.stats_model.set_headers([self.tr("性能指標"), self.tr("値")])
        elif (self.selected_tool, self.selected_metric) == TIME_RANKING_KEY:
            self.stats_model.set_headers([
                self.tr("順位"), self.tr("ツール"), "N", self.tr("平均Time"),
                "P95", self.tr("最大Time"), self.tr("総Time"), self.tr("占有率"), "CV (%)",
            ])
        elif (self.selected_tool, self.selected_metric) == JUDGEMENT_LADDER_KEY:
            self.stats_model.set_headers([
                self.tr("順序"), "R", self.tr("ツール"), self.tr("判定"),
                self.tr("電位"),
            ])
        else:
            self.stats_model.set_headers([self.tr("統計値"), self.tr("値")])
        self.outlier_model.set_headers(
            [self.tr("製品#"), self.tr("CSV行"), "R", self.tr("値")])

    # ------------------------------------------------------------------
    # CSV読み込み
    # ------------------------------------------------------------------
    def _on_docked_path_changed(self, path):
        self.csv_path = path.strip()
        self.path_label.setText(self.csv_path or '未選択')

    def choose_csv(self) -> None:
        start = self.store.get("last_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("分析対象CSVを選択"), start, "CSV (*.csv);;すべてのファイル (*.*)")
        if not path:
            return
        self.csv_path_edit.setText(path)
        self.store.set("last_dir", os.path.dirname(path))
        self.store.save()
        self.reparse()

    def reparse(self) -> None:
        if not self.csv_path:
            warn(self, "確認", self.tr("先にCSVを選択してください。"))
            return

        self.btn_reparse.setEnabled(False)
        self.progress.show()
        self.set_status(self.tr("解析中..."))

        def work(report, path):
            records = C.parse_tool_metric_records(path, report=report)
            format_rows = C.parse_tool_judgement_format(path)
            return records, C.group_by_tool_metric(records), format_rows

        self._task = BackgroundTask(work, self.csv_path, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_parsed)
        self._task.failed.connect(self._on_parse_failed)
        self._task.start()

    def _on_parsed(self, payload) -> None:
        self.records, self.by_tool_metric, self.tool_judgement_format = payload
        self._task = None
        self.btn_reparse.setEnabled(True)
        self.progress.hide()

        n_products = len({r["product_index"] for r in self.records}) if self.records else 0
        text = (f"{self.tr('解析完了')}：{self.tr('レコード数')} {len(self.records)}"
                f" / {self.tr('製品数')} {n_products}")
        self.status_label.setText(text)
        self.set_status(text)

        self._populate_tree()
        self.selected_tool, self.selected_metric = PERFORMANCE_OVERVIEW_KEY
        self.selection_label.setText(self.tr("CSV性能サマリ"))
        # 読み込み直後から性能全体像を表示し、ツリー操作を必須にしない。
        self.mark_file_workspace_ready()
        QTimer.singleShot(0, self.refresh_analysis)

    def _on_parse_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_reparse.setEnabled(True)
        self.progress.hide()
        error(self, "解析エラー", self.tr("CSVの解析に失敗しました。") + f"\n{message}")

    # ------------------------------------------------------------------
    # ツリー
    # ------------------------------------------------------------------
    def _populate_tree(self) -> None:
        """工具ツリーを小分けに構築し、数千nodeでもGUIを長時間占有しない。"""
        self._tree_build_generation += 1
        generation = self._tree_build_generation
        self.tree.clear()

        overview_item = QTreeWidgetItem([self.tr("性能サマリ（Sample × Tool）")])
        overview_item.setData(0, Qt.UserRole, PERFORMANCE_OVERVIEW_KEY)
        self.tree.addTopLevelItem(overview_item)

        ranking_item = QTreeWidgetItem([self.tr("Tool性能ランキング")])
        ranking_item.setData(0, Qt.UserRole, TIME_RANKING_KEY)
        self.tree.addTopLevelItem(ranking_item)

        ladder_item = QTreeWidgetItem([self.tr("工具の判定有無（1行フォーマット）")])
        ladder_item.setData(0, Qt.UserRole, JUDGEMENT_LADDER_KEY)
        self.tree.addTopLevelItem(ladder_item)

        by_tool: dict[str, dict[str, int]] = {}
        for (tool, metric), recs in self.by_tool_metric.items():
            by_tool.setdefault(tool, {})[metric] = len(recs)

        keyword = self.search_edit.text().strip().lower()
        entries: list[tuple[str, list[str]]] = []
        shown_metrics = 0
        for tool in sorted(by_tool.keys()):
            metrics = [m for m in sorted(by_tool[tool])
                       if not keyword or keyword in tool.lower() or keyword in m.lower()]
            if not metrics:
                continue
            entries.append((tool, metrics))
            shown_metrics += len(metrics)

        total_tools = len(by_tool)
        total_metrics = sum(len(v) for v in by_tool.values())
        if keyword:
            self.tree_count.setText(
                f"{self.tr('表示')}: {self.tr('ツール')} {len(entries)}/{total_tools}, "
                f"{self.tr('メトリクス')} {shown_metrics}/{total_metrics}")
        else:
            self.tree_count.setText(
                f"{self.tr('ツール')} {total_tools}, {self.tr('メトリクス')} {total_metrics}")

        # 1tickあたり25 toolだけ生成。ユーザー入力/スクロール/再検索のeventを
        # tick間で処理できるため、「2秒固まって一気に出る」を避ける。
        index = 0

        def add_chunk():
            nonlocal index
            if generation != self._tree_build_generation:
                return
            stop = min(len(entries), index + 25)
            self.tree.setUpdatesEnabled(False)
            try:
                while index < stop:
                    tool, metrics = entries[index]
                    tool_item = QTreeWidgetItem([tool])
                    tool_item.setData(0, Qt.UserRole, None)
                    self.tree.addTopLevelItem(tool_item)
                    for metric in metrics:
                        child = QTreeWidgetItem([f"{metric} [{by_tool[tool][metric]}]"])
                        child.setData(0, Qt.UserRole, (tool, metric))
                        tool_item.addChild(child)
                    if keyword:
                        tool_item.setExpanded(True)
                    index += 1
            finally:
                self.tree.setUpdatesEnabled(True)
            if index < len(entries):
                QTimer.singleShot(0, add_chunk)

        QTimer.singleShot(0, add_chunk)

    def _on_tree_select(self) -> None:
        items = self.tree.selectedItems()
        if not items:
            return
        payload = items[0].data(0, Qt.UserRole)
        if not payload:
            return

        self.selected_tool, self.selected_metric = payload

        if payload in (PERFORMANCE_OVERVIEW_KEY, TIME_RANKING_KEY, JUDGEMENT_LADDER_KEY):
            self.occurrence_combo.blockSignals(True)
            self.occurrence_combo.clear()
            self.occurrence_combo.addItem(self.tr(ALL))
            self.occurrence_combo.blockSignals(False)
            self.refresh_analysis()
            return

        occurrences = sorted({r["metric_occurrence"]
                              for r in self.by_tool_metric.get(payload, [])})
        current = self.occurrence_combo.currentText()
        items_list = [self.tr(ALL)] + [str(o) for o in occurrences]
        self.occurrence_combo.blockSignals(True)
        self.occurrence_combo.clear()
        self.occurrence_combo.addItems(items_list)
        self.occurrence_combo.setCurrentText(current if current in items_list else self.tr(ALL))
        self.occurrence_combo.blockSignals(False)

        self.refresh_analysis()

    # ------------------------------------------------------------------
    # 分析
    # ------------------------------------------------------------------
    def _judge_filter(self) -> str:
        text = self.judge_combo.currentText()
        return "" if text == self.tr(ALL) else text

    def _occurrence_filter(self) -> str:
        text = self.occurrence_combo.currentText()
        return "" if text == self.tr(ALL) else text

    def _combo_ja(self, combo: QComboBox, items: list[str]) -> str:
        """翻訳された表示テキストから、日本語の元の値に戻す。"""
        index = combo.currentIndex()
        return items[index] if 0 <= index < len(items) else items[0]

    def _sigma_count(self) -> int:
        try:
            return max(0, min(5, int(self.sigma_combo.currentText())))
        except Exception:
            return 0

    def _sigma_mode(self) -> str:
        try:
            return str(self.sigma_mode_combo.currentData() or "all")
        except Exception:
            return "all"

    def _clear_results(self) -> None:
        self.stats_model.set_rows([])
        self.outlier_model.set_rows([])
        if self._figure is not None:
            self._figure.clear()
            self._canvas.draw()

    # -- グラフ描画の進捗 -------------------------------------------------
    def _begin_draw_progress(self, title: str) -> QProgressDialog:
        """重いmatplotlib描画中に、無応答に見えない進捗ダイアログを出す。"""
        dialog = QProgressDialog(self)
        dialog.setWindowTitle(self.tr("グラフを描画中"))
        dialog.setLabelText(title)
        dialog.setRange(0, 100)
        dialog.setValue(5)
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.show()
        QCoreApplication.processEvents()
        return dialog

    def _set_draw_progress(self, dialog: QProgressDialog, value: int, message: str) -> None:
        dialog.setValue(value)
        dialog.setLabelText(message)
        self.set_status(message)
        QCoreApplication.processEvents()

    @staticmethod
    def _end_draw_progress(dialog: QProgressDialog) -> None:
        dialog.setValue(100)
        dialog.close()

    def _set_chart_canvas_size(self, width: int, height: int) -> None:
        """通常グラフと横長カバレッジ図を同じスクロール領域で切り替える。"""
        if self._figure is None or self._canvas is None:
            return
        self._figure.set_size_inches(width / 100, height / 100, forward=True)
        self._canvas.setFixedSize(width, height)

    def refresh_analysis(self) -> None:
        if self._drawing:
            return
        if not self.selected_tool or not self.selected_metric:
            return

        if (self.selected_tool, self.selected_metric) == PERFORMANCE_OVERVIEW_KEY:
            self._refresh_performance_overview()
            return
        if (self.selected_tool, self.selected_metric) == TIME_RANKING_KEY:
            self._refresh_time_ranking()
            return
        if (self.selected_tool, self.selected_metric) == JUDGEMENT_LADDER_KEY:
            self._refresh_judgement_format()
            return

        self._rebuild_table_headers()

        recs = self.by_tool_metric.get((self.selected_tool, self.selected_metric), [])
        product_indices, values, excluded = C.filter_series(
            recs, self._judge_filter(), self._occurrence_filter())

        base = f"{self.selected_tool} / {self.selected_metric}"
        if excluded:
            base += "　" + self.tr("※非有限値（inf/NaN）を除外") + f" {excluded}"
        self.selection_label.setText(base)

        if not values:
            self._clear_results()
            return

        stats = C.compute_stats(values)
        rows = []
        for key, label in C.STAT_ROWS:
            v = stats.get(key)
            rows.append([label, f"{v:.4g}" if isinstance(v, float) else str(v)])

        # σ値は純粋に nσ の大きさだけを表示する。
        # 例：1σ = SD、2σ = 2×SD。平均値 μ はここには含めない。
        sigma_count = self._sigma_count()
        sd = float(stats.get("SD", 0.0))
        for sigma_n in range(1, sigma_count + 1):
            sigma_value = sigma_n * sd
            rows.append([
                f"{sigma_n}σ",
                f"{sigma_value:.6g}"
            ])
        self.stats_model.set_rows(rows)

        method = self._combo_ja(self.outlier_combo, OUTLIER_METHODS)
        outliers = C.detect_outliers(product_indices, values, method, recs)
        self.outlier_model.set_rows(
            [[pi, csv_row, r_number, f"{v:.4g}"] for pi, v, csv_row, r_number in outliers])

        self._draw(product_indices, values, outliers, recs)

    def _refresh_performance_overview(self) -> None:
        """CSV全体をSample→Toolの順で掘れる性能サマリ。"""
        self._drawing = True
        progress = self._begin_draw_progress(self.tr("性能サマリを集計中..."))
        try:
            overview = C.compute_performance_overview(self.records, self._judge_filter())
            self._rebuild_table_headers()
            stats = overview.get("stats", {})
            rows = []
            if stats:
                rows.extend([
                    [self.tr("Sample数"), stats.get("N", 0)],
                    [self.tr("Tool数"), overview.get("tool_count", 0)],
                    [self.tr("平均検査Time"), f'{stats.get("Mean", 0):.6g}'],
                    [self.tr("中央値"), f'{stats.get("Median", 0):.6g}'],
                    ["P95", f'{stats.get("P95", 0):.6g}'],
                    [self.tr("最大検査Time"), f'{stats.get("Max", 0):.6g}'],
                    [self.tr("最小検査Time"), f'{stats.get("Min", 0):.6g}'],
                    [self.tr("最遅Sample"), f'#{overview.get("slowest_product", 0)} / {overview.get("slowest_time", 0):.6g}'],
                ])
                if overview.get("ranking"):
                    top = overview["ranking"][0]
                    rows.append([self.tr("最大占有Tool"),
                                 f'{top["tool_name"]} / {top["Share"]:.2f}%'])
                ok_mean, ng_mean = overview.get("ok_mean"), overview.get("ng_mean")
                if ok_mean is not None:
                    rows.append([self.tr("OK Sample平均"), f'{ok_mean:.6g}'])
                if ng_mean is not None:
                    rows.append([self.tr("NG Sample平均"), f'{ng_mean:.6g}'])
                if ok_mean is not None and ng_mean is not None:
                    rows.append([self.tr("NG-OK差"), f'{ng_mean-ok_mean:+.6g}'])
            self.stats_model.set_rows(rows)
            self.outlier_model.set_rows([])
            self.selection_label.setText(
                f'{self.tr("CSV性能サマリ")}　{self.tr("Sample数")}: {len(overview.get("product_indices", []))} / '
                f'{self.tr("Tool数")}: {overview.get("tool_count", 0)}')
            if not overview.get("totals"):
                self._clear_results()
                return
            self._set_draw_progress(progress, 55, self.tr("Sample別Time推移を描画中..."))
            if not self._ensure_chart():
                return
            self._set_chart_canvas_size(980, 560)
            draw_performance_overview(self._figure, overview)
            self._canvas.draw()
            self.set_status(self.tr("性能サマリを表示しました"))
        finally:
            self._end_draw_progress(progress)
            self._drawing = False

    def _refresh_time_ranking(self) -> None:
        self._drawing = True
        progress = self._begin_draw_progress(self.tr("ランキング用データを集計中..."))
        try:
            ranking = C.compute_tool_time_ranking(self.records, self._judge_filter())
            self._set_draw_progress(progress, 30, self.tr("統計表を更新中..."))
            self.selection_label.setText(
                f"{self.tr('Tool性能ランキング（総Time占有率順）')}　"
                f"{self.tr('工具数')}: {len(ranking)}"
            )
            self._rebuild_table_headers()
            self.stats_model.set_rows([
                [
                    row["Rank"], row["tool_name"], row["N"], f'{row["Mean"]:.6g}',
                    f'{row["P95"]:.6g}', f'{row["Max"]:.6g}', f'{row["Total"]:.6g}',
                    f'{row["Share"]:.2f}%', f'{row["CV"]:.2f}',
                ]
                for row in ranking
            ])
            self.outlier_model.set_rows([])
            if not ranking:
                if self._figure is not None:
                    self._figure.clear()
                    self._canvas.draw()
                return
            self._set_draw_progress(progress, 55, self.tr("グラフ部品を準備中..."))
            if not self._ensure_chart():
                return
            self._set_draw_progress(progress, 70, self.tr("棒グラフを描画中..."))
            self._set_chart_canvas_size(900, 520)
            draw_tool_time_ranking(self._figure, ranking, limit=20)
            self._set_draw_progress(progress, 90, self.tr("画面に反映中..."))
            self._canvas.draw()
            self.set_status(self.tr("グラフ描画完了"))
        finally:
            self._end_draw_progress(progress)
            self._drawing = False
        self._tree_build_generation = 0

    def _refresh_judgement_format(self) -> None:
        self._drawing = True
        progress = self._begin_draw_progress(self.tr("1行の工具判定フォーマットを確認中..."))
        try:
            format_rows = self.tool_judgement_format
            self._set_draw_progress(progress, 35, self.tr("工具ブロックを整理中..."))
            self.selection_label.setText(
                f"{self.tr('工具の判定有無（1行フォーマット）')}　"
                f"{self.tr('工具数')}: {len(format_rows)}　"
                + self.tr("1=OK/NGあり、0=判定なし"))
            self._rebuild_table_headers()
            self.stats_model.set_rows([
                [row["order"], row["r_number"], row["tool_name"],
                 row["judge"] or "-", row["level"]]
                for row in format_rows
            ])
            self.outlier_model.set_rows([])
            if not format_rows:
                self._clear_results()
                return
            self._set_draw_progress(progress, 60, self.tr("0/1横軸グラフを描画中..."))
            if not self._ensure_chart():
                return
            width, height = draw_tool_judgement_format(
                self._figure, format_rows)
            self._set_chart_canvas_size(width, height)
            self._set_draw_progress(progress, 90, self.tr("横スクロール表示を準備中..."))
            self._canvas.draw()
            self.set_status(self.tr("工具の判定有無を表示しました"))
        finally:
            self._end_draw_progress(progress)
            self._drawing = False
        self._tree_build_generation = 0

    def _draw(self, product_indices, values, outliers, recs) -> None:
        self._drawing = True
        progress = self._begin_draw_progress(self.tr("グラフの準備中..."))
        try:
            self._set_draw_progress(progress, 20, self.tr("描画ライブラリを準備中..."))
            if not self._ensure_chart():
                self.chart_placeholder.setText(
                    self.tr("グラフの表示には matplotlib が必要です。") + "\n\npip install matplotlib")
                return

            chart_type = self._combo_ja(self.chart_combo, CHART_TYPES)
            fit_type = self._combo_ja(self.fit_combo, FIT_TYPES)
            judge = self._judge_filter()
            occurrence = self._occurrence_filter()

            self._set_draw_progress(progress, 45, self.tr("描画データを整理中..."))
            ok_values = ng_values = None
            if chart_type == "箱ひげ図" and not judge:
                ok_values = [r["value"] for r in recs
                             if r["overall_judge"] == "OK"
                             and (not occurrence or str(r["metric_occurrence"]) == occurrence)]
                ng_values = [r["value"] for r in recs
                             if r["overall_judge"] == "NG"
                             and (not occurrence or str(r["metric_occurrence"]) == occurrence)]

            self._set_draw_progress(progress, 65, self.tr("グラフを描画中..."))
            self._set_chart_canvas_size(900, 520)
            draw_chart(
                self._figure, chart_type, product_indices, values, outliers,
                tool_name=self.selected_tool, metric_name=self.selected_metric,
                ma_window=self.ma_edit.text(), fit_type=fit_type,
                bins=self.bins_edit.text(), judge_filter=judge,
                ok_values=ok_values, ng_values=ng_values,
                sigma_count=self._sigma_count(),
                sigma_mode=self._sigma_mode(),
            )
            self._set_draw_progress(progress, 90, self.tr("画面に反映中..."))
            self._canvas.draw()
            self.set_status(self.tr("グラフ描画完了"))
        except Exception as exc:
            self.set_status(self.tr("グラフの描画に失敗しました。") + f" {exc}")
        finally:
            self._end_draw_progress(progress)
            self._drawing = False
        self._tree_build_generation = 0

    # ------------------------------------------------------------------
    # 機種
    # ------------------------------------------------------------------
    def _register_model(self) -> None:
        name = self.model_combo.currentText().strip()
        if not name:
            warn(self, "機種登録", self.tr("登録する機種名を入力してください。"))
            return
        if name not in self.machine_models:
            self.machine_models.append(name)
            self.machine_models.sort()
            self.model_combo.clear()
            self.model_combo.addItems(self.machine_models)
            self.model_combo.setCurrentText(name)
        self.store.set("machine_models", self.machine_models)
        self.store.save()
        info(self, "機種登録", self.tr("機種を登録しました。") + f"\n{name}")

    def _delete_model(self) -> None:
        name = self.model_combo.currentText().strip()
        if name in self.machine_models:
            self.machine_models.remove(name)
            self.model_combo.clear()
            self.model_combo.addItems(self.machine_models)
            self.model_combo.setCurrentText("")
            self.store.set("machine_models", self.machine_models)
            self.store.save()

    # ------------------------------------------------------------------
    # 評価報告書出力
    # ------------------------------------------------------------------
    def export_report(self) -> None:
        if not self.selected_tool or not self.selected_metric:
            warn(self, "評価報告書出力", self.tr("ツールとメトリクスを選択してください。"))
            return

        if (self.selected_tool, self.selected_metric) == TIME_RANKING_KEY:
            self._export_time_ranking_report()
            return

        recs = self.by_tool_metric.get((self.selected_tool, self.selected_metric), [])
        product_indices, values, excluded = C.filter_series(
            recs, self._judge_filter(), self._occurrence_filter())
        if not values:
            warn(self, "評価報告書出力", self.tr("出力できる有効データがありません。"))
            return
        if not lazy.ensure_openpyxl():
            error(self, "評価報告書出力", self.tr("openpyxlをインストールしてください。"))
            return

        model = self.model_combo.currentText().strip() or "機種未設定"
        model_safe = re.sub(r'[\\/:*?"<>|]', "_", model)
        default_name = (f"工具性能分析レポート_{model_safe}_{self.side_combo.currentText()}"
                        f"_{time.strftime('%Y%m%d_%H%M%S')}.xlsx")
        out, _ = QFileDialog.getSaveFileName(
            self, self.tr("分析レポートを保存"), default_name, "Excel (*.xlsx)")
        if not out:
            return

        method = self._combo_ja(self.outlier_combo, OUTLIER_METHODS)
        stats = C.compute_stats(values)
        outliers = C.detect_outliers(product_indices, values, method, recs)

        meta = [
            ("機種", model),
            ("検査側", self.side_combo.currentText()),
            ("CSV", self.csv_path or ""),
            ("ツール", self.selected_tool),
            ("メトリクス", self.selected_metric),
            ("判定フィルタ", self.judge_combo.currentText()),
            ("第何回", self.occurrence_combo.currentText()),
            ("異常値条件", method),
            ("除外非有限値", excluded),
        ]

        if self._task is not None:
            warn(self, "処理中", self.tr("別の処理が実行中です。"))
            return
        self.progress.show()
        self.set_status(self.tr("Excelレポートをバックグラウンドで保存中..."))

        def work(report, output_path, meta_rows, stats_data, outlier_rows, indices, vals):
            report("Excelレポート作成中...")
            self._write_report(output_path, meta_rows, stats_data, outlier_rows, indices, vals)
            return output_path

        self._task = BackgroundTask(
            work, out, list(meta), dict(stats), list(outliers), list(product_indices), list(values),
            parent=self, workload="heavy_io")
        self._task.finished_ok.connect(self._on_report_saved)
        self._task.failed.connect(self._on_report_failed)
        self._task.start()

    def _export_time_ranking_report(self) -> None:
        ranking = C.compute_tool_time_ranking(self.records, self._judge_filter())
        if not ranking:
            warn(self, "評価報告書出力", self.tr("出力できる有効データがありません。"))
            return
        if not lazy.ensure_openpyxl():
            error(self, "評価報告書出力", self.tr("openpyxlをインストールしてください。"))
            return
        if self._task is not None:
            warn(self, "処理中", self.tr("別の処理が実行中です。"))
            return

        model = self.model_combo.currentText().strip() or "機種未設定"
        model_safe = re.sub(r'[\/:*?"<>|]', "_", model)
        default_name = (f"全工具平均耗時ランキング_{model_safe}_{self.side_combo.currentText()}"
                        f"_{time.strftime('%Y%m%d_%H%M%S')}.xlsx")
        out, _ = QFileDialog.getSaveFileName(
            self, self.tr("分析レポートを保存"), default_name, "Excel (*.xlsx)")
        if not out:
            return

        ranking_snapshot = [dict(row) for row in ranking]
        self.progress.show()
        self.set_status(self.tr("Excelレポートをバックグラウンドで保存中..."))

        def work(report, output_path, rows):
            report("平均処理時間ランキングを保存中...")
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill
            wb = Workbook()
            ws = wb.active
            ws.title = "平均耗時ランキング"
            headers = ["順位", "ツール", "N", "平均Time", "中央値", "SD", "Min", "Max"]
            ws.append(headers)
            for cell in ws[1]:
                cell.fill = PatternFill("solid", fgColor="D9EAF7")
                cell.font = Font(bold=True)
            for row in rows:
                ws.append([
                    row["Rank"], row["tool_name"], row["N"], row["Mean"],
                    row["Median"], row["SD"], row["Min"], row["Max"],
                ])
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            ws.column_dimensions["A"].width = 9
            ws.column_dimensions["B"].width = 52
            for col in "CDEFGH":
                ws.column_dimensions[col].width = 16
            wb.save(output_path)
            return output_path

        self._task = BackgroundTask(
            work, out, ranking_snapshot, parent=self, workload="heavy_io")
        self._task.finished_ok.connect(self._on_report_saved)
        self._task.failed.connect(self._on_report_failed)
        self._task.start()

    def _on_report_saved(self, out: str) -> None:
        self._task = None
        self.progress.hide()
        self.set_status(self.tr("レポート保存完了"))
        info(self, "評価報告書出力", self.tr("保存しました。") + f"\n{out}")

    def _on_report_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.progress.hide()
        self.set_status(self.tr("レポート保存失敗"))
        error(self, "評価報告書出力", self.tr("レポートの保存に失敗しました。") + f"\n{message}")

    def _write_report(self, out, meta, stats, outliers, product_indices, values) -> None:
        """原版 export_analysis_report と同じ構成のExcelを書く。"""
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = Workbook()
        ws = wb.active
        ws.title = "分析結果"
        ws.sheet_view.showGridLines = False

        ws.merge_cells("A1:F1")
        ws["A1"] = "検査ツール別解析レポート"
        ws["A1"].fill = PatternFill("solid", fgColor="1F4E78")
        ws["A1"].font = Font(color="FFFFFF", bold=True, size=15)
        ws["A1"].alignment = Alignment(horizontal="center")

        r = 3
        for key, value in meta:
            ws.cell(r, 1, key)
            ws.cell(r, 2, value)
            r += 1

        r += 1
        ws.cell(r, 1, "統計値")
        ws.cell(r, 2, "値")
        for cell in ws[r]:
            cell.fill = PatternFill("solid", fgColor="D9EAF7")
            cell.font = Font(bold=True)
        r += 1
        for key, label in C.STAT_ROWS:
            ws.cell(r, 1, label)
            ws.cell(r, 2, stats.get(key))
            r += 1

        sigma_count = self._sigma_count()
        sd = float(stats.get("SD", 0.0))
        for sigma_n in range(1, sigma_count + 1):
            ws.cell(r, 1, f"{sigma_n}σ")
            ws.cell(r, 2, sigma_n * sd)
            r += 1
        r += 1

        ws.cell(r, 1, "異常値一覧").font = Font(bold=True)
        r += 1
        for c, h in enumerate(("製品#", "CSV行", "R", "値"), 1):
            ws.cell(r, c, h).fill = PatternFill("solid", fgColor="D9EAF7")
        for pi, v, csv_row, r_number in outliers:
            r += 1
            ws.cell(r, 1, pi)
            ws.cell(r, 2, csv_row)
            ws.cell(r, 3, r_number)
            ws.cell(r, 4, v)

        # グラフを画像として貼る
        tmp_name = None
        if self._figure is not None:
            from openpyxl.drawing.image import Image as XLImage

            tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            tmp.close()
            tmp_name = tmp.name
            self._figure.savefig(tmp_name, dpi=150, bbox_inches="tight")
            img = XLImage(tmp_name)
            img.width = 760
            img.height = 520
            ws.add_image(img, "H3")

        ws.column_dimensions["A"].width = 24
        ws.column_dimensions["B"].width = 48

        ws2 = wb.create_sheet("全データ")
        ws2.append(["製品#", "値"])
        for x, v in zip(product_indices, values):
            ws2.append([x, v])

        wb.save(out)
        if tmp_name:
            try:
                os.remove(tmp_name)
            except Exception:
                pass

    # ------------------------------------------------------------------
    def _restore_settings(self) -> None:
        side = self.store.get("inspection_side", "A側")
        if self.side_combo.findText(side) >= 0:
            self.side_combo.setCurrentText(side)
        self.model_combo.setCurrentText(self.store.get("machine_model", ""))
        if hasattr(self, "sigma_combo"):
            sigma_count = str(self.store.get("sigma_count", 3))
            if self.sigma_combo.findText(sigma_count) >= 0:
                self.sigma_combo.setCurrentText(sigma_count)

    def on_close(self) -> bool:
        self.store.update({
            "machine_models": self.machine_models,
            "machine_model": self.model_combo.currentText().strip(),
            "inspection_side": self.side_combo.currentText(),
            "sigma_count": self._sigma_count(),
            "sigma_mode": self._sigma_mode(),
        })
        self.store.save()
        return True


def _fill_combo(combo: QComboBox, items: list[str]) -> None:
    index = combo.currentIndex()
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(items)
    combo.setCurrentIndex(max(0, index))
    combo.blockSignals(False)


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    raise SystemExit(run_standalone(ToolMetricTool))
