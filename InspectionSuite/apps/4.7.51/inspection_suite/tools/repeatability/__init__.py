# -*- coding: utf-8 -*-
"""繰返し性評価— 原版【模块02】の移植。

構成
----
  analysis.py      判定・集計・設定・バックアップ（画面に依存しない）
  report_excel.py  Excel画像レポートの組み立て
  image_sort.py    OK/NG/GRAY への振り分けと、CSV＋画像のZIP作成
  dialogs.py       入力設定・ZIP作成・画像振り分け・バックアップ復元
  __init__.py      このファイル。画面の組み立てと、上の部品の呼び出し

原版との違い（機能は同じ、操作性だけ改善）
------------------------------------------
* 明細表は列見出しクリックで並べ替えできる（No順にも戻せる）
* 集計はバックグラウンドで走るので、大きいCSVでも画面が固まらない
* 明細表とプレビューの境目をドラッグして高さを変えられる
* 選択行で G キー＝GRAY切替、E キー＝除外②切替（ダブルクリックも従来どおり有効）
* プレビュー画像は縮小デコード＋先読みで表示するため、行送りが速い
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, Qt, Signal, QRect
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStyledItemDelegate,
    QStyle,
    QSplitter,
    QTableView,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import lazy
from core.constants import MAX_RUN_COUNT
from core.image_utils import image_timestamp_text
from core.imageloader import ImageLoader
from core.tablemodel import NumericSortProxyModel, SimpleTableModel
from core.responsive_layout import FlowLayout
from core.toolbase import ToolTab, run_standalone
from core.widgets import SectionBox, busy_cursor, error, hint_label, info, warn
from core.worker import BackgroundTask

from . import analysis as A
from . import image_sort
from .dialogs import BackupRestoreDialog, ImageSortDialog, SettingsDialog, ZipDialog

__all__ = ["RepeatabilityTool"]

ALL = "すべて"


class ErrorToolsDialog(QDialog):
    """エラー工具の全文を必要な時だけ表示する小ウィンドウ。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("エラー工具詳細")
        self.resize(650, 430)
        layout = QVBoxLayout(self)
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QTextEdit.WidgetWidth)
        layout.addWidget(self.text, 1)
        close_button = QPushButton("閉じる")
        close_button.clicked.connect(self.close)
        layout.addWidget(close_button, 0, Qt.AlignRight)

    def set_content(self, text: str, title: str) -> None:
        self.setWindowTitle(title)
        self.text.setPlainText(text)

    def show_text(self, text: str, title: str) -> None:
        self.set_content(text, title)
        self.show()
        self.raise_()
        self.activateWindow()


class RunGroupZoomDialog(QDialog):
    """選択グループの最大5回×4画像を一覧比較する拡大窓。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("五回画像比較")
        self.resize(1650, 900)
        self._sources = [[QPixmap() for _ in range(4)] for _ in range(MAX_RUN_COUNT)]
        self._scale = 1.0

        layout = QVBoxLayout(self)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.info)

        self.grid_holder = QWidget()
        grid = QGridLayout(self.grid_holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(5)
        grid.addWidget(QLabel("番号"), 0, 0)
        self.run_headers = []
        self.scrolls = [[] for _ in range(MAX_RUN_COUNT)]
        self.images = [[] for _ in range(MAX_RUN_COUNT)]
        for run_index in range(MAX_RUN_COUNT):
            header = QLabel("")
            header.setAlignment(Qt.AlignCenter)
            header.setWordWrap(True)
            header.setStyleSheet("font-weight: bold; padding: 3px;")
            grid.addWidget(header, 0, run_index + 1)
            self.run_headers.append(header)
            for slot in range(4):
                if run_index == 0:
                    slot_label = QLabel(str(slot + 1))
                    slot_label.setAlignment(Qt.AlignCenter)
                    slot_label.setFixedWidth(45)
                    grid.addWidget(slot_label, slot + 1, 0)
                scroll = QScrollArea()
                scroll.setWidgetResizable(False)
                scroll.setAlignment(Qt.AlignCenter)
                image = QLabel("画像なし")
                image.setAlignment(Qt.AlignCenter)
                image.setMinimumSize(170, 115)
                scroll.setWidget(image)
                grid.addWidget(scroll, slot + 1, run_index + 1)
                grid.setRowStretch(slot + 1, 1)
                self.scrolls[run_index].append(scroll)
                self.images[run_index].append(image)
            grid.setColumnStretch(run_index + 1, 1)
        grid.setColumnStretch(0, 0)
        layout.addWidget(self.grid_holder, 1)

        buttons = QHBoxLayout()
        fit_button = QPushButton("全画像をウィンドウに合わせる")
        fit_button.clicked.connect(self.fit_to_window)
        actual_button = QPushButton("全画像100%")
        actual_button.clicked.connect(self.actual_size)
        buttons.addWidget(fit_button)
        buttons.addWidget(actual_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def show_detail(self, detail: dict, title: str, captions: list[str]) -> None:
        self._sources = [[QPixmap() for _ in range(4)] for _ in range(MAX_RUN_COUNT)]
        machine = detail.get("machine", [])
        image_sets = detail.get("images", [])
        for run_index in range(MAX_RUN_COUNT):
            self.run_headers[run_index].setText(
                captions[run_index] if run_index < len(captions) else ""
            )
            for slot in range(4):
                run_paths = image_sets[run_index] if run_index < len(image_sets) else []
                path = run_paths[slot] if slot < len(run_paths) else ""
                pixmap = QPixmap(path) if path and os.path.isfile(path) else QPixmap()
                self._sources[run_index][slot] = pixmap
                self.images[run_index][slot].setToolTip(path)
                self.images[run_index][slot].setText(
                    "" if not pixmap.isNull() else "画像なし"
                )
                visible = run_index < len(machine)
                self.run_headers[run_index].setVisible(visible)
                self.scrolls[run_index][slot].setVisible(visible)
        self.setWindowTitle(title)
        dates = " / ".join(str(value) for value in detail.get("dates", []) if value)
        self.info.setText(f"No.{detail.get('no', '-')}  |  {dates}")
        self.show()
        self.raise_()
        self.activateWindow()
        self.fit_to_window()

    def _apply_scale(self) -> None:
        for run_index in range(MAX_RUN_COUNT):
            for slot in range(4):
                source = self._sources[run_index][slot]
                image = self.images[run_index][slot]
                if source.isNull():
                    image.clear()
                    image.setText("画像なし")
                    image.resize(170, 115)
                    continue
                size = source.size() * self._scale
                shown = source.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                image.setText("")
                image.setPixmap(shown)
                image.resize(shown.size())

    def fit_to_window(self) -> None:
        scales = []
        for run_index in range(MAX_RUN_COUNT):
            for slot in range(4):
                source = self._sources[run_index][slot]
                if source.isNull() or not self.scrolls[run_index][slot].isVisible():
                    continue
                viewport = self.scrolls[run_index][slot].viewport().size()
                scales.append(min(viewport.width() / source.width(),
                                  viewport.height() / source.height()))
        self._scale = max(0.05, min(scales)) if scales else 1.0
        self._apply_scale()

    def actual_size(self) -> None:
        self._scale = 1.0
        self._apply_scale()

    def wheelEvent(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self._scale = min(12.0, max(0.05, self._scale * factor))
        self._apply_scale()
        event.accept()


class RepeatabilityImageTableModel(SimpleTableModel):
    """選択グループの番号と、各回の画像データを持つ仮想テーブルモデル。"""

    def __init__(self, parent=None):
        super().__init__([], parent=parent)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if index.column() > 0:
            if role == Qt.DisplayRole:
                return ""
            if role == Qt.UserRole:
                return self._rows[index.row()][index.column()]
        return super().data(index, role)

    def set_details(self, details: list[dict], run_count: int) -> None:
        self.beginResetModel()
        self._headers = ["番号"] + [f"{i + 1}回目" for i in range(run_count)]
        self._rows = [
            [detail.get("no", "")] + [detail] * run_count
            for detail in details
        ]
        self.endResetModel()

class RepeatabilityImageDelegate(QStyledItemDelegate):
    """表示中のセルだけ4枚の縮小画像を非同期で描画する。"""

    def __init__(self, loader: ImageLoader, parent=None):
        super().__init__(parent)
        self.loader = loader
        self._metadata_cache = {}

    def clear_metadata_cache(self) -> None:
        self._metadata_cache.clear()

    def paint(self, painter: QPainter, option, index) -> None:
        if index.column() == 0:
            super().paint(painter, option, index)
            return

        detail = index.data(Qt.UserRole)
        if not isinstance(detail, dict):
            return
        run_index = index.column() - 1
        if run_index >= len(detail.get("machine", [])):
            return

        painter.save()
        rect = option.rect.adjusted(2, 2, -2, -2)
        selected = bool(option.state & QStyle.State_Selected)
        painter.fillRect(rect, option.palette.base())

        machine = detail["machine"][run_index]
        if machine == "OK":
            status_bg, status_fg, tile_bg = "#d9f2dd", "#14532d", "#effaf1"
        elif machine == "NG":
            status_bg, status_fg, tile_bg = "#ffd9d9", "#7f1d1d", "#fff4f4"
        else:
            status_bg, status_fg, tile_bg = "#eeeeee", "#374151", "#f8f8f8"

        status_rect = QRect(rect.left() + 3, rect.top() + 3, rect.width() - 6, 22)
        painter.fillRect(status_rect, QColor(status_bg))
        painter.setPen(QColor(status_fg))
        painter.drawText(status_rect, Qt.AlignCenter, f"{run_index + 1}回目  No.{detail.get('no', '-')}  {machine}")

        dates = detail.get("dates", [])
        image_sets = detail.get("images", [])
        run_paths = image_sets[run_index] if run_index < len(image_sets) else []
        cache_key = (id(detail), run_index, tuple(run_paths))
        meta = self._metadata_cache.get(cache_key)
        if meta is None:
            date_text = dates[run_index] if run_index < len(dates) else ""
            img_time = image_timestamp_text(run_paths) or "-"
            path_exists = [bool(path and os.path.isfile(path)) for path in run_paths]
            meta = (date_text or "-", img_time, run_paths, path_exists)
            self._metadata_cache[cache_key] = meta
            if len(self._metadata_cache) > 256:
                self._metadata_cache.pop(next(iter(self._metadata_cache)))
        date_text, img_time, run_paths, path_exists = meta

        meta_rect = QRect(rect.left() + 4, status_rect.bottom() + 1,
                          rect.width() - 8, 30)
        painter.setPen(QColor("#374151"))
        painter.drawText(
            meta_rect, Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap,
            f"CSV: {date_text}  IMG: {img_time}",
        )

        content_top = meta_rect.bottom() + 2
        content = QRect(rect.left() + 4, content_top,
                        rect.width() - 8, rect.bottom() - content_top - 3)
        gap = 3
        tile_width = max(1, content.width())
        tile_height = max(1, (content.height() - 3 * gap) // 4)
        for slot in range(4):
            tile = QRect(
                content.left(),
                content.top() + slot * (tile_height + gap),
                tile_width,
                tile_height,
            )
            painter.fillRect(tile, QColor(tile_bg))
            painter.setPen(QPen(QColor("#cbd5e1")))
            painter.drawRect(tile.adjusted(0, 0, -1, -1))

            path = run_paths[slot] if slot < len(run_paths) else ""
            exists = slot < len(path_exists) and path_exists[slot]
            pixmap = None
            if exists:
                pixmap = self.loader.request(path, max(1, tile.width() - 6),
                                             max(1, tile.height() - 6))
            if pixmap is not None and not pixmap.isNull():
                inner = tile.adjusted(3, 3, -3, -3)
                shown = pixmap.scaled(inner.size(), Qt.KeepAspectRatio,
                                      Qt.SmoothTransformation)
                x = inner.left() + (inner.width() - shown.width()) // 2
                y = inner.top() + (inner.height() - shown.height()) // 2
                painter.drawPixmap(x, y, shown)
            else:
                painter.setPen(QColor("#6b7280"))
                placeholder = "読み込み中..." if exists else "画像なし"
                painter.drawText(tile, Qt.AlignCenter, placeholder)

            badge = QRect(tile.left() + 3, tile.top() + 3, 18, 16)
            painter.fillRect(badge, QColor("#ffffff"))
            painter.setPen(QColor("#1f2937"))
            painter.drawText(badge, Qt.AlignCenter, str(slot + 1))

        if selected:
            painter.setPen(QPen(option.palette.highlight().color(), 2))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
        painter.restore()


class RepeatabilityTool(ToolTab):
    TITLE = "繰返し性評価"
    analysis_update = Signal(object)

    # ------------------------------------------------------------------
    # 組み立て
    # ------------------------------------------------------------------
    def build(self) -> None:
        self.config = A.load_config()
        self._project_path = ""
        self.manual_state = A.ManualState()
        self.details: list[dict] = []
        self._detail_by_no: dict[int, dict] = {}
        self.summary: dict = {}
        self._live_summary_counts = self._empty_live_summary_counts()
        self._analysis_keep_no: int | None = None
        self._analysis_processed = 0
        self._analysis_total = 0
        self._task = None
        self._group_zoom_dialog = RunGroupZoomDialog(self)
        self._error_tools_dialog = ErrorToolsDialog(self)
        self._error_tools_full_text = ""
        self.analysis_update.connect(self._on_analysis_update)

        self.loader = ImageLoader(self, cache_size=768)
        self.loader.ready.connect(self._on_image_ready)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        layout.addLayout(self._build_toolbar())

        self.note = hint_label("")
        self.bind(
            self.note.setText,
            "②途中付着異物、ブレ件数: 1回目OKで途中NGになり、その後OKへ戻らない行をカウント"
            "（OK→NG→OKは不一致扱い）",
        )
        self.note.hide()
        layout.addWidget(self.note)

        self.summary_dialog = QDialog(self)
        self.summary_dialog.setWindowTitle("集計結果")
        self.summary_dialog.setModal(False)
        summary_layout = QVBoxLayout(self.summary_dialog)
        self.summary_live_status = QLabel("未集計")
        summary_layout.addWidget(self.summary_live_status)
        self.summary_live_progress = QProgressBar()
        self.summary_live_progress.setTextVisible(True)
        self.summary_live_progress.setFormat("%v/%m")
        self.summary_live_progress.hide()
        summary_layout.addWidget(self.summary_live_progress)
        summary_layout.addWidget(self._build_summary_box())
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_detail_box())
        splitter.addWidget(self._build_preview_box())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 1200])
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)

        self._install_shortcuts()
        self._on_run_count_changed(initial=True)
        self._update_settings_status()

    # -- ツールバー ---------------------------------------------------------
    def _build_toolbar(self) -> QHBoxLayout:
        bar = FlowLayout()

        self.run_count_label = QLabel()
        self.bind(self.run_count_label.setText, "回数")
        bar.addWidget(self.run_count_label)

        self.run_count_combo = QComboBox()
        self.run_count_combo.addItems([str(n) for n in range(2, MAX_RUN_COUNT + 1)])
        self.run_count_combo.setCurrentText(str(self.config.normalized_run_count()))
        self.run_count_combo.currentTextChanged.connect(self._on_run_count_text)
        self.run_count_combo.setMaximumWidth(70)
        bar.addWidget(self.run_count_combo)

        def add_button(ja_text: str, slot) -> QPushButton:
            button = QPushButton()
            self.bind(button.setText, ja_text)
            button.clicked.connect(slot)
            bar.addWidget(button)
            return button

        add_button("入力設定", self.open_settings)
        add_button("再シミュレーションCSV", self.append_csv)
        list_toggle=QPushButton('一覧');list_toggle.setCheckable(True);list_toggle.setChecked(True)
        list_toggle.toggled.connect(lambda on:self.sample_panel.setVisible(on));bar.addWidget(list_toggle)
        self.btn_run = add_button("集計実行", self.run_analysis)
        from PySide6.QtWidgets import QToolButton, QMenu
        details=QPushButton('詳細');details.setCheckable(True);details.toggled.connect(self._toggle_detail_columns);bar.addWidget(details)
        self.detail_toggle=details
        filters=QPushButton("絞込");filters.setCheckable(True);filters.toggled.connect(lambda on:self.filter_panel.setVisible(on));bar.addWidget(filters)
        add_button("工程保存", self.save_project)
        add_button("工程を開く", self.open_project)
        add_button("旧バックアップを復元", self.open_backup_restore)
        more=QToolButton();more.setText('その他');more.setPopupMode(QToolButton.InstantPopup);menu=QMenu(more)
        for title,callback in [('集計結果',lambda:self.summary_dialog.show()),('明細CSV出力',self.export_detail_csv),
            ('CSV・画像ZIP作成',self.open_zip_dialog),('画像振り分け',self.open_image_sort),
            ('エラー詳細',self._show_error_tools_dialog)]:
            menu.addAction(title,callback)
        more.setMenu(menu);bar.addWidget(more)
        # Export/settings actions remain available without occupying image height.
        return self._finish_toolbar(bar)

    def _finish_toolbar(self,bar):
        bar.addStretch(1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(180)
        self.progress.hide()
        bar.addWidget(self.progress)

        self.settings_status = QLabel()
        self.settings_status.setWordWrap(True)
        self.settings_status.hide()
        bar.addWidget(self.settings_status)
        return bar

    # -- 上段（集計結果＋明細表） -------------------------------------------
    def _build_upper(self) -> QSplitter:
        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_summary_box())
        splitter.addWidget(self._build_detail_box())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([180, 1180])
        return splitter

    SUMMARY_ROWS = (
        ("total", "総数"),
        ("mismatch", "不一致数"),
        ("accuracy", "一致率"),
        ("gray", "①Gray品件数"),
        ("ex2", "②途中付着異物、ブレ件数"),
        ("effective_total", "①②を引いた総数"),
        ("effective_mismatch", "①②を引いた不一致数"),
        ("effective_accuracy", "一致率 ①②を除外"),
    )

    def _build_summary_box(self) -> SectionBox:
        box = SectionBox("結果")
        self.bind(box.setTitle, "結果")

        grid = QGridLayout()
        self.summary_labels: dict[str, QLabel] = {}
        for row, (key, ja_label) in enumerate(self.SUMMARY_ROWS):
            name = QLabel()
            self.bind(name.setText, ja_label)
            name.setWordWrap(True)
            grid.addWidget(name, row, 0)

            value = QLabel("0")
            value.setStyleSheet("font-weight: bold;")
            grid.addWidget(value, row, 1)
            self.summary_labels[key] = value

        grid.setColumnStretch(0, 1)
        box.add(grid)
        box.body().addStretch(1)
        box.setMinimumWidth(170)
        return box

    def _build_detail_box(self) -> SectionBox:
        box = SectionBox("明細（行単位）")
        self.sample_panel=box
        self.bind(box.setTitle, "明細（行単位）")

        self.filter_panel=QWidget();self.filter_panel.setLayout(self._build_filter_bar());self.filter_panel.hide()
        box.add(self.filter_panel)

        self.detail_hint = hint_label("")
        self.bind(
            self.detail_hint.setText,
            "※Gray列は、画像が現在GRAYフォルダに置かれているかを自動的に読み取って表示します（✓=GRAY）。"
            "GRAYの画像はCSVの自動判定（OK/NG）の対象外です。"
            "Gray / 除外② はダブルクリック、または選択行で G / E キーでも切り替えられます。"
            "GRAY設定は即時保存され、画像も専用フォルダへ移動します。",
        )
        self.detail_hint.hide()
        box.add(self.detail_hint)

        self.model = SimpleTableModel(row_color=self._row_color)
        self.proxy = NumericSortProxyModel()
        self.proxy.setSourceModel(self.model)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        # Qtの既定は降順。明示しないと No が逆順に並ぶ。
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._on_row_selected())
        box.add(self.table)

        self.bind_hook(self._rebuild_headers)
        box.setMinimumHeight(190)
        # The sample list uses the full available height.
        return box

    def _build_filter_bar(self) -> QHBoxLayout:
        bar = FlowLayout()

        self.machine_filters: list[QComboBox] = []
        self.machine_filter_labels: list[QLabel] = []
        for i in range(MAX_RUN_COUNT):
            label = QLabel(f"機械{i + 1}")
            bar.addWidget(label)
            self.machine_filter_labels.append(label)

            combo = QComboBox()
            combo.setMaximumWidth(90)
            combo.currentIndexChanged.connect(lambda _i: self._refresh_table())
            self.tr_.bind_items(lambda items, c=combo: _fill_combo(c, items), [ALL, "OK", "NG"])
            bar.addWidget(combo)
            self.machine_filters.append(combo)

        self.mismatch_label = QLabel()
        self.bind(self.mismatch_label.setText, "不一致")
        bar.addWidget(self.mismatch_label)
        self.mismatch_filter = QComboBox()
        self.mismatch_filter.currentIndexChanged.connect(lambda _i: self._refresh_table())
        self.tr_.bind_items(
            lambda items: _fill_combo(self.mismatch_filter, items), [ALL, "不一致のみ", "一致のみ"]
        )
        bar.addWidget(self.mismatch_filter)

        self.gray_label = QLabel("Gray")
        bar.addWidget(self.gray_label)
        self.gray_filter = QComboBox()
        self.gray_filter.currentIndexChanged.connect(lambda _i: self._refresh_table())
        self.tr_.bind_items(
            lambda items: _fill_combo(self.gray_filter, items), [ALL, "Grayのみ", "Gray以外"]
        )
        bar.addWidget(self.gray_filter)

        self.ex2_label = QLabel()
        self.bind(self.ex2_label.setText, "除外②")
        bar.addWidget(self.ex2_label)
        self.ex2_filter = QComboBox()
        self.ex2_filter.currentIndexChanged.connect(lambda _i: self._refresh_table())
        self.tr_.bind_items(
            lambda items: _fill_combo(self.ex2_filter, items), [ALL, "除外②のみ", "除外②以外"]
        )
        bar.addWidget(self.ex2_filter)

        self.tool_label = QLabel()
        self.bind(self.tool_label.setText, "ツール名検索")
        bar.addWidget(self.tool_label)
        self.tool_filter = QLineEdit()
        self.tool_filter.setMaximumWidth(200)
        self.tool_filter.textChanged.connect(lambda _t: self._refresh_table())
        bar.addWidget(self.tool_filter)

        self.btn_clear_filter = QPushButton()
        self.bind(self.btn_clear_filter.setText, "フィルタをクリア")
        self.btn_clear_filter.clicked.connect(self._clear_filters)
        bar.addWidget(self.btn_clear_filter)

        bar.addStretch(1)
        self.visible_count = QLabel("")
        bar.addWidget(self.visible_count)
        return bar

    # -- 下段（プレビュー） -------------------------------------------------
    def _build_preview_box(self) -> SectionBox:
        box = SectionBox("選択グループの画像比較")
        self.bind(box.setTitle, "選択グループの画像比較")

        self.image_matrix_model = RepeatabilityImageTableModel(self)
        self.image_matrix_model.set_details([], self.config.normalized_run_count())
        self.preview_empty = QLabel(self.tr("集計後に画像一覧を表示します。"))
        self.preview_empty.setAlignment(Qt.AlignCenter)
        self.preview_empty.setWordWrap(True)
        box.add(self.preview_empty)

        self.preview_matrix = QTableView()
        self.preview_matrix.setModel(self.image_matrix_model)
        self.preview_matrix.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.preview_matrix.setSelectionMode(QAbstractItemView.NoSelection)
        self.preview_matrix.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview_matrix.setSortingEnabled(False)
        self.preview_matrix.verticalHeader().setVisible(False)
        self.preview_matrix.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.preview_matrix.horizontalHeader().setStretchLastSection(False)
        self.preview_matrix.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.preview_matrix.setColumnHidden(0, True)
        self.preview_matrix.setMinimumHeight(360)
        self.preview_matrix.hide()
        self.image_matrix_delegate = RepeatabilityImageDelegate(self.loader, self.preview_matrix)
        self.preview_matrix.setItemDelegate(self.image_matrix_delegate)
        self.preview_matrix.doubleClicked.connect(self._on_image_matrix_double_clicked)
        box.body().addWidget(self.preview_matrix, 1)
        return box

    def _show_error_tools_dialog(self) -> None:
        detail = self._selected_detail()
        if detail is not None:
            no = detail.get("no", "-")
            text = self._error_tools_full_text or self.tr("エラー工具なし")
            title = f"エラー工具詳細｜No.{no}"
        elif self._task is not None:
            text = self.tr("集計中です。明細が追加されると選択した行の工具一覧が表示されます。")
            title = "エラー工具詳細｜集計中"
        else:
            text = self.tr("明細行を選択してください")
            title = "エラー工具詳細"
        self._error_tools_dialog.show_text(text, title)

    def _install_shortcuts(self) -> None:
        """選択行のGRAY / 除外② をキーで切り替える（原版には無い操作）。"""
        QShortcut(QKeySequence("G"), self, activated=lambda: self._toggle_selected("gray"))
        QShortcut(QKeySequence("E"), self, activated=lambda: self._toggle_selected("ex2"))
        QShortcut(QKeySequence("F5"), self, activated=self.run_analysis)

    # ------------------------------------------------------------------
    # 表の中身
    # ------------------------------------------------------------------
    def _columns(self) -> list[str]:
        n = self.config.normalized_run_count()
        return (["No"] + [f"機械{i}" for i in range(1, n + 1)]
                + [self.tr("一致判定"), "Gray", self.tr("除外②")])

    def _rebuild_headers(self) -> None:
        columns = self._columns()
        self.model.set_headers(columns)
        self.model.set_left_align_columns([])

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self._toggle_detail_columns(self.detail_toggle.isChecked())

    @staticmethod
    def _row_color(_row: int, values) -> str | None:
        """行の背景色。値の末尾に状態タグを隠して持たせてある。"""
        tag = values[-1] if values else "ok"
        return {
            "ex2": "#fff7cc",
            "gray": "#eeeeee",
            "mismatch": "#ffd9d9",
        }.get(tag)

    def _passes_filter(self, d: dict) -> bool:
        all_text = self.tr(ALL)
        for i, combo in enumerate(self.machine_filters[: self.config.normalized_run_count()]):
            want = combo.currentText()
            if want and want != all_text:
                judge = d["machine"][i] if i < len(d["machine"]) else ""
                if judge != want:
                    return False

        mm = self.mismatch_filter.currentText()
        if mm == self.tr("不一致のみ") and not d["mismatch"]:
            return False
        if mm == self.tr("一致のみ") and d["mismatch"]:
            return False

        gr = self.gray_filter.currentText()
        if gr == self.tr("Grayのみ") and not d["gray"]:
            return False
        if gr == self.tr("Gray以外") and d["gray"]:
            return False

        ex = self.ex2_filter.currentText()
        if ex == self.tr("除外②のみ") and not d["ex2"]:
            return False
        if ex == self.tr("除外②以外") and d["ex2"]:
            return False

        kw = self.tool_filter.text().strip()
        if kw and kw not in d.get("ng_tools_text", ""):
            return False
        return True

    def _refresh_table(self, keep_no: int | None = None) -> None:
        rows = [self._table_row(d) for d in self.details if self._passes_filter(d)]
        self.model.set_rows(rows)
        self.visible_count.setText(f"{len(rows)} / {len(self.details)}")

        if keep_no is not None:
            self._select_no(keep_no)
        if not self.table.selectionModel().hasSelection() and self.proxy.rowCount():
            self.table.selectRow(0)

    def _table_row(self, detail: dict) -> list:
        n = self.config.normalized_run_count()
        machine_values = list(detail["machine"])[:n] + [""] * max(0, n - len(detail["machine"]))
        return [detail["no"]] + machine_values + [
            self.tr("不一致") if detail["mismatch"] else self.tr("一致"),
            "✓" if detail["gray"] else "",
            "1" if detail["ex2"] else "0",
            A.status_tag(detail),  # 末尾は行色用の隠し値（列としては出さない）
        ]

    def _select_no(self, no: int) -> None:
        for proxy_row in range(self.proxy.rowCount()):
            index = self.proxy.index(proxy_row, 0)
            if str(index.data()) == str(no):
                self.table.selectRow(proxy_row)
                self.table.scrollTo(index)
                return

    def _selected_detail(self) -> dict | None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            return None
        try:
            no = int(indexes[0].data())
        except (TypeError, ValueError):
            return None
        return self._detail_by_no.get(no)

    def _clear_filters(self) -> None:
        for combo in self.machine_filters:
            combo.setCurrentIndex(0)
        self.mismatch_filter.setCurrentIndex(0)
        self.gray_filter.setCurrentIndex(0)
        self.ex2_filter.setCurrentIndex(0)
        self.tool_filter.clear()
        self._refresh_table()

    # ------------------------------------------------------------------
    # GRAY / 除外② の切り替え
    # ------------------------------------------------------------------
    def _on_double_click(self, index) -> None:
        columns = self._columns()
        col = index.column()
        if col >= len(columns):
            return
        name = columns[col]
        if name == "Gray":
            self._toggle_selected("gray")
        elif name == self.tr("除外②"):
            self._toggle_selected("ex2")

    def _toggle_selected(self, field_name: str) -> None:
        detail = self._selected_detail()
        if detail is None:
            return

        detail[field_name] = not detail[field_name]
        if field_name == "gray":
            errors = self.manual_state.move_images(detail, self.config)
            if errors:
                warn(self, "画像移動の一部失敗",
                     self.tr("一部の画像を移動できませんでした。設定情報は保存されています。")
                     + "\n" + "\n".join(errors[:10]))

        self._reset_live_summary_counts()
        self._apply_summary(A.summarize(self.details))
        self._refresh_table(keep_no=detail["no"])
        self._on_row_selected()

    # ------------------------------------------------------------------
    # プレビュー
    # ------------------------------------------------------------------
    def _toggle_detail_columns(self, expanded):
        n = self.config.normalized_run_count()
        for column in range(1, n + 1):
            self.table.setColumnHidden(column, True)
        self.table.setColumnHidden(n + 2, False)
        self.table.setColumnHidden(n + 3, not expanded)
        self.detail_hint.setVisible(expanded)
        self.note.setVisible(expanded)

    def _clear_preview(self) -> None:
        self._error_tools_full_text = ""
        self._error_tools_dialog.set_content(
            self.tr("明細行を選択してください"), "エラー工具詳細"
        )
        self._show_group_preview(None)

    def _on_row_selected(self) -> None:
        detail = self._selected_detail()
        if detail is None:
            if self._task is not None:
                self._analysis_keep_no = None
            self._clear_preview()
            return

        tools_text = detail.get("ng_tools_text", "").strip()
        if tools_text:
            import re
            tools_text = re.sub(r"\s*/\s*(?=\d+回目\s*[:：])", "\n", tools_text)
        self._error_tools_full_text = tools_text
        self._analysis_keep_no = int(detail["no"])
        self._error_tools_dialog.set_content(
            tools_text or self.tr("エラー工具なし"),
            f"エラー工具詳細｜No.{detail.get('no', '-')}",
        )
        self._show_group_preview(detail)

    def _show_group_preview(self, detail: dict | None) -> None:
        self.image_matrix_delegate.clear_metadata_cache()
        self.image_matrix_model.set_details(
            [detail] if detail is not None else [], self.config.normalized_run_count()
        )
        self.preview_matrix.setColumnHidden(0, True)
        self.preview_matrix.setVisible(detail is not None)
        self.preview_empty.setVisible(detail is None)
        self.preview_empty.setText(self.tr("左側の一覧から番号を選択してください。"))

    def _on_image_matrix_double_clicked(self, index) -> None:
        if not index.isValid() or index.column() == 0:
            return
        try:
            detail = self.image_matrix_model.row_at(index.row())[index.column()]
        except (IndexError, TypeError):
            return
        captions = []
        for run_index in range(MAX_RUN_COUNT):
            if run_index >= len(detail.get("machine", [])):
                captions.append("")
                continue
            machine = detail["machine"][run_index]
            dates = detail.get("dates", [])
            image_sets = detail.get("images", [])
            run_paths = image_sets[run_index] if run_index < len(image_sets) else []
            date_text = dates[run_index] if run_index < len(dates) else "-"
            img_time = image_timestamp_text(run_paths) or "-"
            captions.append(
                f"{run_index + 1}回目｜{machine}\nCSV: {date_text or '-'}  IMG: {img_time}"
            )
        self._group_zoom_dialog.show_detail(
            detail, f"No.{detail.get('no', '-')}｜五回画像比較", captions
        )

    def _on_image_ready(self, _path: str, _pixmap, _w: int, _h: int) -> None:
        if hasattr(self, "preview_matrix"):
            self.preview_matrix.viewport().update()

    # ------------------------------------------------------------------
    # 回数の変更
    # ------------------------------------------------------------------
    def append_csv(self) -> None:
        if self._task is not None:
            return
        options = {
            f"{i + 1}回目｜{os.path.basename(run.csv)}": run
            for i, run in enumerate(self.config.active_runs()) if run.csv.strip()
        }
        if not options:
            warn(self, "再シミュレーションCSV", "先に元CSVを設定してください。")
            return
        choice, accepted = QInputDialog.getItem(
            self, "再シミュレーションCSV", "元CSVの回を選択", list(options), 0, False,
        )
        if not accepted:
            return
        run = options[choice]
        path, _ = QFileDialog.getOpenFileName(
            self, "再シミュレーションCSVを選択（元CSVと同じサンプル順）",
            run.simulation_csv or run.csv, "CSV (*.csv)",
        )
        if not path:
            return
        run.simulation_csv = path
        self._on_run_count_changed()
        self.set_status(f"再シミュレーションCSVを設定しました｜{choice}")

    def _on_run_count_text(self, text: str) -> None:
        try:
            self.config.run_count = int(text)
        except ValueError:
            return
        self._on_run_count_changed()

    def _on_run_count_changed(self, initial: bool = False) -> None:
        n = self.config.normalized_run_count()
        for i in range(MAX_RUN_COUNT):
            visible = i < n
            self.machine_filters[i].setVisible(visible)
            self.machine_filter_labels[i].setVisible(visible)
            if not visible:
                self.machine_filters[i].setCurrentIndex(0)

        # 回数が変わると列構成が変わるため、既存の集計結果はクリアして再集計を促す
        if not initial:
            self.details = []
            self._detail_by_no.clear()
            self.summary = {}
            self._reset_live_summary_counts()
            A.save_config(self.config)

        self._rebuild_headers()
        self._refresh_table()
        self._clear_preview()
        self._apply_summary(A.summarize(self.details))
        if not initial:
            self.summary_live_status.setText("未集計")
            self.summary_live_progress.hide()
        self._update_settings_status()
        if hasattr(self, '_input_panel'):
            self._input_panel.refresh_from_tool()

    def _update_settings_status(self) -> None:
        n = self.config.normalized_run_count()
        active = self.config.active_runs()
        csv_count = sum(1 for r in active if r.csv.strip())
        img_count = sum(1 for r in active if r.image_dir.strip())
        rev_count = sum(1 for r in active if r.reverse)
        self.settings_status.setText(
            f"{self.tr('入力設定')}: {n}回, CSV {csv_count}/{n}, "
            f"{self.tr('画像フォルダ')} {img_count}/{n}, "
            f"{self.tr('機種')}={self.config.machine_model.strip() or self.tr('未設定')}, "
            f"{self.config.inspection_side}, {self.tr('目標')}={self.config.target_accuracy}%, "
            f"{self.tr('反転')} {rev_count}"
        )

    def _apply_summary(self, summary: dict) -> None:
        self.summary = summary
        for key, _ja in self.SUMMARY_ROWS:
            value = summary.get(key, 0)
            if key.endswith("accuracy"):
                self.summary_labels[key].setText(f"{value:.2f}%")
            else:
                self.summary_labels[key].setText(str(value))

    @staticmethod
    def _empty_live_summary_counts() -> dict[str, int]:
        return {
            "total": 0,
            "mismatch": 0,
            "gray": 0,
            "ex2": 0,
            "effective_total": 0,
            "effective_mismatch": 0,
        }

    def _adjust_live_summary(self, detail: dict, amount: int = 1) -> None:
        counts = self._live_summary_counts
        counts["total"] += amount
        counts["mismatch"] += amount * int(bool(detail.get("mismatch")))
        counts["gray"] += amount * int(bool(detail.get("gray")))
        counts["ex2"] += amount * int(bool(detail.get("ex2")))
        if not detail.get("gray") and not detail.get("ex2"):
            counts["effective_total"] += amount
            counts["effective_mismatch"] += amount * int(bool(detail.get("mismatch")))

    def _reset_live_summary_counts(self) -> None:
        self._live_summary_counts = self._empty_live_summary_counts()
        for detail in self.details:
            self._adjust_live_summary(detail)

    def _live_summary_snapshot(self) -> dict:
        counts = dict(self._live_summary_counts)
        total = counts["total"]
        effective_total = counts["effective_total"]
        counts["accuracy"] = (
            (total - counts["mismatch"]) / total * 100.0 if total else 0.0
        )
        counts["effective_accuracy"] = (
            (effective_total - counts["effective_mismatch"]) / effective_total * 100.0
            if effective_total else 0.0
        )
        return counts

    # ------------------------------------------------------------------
    # 各機能
    # ------------------------------------------------------------------
    def file_settings_widget(self):
        from .input_panel import RepeatabilityInputPanel
        if not hasattr(self, '_input_panel'):
            self._input_panel = RepeatabilityInputPanel(self)
        return self._input_panel

    def open_settings(self) -> None:
        shell = self.window()
        show = getattr(shell, 'show_file_manager', None)
        if callable(show):
            show()  # docked editor; the main work page stays visible and is pushed aside
            return
        dialog = SettingsDialog(self.config, self)  # stand-alone fallback
        if dialog.exec() == SettingsDialog.Accepted:
            A.save_config(self.config)
            self.run_count_combo.setCurrentText(str(self.config.normalized_run_count()))
            self._update_settings_status()

    def _validate_inputs(self) -> bool:
        n = self.config.normalized_run_count()
        for i, run in enumerate(self.config.active_runs(), start=1):
            if not run.csv.strip() or not os.path.isfile(run.csv.strip()):
                warn(self, "入力エラー", f"{i}" + self.tr("回目のCSVが未指定、または存在しません。"))
                return False
            if run.simulation_csv.strip() and not os.path.isfile(run.simulation_csv.strip()):
                warn(self, "入力エラー", f"{i}回目の再シミュレーションCSVが存在しません。")
                return False
            if run.image_dir.strip() and not os.path.isdir(run.image_dir.strip()):
                warn(self, "入力エラー", f"{i}" + self.tr("回目の画像フォルダが存在しません。"))
                return False
        try:
            if int(self.config.block_size.strip()) <= 0 or int(self.config.max_rows.strip()) <= 0:
                raise ValueError
        except Exception:
            warn(self, "入力エラー",
                 self.tr("反転ブロック行数／反転対象の先頭行数は正の整数で指定してください。"))
            return False
        return True

    def run_analysis(self) -> None:
        if self._task is not None:
            return
        panel = getattr(self, '_input_panel', None)
        if panel is not None and not panel.save():
            return
        if not self._validate_inputs():
            return
        A.save_config(self.config)
        self._update_settings_status()

        selected = self._selected_detail()
        self._analysis_keep_no = int(selected["no"]) if selected is not None else None
        self._analysis_processed = 0
        self._analysis_total = 0
        self.details = []
        self._detail_by_no.clear()
        self._reset_live_summary_counts()
        self._apply_summary(self._live_summary_snapshot())
        self._refresh_table()
        self._clear_preview()
        self.loader.clear()

        self.btn_run.setEnabled(False)
        self.progress.show()
        self.set_status(self.tr("集計中..."))
        self.summary_live_status.setText(self.tr("CSVを読み込み中..."))
        self.summary_live_progress.setRange(0, 0)
        self.summary_live_progress.show()
        if self._error_tools_dialog.isVisible():
            if self._analysis_keep_no is not None:
                message = self.tr("CSVを読み込み中です。選択中のサンプルを解析すると工具一覧を更新します。")
                title = f"エラー工具詳細｜No.{self._analysis_keep_no}"
            else:
                message = self.tr("CSVを読み込み中です。明細が追加されると選択した行の工具一覧が表示されます。")
                title = "エラー工具詳細｜集計中"
            self._error_tools_dialog.set_content(message, title)

        def work(report, config):
            def publish_batch(batch, processed, total):
                self.analysis_update.emit((batch, processed, total))

            return A.analyze(config, report=report, on_batch=publish_batch)

        self._task = BackgroundTask(work, self.config, parent=self)
        self._task.progress.connect(self._on_analysis_progress)
        self._task.finished_ok.connect(self._on_analysis_done)
        self._task.failed.connect(self._on_analysis_failed)
        self._task.start()

    def _on_analysis_progress(self, message: str) -> None:
        self.set_status(message)
        if self._analysis_total == 0:
            self.summary_live_status.setText(message)
        if self._error_tools_dialog.isVisible() and self._selected_detail() is None:
            if self._analysis_keep_no is not None:
                title = f"エラー工具詳細｜No.{self._analysis_keep_no}"
            else:
                title = "エラー工具詳細｜集計中"
            self._error_tools_dialog.set_content(message, title)

    def _on_analysis_update(self, payload) -> None:
        batch, processed, total = payload
        if not batch:
            return

        keep_no = self._analysis_keep_no
        self.manual_state.apply_to(batch)
        self.details.extend(batch)
        rows = []
        for detail in batch:
            no = int(detail["no"])
            self._detail_by_no[no] = detail
            self._adjust_live_summary(detail)
            if self._passes_filter(detail):
                rows.append(self._table_row(detail))

        self.model.append_rows(rows)
        visible_total = self.proxy.rowCount()
        self.visible_count.setText(f"{visible_total} / {len(self.details)}")

        self._analysis_processed = processed
        self._analysis_total = total
        self.summary_live_progress.setRange(0, max(1, total))
        self.summary_live_progress.setValue(min(processed, max(1, total)))
        self.summary_live_status.setText(
            self.tr("突き合わせ中") + f"  {processed:,}/{total:,}"
        )
        self._apply_summary(self._live_summary_snapshot())

        if keep_no is not None:
            self._analysis_keep_no = keep_no
            selected = self._selected_detail()
            if selected is None or int(selected["no"]) != keep_no:
                self._select_no(keep_no)
            if self._selected_detail() is None and self._error_tools_dialog.isVisible():
                self._error_tools_dialog.set_content(
                    self.tr("選択中のサンプルを解析しています...")
                    + f"\n{processed:,}/{total:,}",
                    f"エラー工具詳細｜No.{keep_no}",
                )
        elif self._error_tools_dialog.isVisible() and self._selected_detail() is None:
            self._error_tools_dialog.set_content(
                self.tr("集計中です。明細が追加されると選択した行の工具一覧が表示されます。")
                + f"\n{processed:,}/{total:,}",
                "エラー工具詳細｜集計中",
            )

    def _on_analysis_done(self, payload) -> None:
        self._task = None
        details, lengths = payload
        self.btn_run.setEnabled(True)
        self.progress.hide()

        selected = self._selected_detail()
        keep_no = int(selected["no"]) if selected is not None else self._analysis_keep_no

        self.manual_state.apply_to(details)
        self.details = details
        self._detail_by_no = {int(d["no"]): d for d in details}
        self.loader.clear()

        if len(set(lengths)) != 1:
            warn(self, "行数差異",
                 f"{self.config.normalized_run_count()}"
                 + self.tr("回分CSVの有効行数が一致しないため、最小行数で集計します。"))

        self._reset_live_summary_counts()
        self._apply_summary(A.summarize(details))
        self._refresh_table(keep_no=keep_no)
        if self._selected_detail() is not None:
            self._on_row_selected()
        else:
            self._clear_preview()
        self._analysis_processed = len(details)
        self._analysis_total = len(details)
        self.summary_live_progress.setRange(0, max(1, len(details)))
        self.summary_live_progress.setValue(max(1, len(details)))
        self.summary_live_status.setText(self.tr("集計完了") + f"｜{len(details):,}件")
        self.set_status(self.tr("集計完了") + f"  {len(details)}")
        self.mark_file_workspace_ready()

    def _on_analysis_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_run.setEnabled(True)
        self.progress.hide()
        self.set_status(self.tr("集計に失敗しました。"))
        if self._analysis_total:
            self.summary_live_progress.setRange(0, max(1, self._analysis_total))
            self.summary_live_progress.setValue(min(self._analysis_processed, self._analysis_total))
        else:
            self.summary_live_progress.hide()
        self.summary_live_status.setText(
            self.tr("集計失敗") + f"｜部分結果 {len(self.details):,}件"
        )
        if self._error_tools_dialog.isVisible():
            self._error_tools_dialog.set_content(
                self.tr("集計に失敗しました。画面に表示されている部分結果を確認してください。"),
                "エラー工具詳細｜集計失敗",
            )
        error(self, "解析エラー", self.tr("CSV/画像の解析に失敗しました。") + f"\n{message}")

    # -- 明細CSV ------------------------------------------------------------
    def export_detail_csv(self) -> None:
        if not self.details:
            warn(self, "出力不可", self.tr("先に集計実行してください。"))
            return

        run_count = len(self.details[0]["machine"])
        default_name = f"repeatability_{run_count}run_result.csv"
        out, _ = QFileDialog.getSaveFileName(
            self, self.tr("明細CSV保存"), default_name, "CSV (*.csv)"
        )
        if not out:
            return

        import csv as _csv

        header = (["No"] + [f"machine_run{i}" for i in range(1, run_count + 1)]
                  + ["mismatch", "gray", "exclude2", "ng_tools"])
        try:
            with open(out, "w", encoding="cp932", newline="", errors="replace") as f:
                w = _csv.writer(f)
                w.writerow(["機種", self.config.machine_model.strip() or "未設定"])
                w.writerow(["検査端", self.config.inspection_side])
                w.writerow(["目標一致率", self.config.target_accuracy.strip() + "%"])
                w.writerow(["総数", self.summary.get("total", 0)])
                w.writerow(["不一致数", self.summary.get("mismatch", 0)])
                w.writerow(["一致率", f"{self.summary.get('accuracy', 0):.2f}%"])
                w.writerow(["①Gray品件数", self.summary.get("gray", 0)])
                w.writerow(["②途中付着異物、ブレ件数", self.summary.get("ex2", 0)])
                w.writerow(["①②を引いた総数", self.summary.get("effective_total", 0)])
                w.writerow(["①②を引いた不一致数", self.summary.get("effective_mismatch", 0)])
                w.writerow(["一致率 ①②を除外", f"{self.summary.get('effective_accuracy', 0):.2f}%"])
                w.writerow([])
                w.writerow(header)
                for d in self.details:
                    w.writerow([d["no"]] + d["machine"] + [
                        1 if d["mismatch"] else 0,
                        1 if d["gray"] else 0,
                        1 if d["ex2"] else 0,
                        d.get("ng_tools_text", ""),
                    ])
        except Exception as exc:
            error(self, "出力エラー", self.tr("CSV出力に失敗しました。") + f"\n{exc}")
            return

        info(self, "出力完了", self.tr("保存しました。") + f"\n{out}")

    # -- Excelレポート ------------------------------------------------------
    def export_excel_report(self) -> None:
        if not self.details:
            warn(self, "出力不可", self.tr("先に集計実行してください。"))
            return
        if self._task is not None and self._task.is_running:
            warn(self, "処理中", self.tr("別の処理が実行中です。完了してから再度お試しください。"))
            return
        if not lazy.ensure_openpyxl():
            error(self, "openpyxl未導入",
                  self.tr("Excelレポートの作成には openpyxl が必要です。") + "\n\npip install openpyxl")
            return
        if not lazy.ensure_pillow():
            error(self, "Pillow未導入",
                  self.tr("画像付きレポートの作成には Pillow が必要です。") + "\n\npip install pillow")
            return

        import re as _re
        import time as _time
        from .report_excel import build_excel_report

        run_count = len(self.details[0].get("machine", [])) or self.config.normalized_run_count()
        timestamp = _time.strftime("%Y%m%d_%H%M%S")
        model_safe = _re.sub(r'[\/:*?"<>|]', "_", self.config.machine_model.strip() or "機種未設定")
        default_name = (f"繰返し精度評価レポート_{model_safe}_{self.config.inspection_side}"
                        f"_{run_count}回_{timestamp}.xlsx")

        out, _ = QFileDialog.getSaveFileName(
            self, self.tr("Excel画像レポートを保存"), default_name, "Excel Workbook (*.xlsx)"
        )
        if not out:
            return

        meta = {
            "machine_model": self.config.machine_model.strip(),
            "inspection_side": self.config.inspection_side,
            "target_accuracy": self.config.target_accuracy,
            "block_size": self.config.block_size,
            "max_rows": self.config.max_rows,
            "runs": [
                {
                    "csv": r.csv.strip(),
                    "reverse": r.reverse,
                    "image_dir": r.image_dir.strip(),
                    "report_image_dir": r.image_dir.strip(),
                }
                for r in self.config.runs
            ],
        }

        # openpyxl + 画像貼付は数秒かかることがあるのでGUI threadから外す。
        # progress barはindeterminate animationのまま動き、前台は操作可能。
        self.progress.show()
        self.set_status(self.tr("Excel画像レポートをバックグラウンドで作成中..."))
        details_snapshot = list(self.details)
        summary_snapshot = dict(self.summary)

        def work(report, output_path, details, summary, metadata, runs):
            report("Excelレポート準備中...")
            result = build_excel_report(output_path, details, summary, metadata, runs)
            report("Excelレポート保存完了")
            return output_path, result

        self._task = BackgroundTask(
            work, out, details_snapshot, summary_snapshot, meta, run_count,
            parent=self, workload="interactive")
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_excel_report_done)
        self._task.failed.connect(self._on_generic_failed)
        self._task.start()

    def _on_excel_report_done(self, payload) -> None:
        self._task = None
        self.progress.hide()
        out, counts = payload
        self.set_status(self.tr("Excel画像レポート作成完了"))
        info(self, "出力完了",
             self.tr("Excel画像レポートを保存しました。") + "\n\n"
             + f"GRAY: {counts['gray']} / {self.tr('画像')}{counts['gray_images']}\n"
             + f"{self.tr('除外②')}: {counts['ex2']} / {self.tr('画像')}{counts['ex2_images']}\n"
             + f"{self.tr('不一致')}: {counts['mismatch']} / {self.tr('画像')}{counts['mismatch_images']}\n\n{out}")

    # -- ZIP ----------------------------------------------------------------
    def open_zip_dialog(self) -> None:
        dialog = ZipDialog(self.config, self)
        if dialog.exec() != ZipDialog.Accepted:
            return

        selected = dialog.selected_runs()
        source_kind = dialog.source_kind()
        out_dir = dialog.output_dir()
        include_manifest = dialog.include_manifest()

        self.progress.show()
        self.set_status(self.tr("ZIP作成中..."))

        def work(report, config):
            return image_sort.create_run_zips(
                config, selected, source_kind, out_dir, include_manifest, report=report
            )

        self._task = BackgroundTask(work, self.config, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_zip_done)
        self._task.failed.connect(self._on_generic_failed)
        self._task.start()

    def _on_zip_done(self, results) -> None:
        self._task = None
        self.progress.hide()
        self.set_status(self.tr("ZIP作成完了"))
        info(self, "ZIP作成完了", "\n".join(results))

    # -- 画像振り分け -------------------------------------------------------
    def open_image_sort(self) -> None:
        if not self.details:
            warn(self, "画像振り分け", self.tr("先に集計実行してください。"))
            return

        dialog = ImageSortDialog(self)
        if dialog.exec() != ImageSortDialog.Accepted:
            return

        move = dialog.move_files()
        self.progress.show()
        self.set_status(self.tr("画像を振り分けています..."))

        def work(report, details, config):
            return image_sort.sort_images_by_judgment(details, config, move, report=report)

        self._task = BackgroundTask(work, self.details, self.config, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(lambda r: self._on_sort_done(r, move))
        self._task.failed.connect(self._on_generic_failed)
        self._task.start()

    def _on_sort_done(self, result, move: bool) -> None:
        self._task = None
        processed, skipped, errors, error_lines = result
        self.progress.hide()
        self.loader.clear()
        self.set_status(self.tr("画像振り分け完了"))

        action = self.tr("移動") if move else self.tr("コピー")
        summary = (f"{action}: {processed}\n"
                   f"{self.tr('スキップ')}: {skipped}\n"
                   f"{self.tr('エラー')}: {errors}")
        if error_lines:
            summary += "\n\n" + "\n".join(error_lines[:10])
            if len(error_lines) > 10:
                summary += f"\n... +{len(error_lines) - 10}"
        info(self, "画像振り分け完了", summary)
        self._on_row_selected()

    def _on_generic_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.progress.hide()
        self.set_status(self.tr("処理に失敗しました。"))
        error(self, "エラー", message)

    # -- 工程 ---------------------------------------------------------------
    def save_project(self) -> None:
        if self._task is not None:
            return
        from vision_studio_app.io_services import atomic_json

        path = self._project_path
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                self, "工程保存", "project.repeatability.json",
                "Repeatability (*.repeatability.json)",
            )
            if not path:
                return
            if not path.lower().endswith(".json"):
                path += ".repeatability.json"
        try:
            atomic_json(path, {
                "project_type": "InspectionSuite.Repeatability",
                "version": 1,
                "config": self.config.to_payload(),
                "manual_state": self.manual_state.data,
                "analyzed": bool(self.details),
            })
        except Exception as exc:
            error(self, "工程保存", str(exc))
            return
        self._project_path = path
        self.set_status(f"工程保存完了｜{path}")

    def open_project(self) -> None:
        if self._task is not None:
            return
        import json

        path, _ = QFileDialog.getOpenFileName(
            self, "工程を開く", self._project_path,
            "Repeatability (*.repeatability.json);;JSON (*.json)",
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as stream:
                data = json.load(stream)
            if (not isinstance(data, dict)
                    or data.get("project_type") != "InspectionSuite.Repeatability"
                    or data.get("version") != 1
                    or not isinstance(data.get("config"), dict)
                    or not isinstance(data.get("manual_state"), dict)
                    or not isinstance(data["manual_state"].get("samples"), dict)):
                raise ValueError("繰返し性評価の工程ファイルではありません。")
            config = A.AnalysisConfig.from_payload(data["config"])
        except Exception as exc:
            error(self, "工程を開く", str(exc))
            return
        self.manual_state.replace(data["manual_state"])
        self._apply_project_config(config)
        self._project_path = path
        self.set_status(f"工程読込完了｜{path}")
        if data.get("analyzed"):
            self.run_analysis()

    def _apply_project_config(self, config) -> None:
        self.config = config
        previous = self.run_count_combo.blockSignals(True)
        try:
            self.run_count_combo.setCurrentText(str(config.normalized_run_count()))
        finally:
            self.run_count_combo.blockSignals(previous)
        self._on_run_count_changed()

    def open_backup_restore(self) -> None:
        if self._task is not None:
            return
        root = A.backup_root(self.config)
        main_folder = ""
        if not root:
            main_folder = QFileDialog.getExistingDirectory(self, "作業状態を復元する検証の主フォルダーを選択")
            if not main_folder:
                return
            root = A.backup_root(self.config, main_folder)
        backups = A.list_backups(self.config, main_folder)
        dialog = BackupRestoreDialog(backups, self, root)
        if dialog.exec() != BackupRestoreDialog.Accepted:
            return
        folder = dialog.selected_folder()
        if not folder:
            return
        try:
            config = A.restore_backup(folder, self.manual_state)
        except Exception as exc:
            error(self, "作業状態の復元失敗", str(exc))
            return

        self._apply_project_config(config)
        self._project_path = ""
        info(self, "作業状態の復元完了",
             self.tr("選択したバックアップフォルダから設定を復元しました。") + "\n\n"
             + f"{self.tr('機種')}：{self.config.machine_model or self.tr('未設定')}\n"
             + f"{self.tr('検査端')}：{self.config.inspection_side}\n"
             + f"{self.tr('回数')}：{self.config.normalized_run_count()}\n{folder}")

    # ------------------------------------------------------------------
    def on_close(self) -> bool:
        A.save_config(self.config)
        return True


def _fill_combo(combo: QComboBox, items: list[str]) -> None:
    """言語切り替え時に、選んでいた位置を保ったまま選択肢を入れ替える。"""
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
    raise SystemExit(run_standalone(RepeatabilityTool))
