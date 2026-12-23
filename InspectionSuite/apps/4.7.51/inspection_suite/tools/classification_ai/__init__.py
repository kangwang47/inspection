# -*- coding: utf-8 -*-
"""AI画像分類。

学習は独立した学習ツールで行います。この画面では、機種・側別、外部ConvNeXtモデルの割り当て、
単一または一括判定、4枚の画像の疑い箇所の表示、目視確認と分類結果の保存を行います。
"""

from __future__ import annotations

import os
from pathlib import Path
from collections import Counter

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QProgressBar,
    QPushButton,
    QSplitter,
    QGroupBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core import lazy
from core.constants import COLOR_GRAY, COLOR_MANUAL_MATCH, COLOR_MISMATCH
from core.imageloader import ImageLoader
from core.viewport_prefetch import ViewportPrefetchController
from .defect_overlay import DefectImageTile
from core.tablemodel import NumericSortProxyModel, SimpleTableModel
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

from . import samples as S
from .store import AiStore, safe_name
from .model_library import ConvNeXtModelLibrary
from .convnext_runtime import ConvNeXtRuntime

__all__ = ["ClassificationAiTool"]

CATEGORY_COLORS = {"OK": COLOR_MANUAL_MATCH, "NG": COLOR_MISMATCH, "GRAY": COLOR_GRAY}


class ClassificationAiTool(ToolTab):
    TITLE = "ConvNeXtプローブ判定（AI）"
    DESCRIPTION = ("学習ツールで作成したFourView ConvNeXtモデルで4枚のプローブ画像をまとめて判定します。"
                   "AIが疑わしいと判断した画像を赤枠で示し、OK/NG/GRAYは目視で修正できます。")

    def build(self) -> None:
        self.store = AiStore()
        self.store.load_settings()

        self.root_dir = ""
        self.samples: list[dict] = []
        self.current_index = -1
        self._task = None
        self._scan_task = None
        self._busy = False

        # 新版主判定：训练工作台输出的 FourView ConvNeXt-Tiny。
        self.model_library = ConvNeXtModelLibrary()
        self.convnext = ConvNeXtRuntime(self)
        self.convnext.loaded.connect(self._on_convnext_loaded)
        self.convnext.failed.connect(self._on_convnext_failed)
        self.convnext_model_path = ""
        self.model_threshold = 0.5

        self.loader = ImageLoader(self, cache_size=512)
        self.loader.ready.connect(self._on_image_ready)
        self._pending_tiles: dict[str, list[DefectImageTile]] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        layout.addWidget(self._build_top_box())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([460, 1100])
        layout.addWidget(splitter, 1)

        layout.addWidget(self._build_action_box())

        self.log = LogPanel()
        self.log.setMaximumHeight(90)
        layout.addWidget(self.log)

        self._install_shortcuts()
        self._restore_active_machine()

    # ==================================================================
    # 画面の組み立て
    # ==================================================================
    def _build_top_box(self) -> SectionBox:
        box = SectionBox("機種・画像フォルダ・モデル")
        self.bind(box.setTitle, "機種・画像フォルダ・モデル")

        row = QHBoxLayout()
        machine_label = QLabel()
        self.bind(machine_label.setText, "学習機種")
        row.addWidget(machine_label)

        self.machine_combo = QComboBox()
        self.machine_combo.setMinimumWidth(190)
        self.machine_combo.addItems(self.store.machine_names)
        row.addWidget(self.machine_combo)

        side_label = QLabel("側別")
        row.addWidget(side_label)
        self.side_combo = QComboBox()
        self.side_combo.addItem("A側", "A")
        self.side_combo.addItem("B側", "B")
        self.side_combo.setMinimumWidth(85)
        row.addWidget(self.side_combo)

        self.btn_load_machine = QPushButton("読み込み")
        self.btn_load_machine.setToolTip("選択中の機種とA/B側の設定を読み込みます")
        self.btn_load_machine.clicked.connect(self.load_selected_machine)
        row.addWidget(self.btn_load_machine)

        for text, slot in (("新規機種登録", self.register_machine),
                           ("機種設定バックアップ", self.backup_registry),
                           ("機種設定復元", self.restore_registry)):
            button = QPushButton()
            self.bind(button.setText, text)
            button.clicked.connect(slot)
            row.addWidget(button)
        self.machine_loaded_label = QLabel("未読み込み")
        self.machine_loaded_label.setStyleSheet(
            "color:#C00000; font-weight:bold;"
        )
        row.addWidget(self.machine_loaded_label)
        row.addStretch(1)
        box.add(row)

        folder_row = QHBoxLayout()
        folder_label = QLabel()
        self.bind(folder_label.setText, "画像フォルダ")
        folder_row.addWidget(folder_label)

        self.folder_label = QLabel()
        self.bind(self.folder_label.setText, "未選択")
        self.folder_label.setStyleSheet("color: #444444;")
        folder_row.addWidget(self.folder_label, 1)

        for text, slot in (("フォルダを選択", self.choose_folder),
                           ("再読み込み", self.load_images)):
            button = QPushButton()
            self.bind(button.setText, text)
            button.clicked.connect(slot)
            folder_row.addWidget(button)
        box.add(folder_row)

        # ---- 共享ConvNeXt模型库 -------------------------------------------
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("共有モデル"))

        self.shared_model_combo = QComboBox()
        self.shared_model_combo.setMinimumWidth(240)
        self.shared_model_combo.currentTextChanged.connect(self._shared_model_selected)
        model_row.addWidget(self.shared_model_combo)

        self.btn_bind_model = QPushButton("現在の機種に割り当て")
        self.btn_bind_model.clicked.connect(self.bind_selected_model)
        model_row.addWidget(self.btn_bind_model)

        self.btn_refresh_models = QPushButton("モデル一覧を更新")
        self.btn_refresh_models.clicked.connect(self.refresh_shared_models)
        model_row.addWidget(self.btn_refresh_models)

        self.btn_model_folder = QPushButton("モデルフォルダーを選択")
        self.btn_model_folder.clicked.connect(self.choose_model_library_folder)
        model_row.addWidget(self.btn_model_folder)

        self.btn_model_file = QPushButton("モデルファイルを選択")
        self.btn_model_file.clicked.connect(self.choose_convnext_model_file)
        model_row.addWidget(self.btn_model_file)

        self.bound_model_label = QLabel("現在の機種に割り当て済み：なし")
        self.bound_model_label.setStyleSheet("color:#1F4E78; font-weight:bold;")
        model_row.addWidget(self.bound_model_label, 1)
        box.add(model_row)

        self.model_library_path_label = QLabel(
            f"モデルフォルダー：{self.model_library.root}"
        )
        self.model_library_path_label.setStyleSheet("color:#666666;")
        self.model_library_path_label.setWordWrap(True)
        box.add(self.model_library_path_label)

        threshold_row = QHBoxLayout()
        threshold_row.addWidget(QLabel("判定閾値"))
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.001, 0.999)
        self.threshold_spin.setDecimals(3)
        self.threshold_spin.setSingleStep(0.005)
        self.threshold_spin.setValue(0.500)
        threshold_row.addWidget(self.threshold_spin)

        self.btn_model_threshold = QPushButton("モデル保存値に戻す")
        self.btn_model_threshold.clicked.connect(
            lambda: self.threshold_spin.setValue(self.model_threshold)
        )
        threshold_row.addWidget(self.btn_model_threshold)

        threshold_row.addSpacing(14)
        threshold_row.addWidget(QLabel("GRAY判定幅 ±"))
        self.gray_margin_spin = QDoubleSpinBox()
        self.gray_margin_spin.setRange(0.000, 0.300)
        self.gray_margin_spin.setDecimals(3)
        self.gray_margin_spin.setSingleStep(0.01)
        self.gray_margin_spin.setValue(
            float(self.store.ui.get("convnext_gray_margin", 0.03))
        )
        threshold_row.addWidget(self.gray_margin_spin)

        self.model_meta_label = QLabel("モデル未読み込み")
        self.model_meta_label.setStyleSheet("color:#666666;")
        threshold_row.addWidget(self.model_meta_label, 1)
        box.add(threshold_row)

        return box

    def _build_left_panel(self) -> QWidget:
        holder = QWidget()
        holder.setMaximumWidth(520)
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        filter_row = QHBoxLayout()
        filter_label = QLabel()
        self.bind(filter_label.setText, "表示")
        filter_row.addWidget(filter_label)

        self.filter_combo = QComboBox()
        for text in ("すべて",) + S.CATEGORIES:
            self.filter_combo.addItem(self.tr(text))
        self.filter_combo.currentIndexChanged.connect(lambda _i: self.populate())
        filter_row.addWidget(self.filter_combo)
        filter_row.addStretch(1)
        layout.addLayout(filter_row)

        self.table_model = SimpleTableModel(
            [self.tr("No."), "Timestamp", self.tr("分類"), self.tr("AI"), self.tr("枚数")],
            row_color=self._row_color)
        self.proxy = NumericSortProxyModel(self)
        self.proxy.setSourceModel(self.table_model)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setSortingEnabled(True)
        # Qt の既定は列0の降順なので、明示的に昇順にしておく
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnWidth(0, 50)
        self.table.setColumnWidth(1, 140)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.on_select())
        self._viewport_prefetch = ViewportPrefetchController(
            self.table, self.loader, self._paths_for_proxy_row, self._preview_size,
            parent=self, visible_delay_ms=300, expanded_delay_ms=500, window_multiplier=3,
            max_visible_rows=64,
        )
        layout.addWidget(self.table, 1)

        self.status_label = QLabel()
        self.bind(self.status_label.setText, "機種を登録してください")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        return holder

    def _build_right_panel(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.ai_label = QLabel()
        self.bind(self.ai_label.setText,
                  "ConvNeXtの4視点AI：4枚をまとめてOK/NG判定し、疑わしい画像を赤枠で表示します")
        self.ai_label.setWordWrap(True)
        self.ai_label.setStyleSheet("font-weight: bold; color: #1F4E78;")
        layout.addWidget(self.ai_label)

        grid_holder = QWidget()
        grid = QGridLayout(grid_holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.headers: list[QLabel] = []
        self.tiles: list[DefectImageTile] = []
        self.image_cells: list[QWidget] = []
        self._base_header_texts = ["画像1", "画像2", "画像3", "画像4"]
        for i in range(4):
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(2)

            header = QLabel(f"{self.tr('画像')}{i + 1}")
            header.setStyleSheet("background: #eeeeee; padding: 3px 6px; font-weight: bold;")
            cell_layout.addWidget(header)
            self.headers.append(header)

            tile = DefectImageTile(self.tr("Sampleを選択してください"))
            tile.setMinimumSize(220, 150)
            cell_layout.addWidget(tile, 1)
            self.tiles.append(tile)

            self.image_cells.append(cell)
            grid.addWidget(cell, i // 2, i % 2)
            grid.setRowStretch(i // 2, 1)
            grid.setColumnStretch(i % 2, 1)
        layout.addWidget(grid_holder, 1)
        return holder

    def _build_action_box(self) -> SectionBox:
        box = SectionBox("人工判定・ConvNeXt検査")
        self.bind(box.setTitle, "人工判定・ConvNeXt検査")

        judge_row = QHBoxLayout()
        for key, label in (("OK", "1: OK"), ("NG", "2: NG"),
                           ("GRAY", "3: GRAY"), ("未分類", "4: 未分類へ戻す")):
            button = QPushButton(label)
            button.clicked.connect(lambda _c=False, k=key: self.classify(k))
            judge_row.addWidget(button)

        judge_row.addSpacing(16)
        self.check_auto_next = QCheckBox("判定したら次へ")
        self.check_auto_next.setChecked(bool(self.store.ui.get("auto_next", True)))
        judge_row.addWidget(self.check_auto_next)

        self.check_skip_error = QCheckBox("読めない画像は飛ばす")
        self.check_skip_error.setChecked(bool(self.store.ui.get("auto_skip_error", False)))
        judge_row.addWidget(self.check_skip_error)

        judge_row.addStretch(1)
        box.add(judge_row)

        ai_row = QHBoxLayout()
        self.btn_predict_current = QPushButton("現在SampleをAI判定")
        self.btn_predict_current.clicked.connect(self.predict_current)
        ai_row.addWidget(self.btn_predict_current)

        self.btn_batch_ai = QPushButton("未分類をAI一括検査")
        self.btn_batch_ai.clicked.connect(self.ai_anomaly_all)
        ai_row.addWidget(self.btn_batch_ai)

        ai_row.addSpacing(14)
        ai_row.addWidget(QLabel("判定条件：画像1～4がすべてOKならグループOK、1枚でもNGならグループNGです。"))
        ai_row.addStretch(1)
        box.add(ai_row)

        progress_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        progress_row.addWidget(self.progress, 1)
        self.progress_label = QLabel("0 / 0  (0.0%)")
        progress_row.addWidget(self.progress_label)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_task)
        progress_row.addWidget(self.btn_stop)
        box.add(progress_row)
        return box

    def _install_shortcuts(self) -> None:
        for key, category in (("1", "OK"), ("2", "NG"), ("3", "GRAY"), ("4", "未分類")):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(lambda c=category: self.classify(c))
        for key in ("Down", "Space"):
            QShortcut(QKeySequence(key), self).activated.connect(lambda: self.move_selection(1))
        QShortcut(QKeySequence("Up"), self).activated.connect(lambda: self.move_selection(-1))

    # ==================================================================
    # 機種
    # ==================================================================
    def _restore_active_machine(self) -> None:
        active = self.store.ui.get("active", "")
        active_side = self.store.normalize_side(
            self.store.ui.get("active_side", "A")
        )

        if active in self.store.machine_names:
            self.machine_combo.blockSignals(True)
            self.machine_combo.setCurrentText(active)
            self.machine_combo.blockSignals(False)

            idx = self.side_combo.findData(active_side)
            if idx >= 0:
                self.side_combo.setCurrentIndex(idx)

            # 启动时恢复上次真正LOAD IN的机种/侧别。
            self._load_machine_side(active, active_side)
        else:
            idx = self.side_combo.findData(active_side)
            if idx >= 0:
                self.side_combo.setCurrentIndex(idx)
            self.refresh_shared_models()

    def load_selected_machine(self) -> None:
        """用户从既有机种列表选择后，点一次 LOAD IN 才真正载入。"""
        name = self.machine_combo.currentText().strip()
        side = str(self.side_combo.currentData() or "A")
        if not name:
            warn(self, "機種の読み込み", "機種一覧から既存の機種を選択してください。")
            return
        self._load_machine_side(name, side)

    def register_machine(self) -> None:
        name, ok = QInputDialog.getText(
            self, self.tr("新規機種登録"), self.tr("機種名：")
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        if name not in self.store.machine_names:
            self.store.machine_names.append(name)
            self.store.machine_names.sort()

        self.machine_combo.blockSignals(True)
        self.machine_combo.clear()
        self.machine_combo.addItems(self.store.machine_names)
        self.machine_combo.setCurrentText(name)
        self.machine_combo.blockSignals(False)

        # 新登录机种使用当前A/B选择，并直接LOAD IN。
        side = str(self.side_combo.currentData() or "A")
        self._load_machine_side(name, side)

    def _on_machine_changed(self, name: str) -> None:
        # 兼容旧代码：真正切换统一走 _load_machine_side。
        side = str(self.side_combo.currentData() or "A")
        self._load_machine_side(name, side)

    def _load_machine_side(self, name: str, side: str) -> None:
        self.store.machine = name.strip()
        self.store.side = self.store.normalize_side(side)
        self.machine_loaded_label.setText(
            f"読み込み済み：{self.store.machine} {self.store.side}側"
        )
        self.machine_loaded_label.setStyleSheet(
            "color:#548235; font-weight:bold;"
        )
        self.root_dir = self.store.folder_for(self.store.machine, self.store.side)
        self.folder_label.setText(self.root_dir or self.tr("未選択"))
        self.samples = []
        self.current_index = -1
        self.populate()
        self._refresh_model_list()
        self.store.save_settings(self.root_dir)
        if self.root_dir and os.path.isdir(self.root_dir):
            self.load_images()
        self.refresh_shared_models()
        self._load_bound_model_for_machine()

    def backup_registry(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("機種設定バックアップ"), "machine_registry_backup.json", "JSON (*.json)")
        if not path:
            return
        try:
            self.store.backup_registry(path)
        except Exception as exc:
            error(self, "機種設定バックアップ", str(exc))
            return
        info(self, "機種設定バックアップ", self.tr("保存しました。") + f"\n{path}")

    def restore_registry(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("機種設定バックアップを復元"), "", "JSON (*.json)")
        if not path:
            return
        try:
            self.store.restore_registry(path)
        except Exception as exc:
            error(self, "機種設定復元", str(exc))
            return
        self.machine_combo.blockSignals(True)
        self.machine_combo.clear()
        self.machine_combo.addItems(self.store.machine_names)
        self.machine_combo.blockSignals(False)
        info(self, "機種設定復元", self.tr("機種一覧とフォルダ設定を復元しました。"))

    # ==================================================================
    # モデル
    # ==================================================================
    # ==================================================================
    # 共享ConvNeXt模型库 / 机种绑定
    # ==================================================================
    def _refresh_model_list(self, selected_model: str = "") -> None:
        """兼容旧版模型列表刷新调用，实际转到共享ConvNeXt模型库。"""
        self.refresh_shared_models()
        if selected_model and hasattr(self, "shared_model_combo"):
            index = self.shared_model_combo.findText(str(selected_model))
            if index >= 0:
                self.shared_model_combo.setCurrentIndex(index)

    def choose_model_library_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "共有モデルフォルダーを選択",
            str(self.model_library.root),
        )
        if not folder:
            return
        try:
            self.model_library.set_root(folder)
            if hasattr(self, "model_library_path_label"):
                self.model_library_path_label.setText(
                    f"モデルフォルダー：{self.model_library.root}"
                )
            self.refresh_shared_models()
        except Exception as exc:
            warn(self, "モデルフォルダー", f"このフォルダーを使用できません：\n{exc}")

    def choose_convnext_model_file(self) -> None:
        """直接选择训练输出的 .pt/.pth 模型，并切换到它所在的模型目录。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "ConvNeXtモデルを選択",
            str(self.model_library.root),
            "PyTorchモデル (*.pt *.pth);;すべてのファイル (*.*)",
        )
        if not path:
            return
        p = Path(path)
        try:
            # 标准结构：models/<模型名>/<权重文件>
            model_dir = p.parent
            library_root = model_dir.parent
            self.model_library.set_root(library_root)
            if hasattr(self, "model_library_path_label"):
                self.model_library_path_label.setText(
                    f"モデルフォルダー：{self.model_library.root}"
                )
            self.refresh_shared_models()
            model_name = model_dir.name
            idx = self.shared_model_combo.findText(model_name)
            if idx >= 0:
                self.shared_model_combo.setCurrentIndex(idx)
            self.convnext_model_path = str(p)
            self.model_meta_label.setText(f"選択済み：{p.name}")
            self.ai_label.setText(f"ConvNeXtモデルを読み込み中：{model_name} / {p.name}")
            self.convnext.load_async(str(p))
        except Exception as exc:
            warn(self, "モデル選択", f"モデルを読み込めませんでした：\n{exc}")

    def refresh_shared_models(self) -> None:
        if not hasattr(self, "shared_model_combo"):
            return
        current = self.shared_model_combo.currentText()
        bound = self.store.bound_convnext_model(
            self.store.machine, self.store.side
        )
        names = self.model_library.list_models()

        self.shared_model_combo.blockSignals(True)
        self.shared_model_combo.clear()
        self.shared_model_combo.addItems(names)
        target = bound if bound in names else (current if current in names else "")
        if target:
            self.shared_model_combo.setCurrentText(target)
        self.shared_model_combo.blockSignals(False)

        self.bound_model_label.setText(
            f"現在の割り当て：{self.store.machine} {self.store.side}側 → {bound}"
            if bound else f"現在の割り当て：{self.store.machine} {self.store.side}側 → なし"
        )

    def _shared_model_selected(self, model_name: str) -> None:
        if not model_name:
            return
        info_data = self.model_library.read_info(model_name)
        self.model_meta_label.setText(self.model_library.summary_text(model_name))

    def bind_selected_model(self) -> None:
        machine = self.store.machine
        model_name = self.shared_model_combo.currentText().strip()
        if not machine:
            warn(self, "モデルの割り当て", "先に機種を選択してください。")
            return
        if not model_name:
            warn(self, "モデルの割り当て", "共有モデルフォルダーに割り当て可能なモデルがありません。")
            return

        self.store.bind_convnext_model(
            model_name, machine, self.store.side, self.root_dir
        )
        self.bound_model_label.setText(
            f"現在の割り当て：{machine} {self.store.side}側 → {model_name}"
        )
        self._load_shared_model(model_name)
        info(self, "モデルの割り当て", f"{machine} {self.store.side}側 → {model_name}")

    def _load_bound_model_for_machine(self) -> None:
        model_name = self.store.bound_convnext_model(
            self.store.machine, self.store.side
        )
        self.bound_model_label.setText(
            f"現在の機種に割り当て済み：{model_name}" if model_name else "現在の機種に割り当て済み：なし"
        )
        if model_name and self.model_library.exists(model_name):
            if hasattr(self, "shared_model_combo"):
                self.shared_model_combo.setCurrentText(model_name)
            self._load_shared_model(model_name)
        else:
            self.ai_label.setText("現在の機種にConvNeXtモデルが割り当てられていません。")

    def _load_shared_model(self, model_name: str) -> None:
        path = self.model_library.model_path(model_name)
        if not path.is_file():
            self.ai_label.setText(f"モデルファイルが見つかりません：{path}")
            return
        self.convnext_model_path = str(path)
        self.ai_label.setText(f"ConvNeXtモデルを読み込み中：{model_name}")
        self.model_meta_label.setText(self.model_library.summary_text(model_name))
        self.convnext.load_async(str(path))

    def _load_model(self) -> None:
        self.refresh_shared_models()
        self._load_bound_model_for_machine()

    def open_training_workbench(self) -> None:
        # 延迟import，主程序启动时不加载训练GUI和torch。
        from .training_workbench import TrainingWindow

        default_data = self.root_dir or self.store.machine_folders.get(self.store.machine, "")
        self._training_window = TrainingWindow(
            parent=self,
            default_data=default_data,
            default_machine=(
                f"{self.store.machine}_{self.store.side}"
                if self.store.machine else ""
            ),
        )
        self._training_window.model_ready.connect(self._on_trained_model_ready)
        self._training_window.show()
        self._training_window.raise_()
        self._training_window.activateWindow()

    def _on_trained_model_ready(self, model_name: str) -> None:
        self.refresh_shared_models()
        if model_name:
            self.shared_model_combo.setCurrentText(model_name)
        # 训练完成不强行改机种绑定，用户点击“绑定到当前机种”后才应用。
        self.ai_label.setText(
            f"新しいモデル {model_name} の学習が完了しました。確認後、「現在の機種に割り当て」をクリックしてください。"
        )

    def _current_model_name(self) -> str:
        return (
            self.store.bound_convnext_model(self.store.machine, self.store.side)
            or self.shared_model_combo.currentText().strip()
        )

    def _on_model_changed(self, _name: str = "") -> None:
        pass

    def choose_convnext_model(self) -> None:
        # 兼容旧调用：现在统一通过共享模型库选择。
        self.refresh_shared_models()

    def load_default_convnext_model(self) -> None:
        self._load_bound_model_for_machine()

    def _on_convnext_loaded(self, path: str, threshold: float, device: str, meta) -> None:
        self.convnext_model_path = path
        self.model_threshold = float(threshold)
        self.threshold_spin.setValue(self.model_threshold)
        model_name = Path(path).parent.name
        self.model_meta_label.setText(
            f"{model_name} | {device} | {meta.get('architecture','')} | "
            f"{meta.get('image_h','?')}×{meta.get('image_w','?')} | "
            f"{meta.get('stage','')} E{meta.get('epoch','')}"
        )
        self.ai_label.setText(
            f"ConvNeXtモデルを読み込みました：{model_name} | threshold={threshold:.3f} | {device}"
        )
        self.predict_current()

    def _on_convnext_failed(self, message: str) -> None:
        self.ai_label.setText("ConvNeXtモデルの読み込みに失敗しました：" + message)
        self.model_meta_label.setText("load failed")

    # 旧joblib保存APIは、既存の外部呼び出し互換のため残すが主判定では使用しない。
    def _save_model(self, name: str = "") -> None:
        return

    def save_model_as(self) -> None:
        info(self, "ConvNeXt", "モデルの学習と保存は、専用のConvNeXt学習ツールで行ってください。")

    def delete_selected_model(self) -> None:
        warn(self, "ConvNeXt", "この画面から.ptモデルは削除しません。")

    def backup_models(self) -> None:
        if not self.store.machine:
            warn(self, "モデルバックアップ", self.tr("先に機種を選択してください。"))
            return
        default = (f"{safe_name(self.store.machine)}_ImageAI_models_"
                   f"{time.strftime('%Y%m%d_%H%M%S')}.zip")
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("モデル一式バックアップ"), default, "ZIP (*.zip)")
        if not path:
            return
        try:
            self.store.save_settings(self.root_dir)
            with busy_cursor():
                self.store.backup_models(path, self._current_model_name())
        except Exception as exc:
            error(self, "モデルバックアップ", str(exc))
            return
        self.store.append_history("モデルバックアップ", model=self._current_model_name(),
                                  version=self.version, result="成功", detail=path)
        info(self, "モデルバックアップ",
             self.tr("モデル・学習データ・学習記録を保存しました。") + f"\n{path}")

    def restore_models(self) -> None:
        if not self.store.machine:
            warn(self, "モデル復元", self.tr("先に復元先の機種を選択してください。"))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("モデル一式バックアップを復元"), "", "ZIP (*.zip)")
        if not path:
            return
        try:
            manifest = self.store.peek_backup(path)
        except Exception as exc:
            error(self, "モデル復元", str(exc))
            return

        source_machine = str(manifest.get("machine", "")).strip()
        if source_machine and source_machine != self.store.machine:
            if not ask_yes_no(self, "モデル復元",
                              self.tr("バックアップの機種と現在の機種が違います。復元しますか？")
                              + f"\n{source_machine} → {self.store.machine}"):
                return
        try:
            with busy_cursor():
                manifest = self.store.restore_models(path)
        except Exception as exc:
            error(self, "モデル復元", str(exc))
            return

        self._refresh_model_list(manifest.get("selected_model", ""))
        self.store.load_history()
        self._load_model()
        self.store.append_history("モデル復元", model=self._current_model_name(),
                                  version=self.version, result="成功", detail=path)
        info(self, "モデル復元", self.tr("モデル・学習データ・学習記録を復元しました。"))

    def show_learning_history(self) -> None:
        self.store.load_history()
        dialog = _HistoryDialog(self.store, self)
        dialog.exec()

    # ==================================================================
    # 区域
    # ==================================================================
    def _regions(self) -> list[dict]:
        return self.store.regions_for()

    def _update_region_status(self) -> None:
        regions = self._regions()
        if not regions:
            self.region_status.setText(self.tr("座標系：未設定（探針全体の自動検出）"))
            return
        origin, direction = R.coordinate_locators(regions)
        count = len(R.inspection_regions(regions))
        self.region_status.setText(
            f"{self.tr('座標系')}：A{self.tr('原点')} "
            f"{self.tr('OK') if origin else self.tr('未設定')} / "
            f"B{self.tr('方向')} {self.tr('OK') if direction else self.tr('未設定')} / "
            f"{self.tr('検出区域')} {count}")

    def _editor_image_path(self) -> str:
        """区域編集の下敷きに使う画像を1枚選ぶ（今選んでいるSample優先）。"""
        if 0 <= self.current_index < len(self.samples):
            for no in range(1, 5):
                path = self.samples[self.current_index]["images"].get(no, "")
                if path and os.path.isfile(path):
                    return path
        for sample in self.samples:
            for path in sample.get("images", {}).values():
                if path and os.path.isfile(path):
                    return path
        return ""

    def open_region_editor(self) -> None:
        if not self.store.machine:
            warn(self, "特徴区域の管理", self.tr("先に機種を選んでください。"))
            return
        path = self._editor_image_path()
        if not path:
            warn(self, "特徴区域の管理", self.tr("先に画像を読み込んでSampleを選んでください。"))
            return
        if not lazy.ensure_pillow():
            error(self, "特徴区域の管理", self.tr("Pillowがインストールされていません。"))
            return
        try:
            with lazy.Image.open(path) as im:
                source = im.convert("RGB").copy()
        except Exception as exc:
            error(self, "特徴区域の管理", str(exc))
            return

        dialog = RegionEditorDialog(self.store.machine, source, path, self._regions(), self)
        if dialog.exec() != QDialog.Accepted:
            return

        self.store.set_regions(dialog.regions, (source.width, source.height), path)
        self.store.save_settings(self.root_dir)
        # 区域が変わると特徴の意味が変わるので、学習結果は捨てる（原版と同じ）
        self.training_db = {}
        self.memory_banks = {}
        self.version = 0
        self._update_region_status()
        info(self, "区域管理",
             self.tr("座標系を保存しました。A/Bは座標合わせ専用で、異常学習には使いません。")
             + "\n" + self.tr("先に位置合わせテストを実行してください。"))

    def clear_regions(self) -> None:
        if not self.store.machine:
            return
        if not ask_yes_no(self, "特徴区域を消す",
                          self.tr("この機種の区域設定を全部消して、探針全体の自動検出に戻しますか？")
                          + "\n" + self.tr("その後モデルを学習し直す必要があります。")):
            return
        self.store.clear_regions()
        self.training_db = {}
        self.memory_banks = {}
        self.version = 0
        self.store.save_settings(self.root_dir)
        self._update_region_status()

    # ==================================================================
    # 画像の読み込みと表示
    # ==================================================================
    def choose_folder(self) -> None:
        if not self.store.machine:
            warn(self, "画像分類", self.tr("先に機種を登録してください。"))
            return
        folder = QFileDialog.getExistingDirectory(
            self, self.tr("画像フォルダを選択"), self.root_dir or os.path.expanduser("~"))
        if not folder:
            return
        self.root_dir = folder
        self.folder_label.setText(folder)
        self.store.save_settings(self.root_dir)
        self.load_images()

    def load_images(self) -> None:
        if not self.root_dir or not os.path.isdir(self.root_dir):
            return
        # 大型画像フォルダのos.walkをGUI threadで実行しない。
        # 一覧自体は軽いので、スキャン完了後にmodelへ一括投入する。
        if self._scan_task is not None:
            self._scan_task.cancel()
        root = self.root_dir
        self.status_label.setText(self.tr("画像一覧をバックグラウンドで読み込み中..."))
        self.set_status(self.tr("画像一覧を読み込み中..."))

        def work(report, folder):
            return S.scan_samples(folder, report=report)

        task = BackgroundTask(work, root, parent=self, workload="heavy_io")
        self._scan_task = task
        task.progress.connect(lambda text: (self.status_label.setText(text), self.set_status(text)))
        task.finished_ok.connect(lambda samples, r=root, t=task: self._on_samples_loaded(r, t, samples))
        task.failed.connect(lambda message, detail, t=task: self._on_samples_load_failed(t, message, detail))
        task.start()

    def _on_samples_loaded(self, root: str, task, samples) -> None:
        if task is not self._scan_task:
            return
        self._scan_task = None
        if root != self.root_dir:
            return
        self.samples = samples or []
        self.current_index = -1
        self.populate()
        if self.table_model.rowCount():
            self.table.selectRow(0)
        self.set_status(self.tr("準備完了"))

    def _on_samples_load_failed(self, task, message: str, _detail: str) -> None:
        if task is not self._scan_task:
            return
        self._scan_task = None
        self.status_label.setText(self.tr("画像一覧の読み込みに失敗しました") + f": {message}")
        self.set_status(self.tr("読み込みに失敗しました"))

    def _row_color(self, _index, row):
        return CATEGORY_COLORS.get(row[2])

    def populate(self) -> None:
        want = self.filter_combo.currentText() if hasattr(self, "filter_combo") else ""
        rows = []
        self._row_index: list[int] = []
        for i, x in enumerate(self.samples):
            if want and want != self.tr("すべて") and self.tr(x["cat"]) != want:
                continue
            rows.append([i + 1, x["ts"], x["cat"], x.get("ai", ""), len(x["images"])])
            self._row_index.append(i)
        self.table_model.set_rows(rows)
        if hasattr(self, "_viewport_prefetch"):
            self._viewport_prefetch.warm_now()
        self.update_status()

    def update_status(self) -> None:
        c = S.sample_counts(self.samples)
        self.status_label.setText(
            f"{self.tr('総数')} {len(self.samples)} | {self.tr('未分類')} {c['未分類']} | "
            f"OK {c['OK']} | NG {c['NG']} | GRAY {c['GRAY']}")

    def _selected_indices(self) -> list[int]:
        result = []
        for proxy_index in self.table.selectionModel().selectedRows():
            source_row = self.proxy.mapToSource(proxy_index).row()
            if 0 <= source_row < len(self._row_index):
                result.append(self._row_index[source_row])
        return result

    def on_select(self) -> None:
        indices = self._selected_indices()
        if not indices:
            return
        self.current_index = indices[0]
        sample = self.samples[self.current_index]
        self._pending_tiles.clear()
        self.loader.cancel_pending()

        self._clear_ai_view_marks()
        for i in range(4):
            no = i + 1
            header_text = f"{self.tr('画像')}{no}   {sample['ts']}"
            self._base_header_texts[i] = header_text
            self.headers[i].setText(header_text)
            path = sample["images"].get(no, "")
            tile = self.tiles[i]
            if not path or not os.path.isfile(path):
                tile.set_placeholder(f"{self.tr('画像')}{no}\n{self.tr('画像なし')}")
                tile.clear_image()
                continue
            width = max(200, tile.width())
            height = max(140, tile.height())
            pixmap = self.loader.request(path, width, height)
            if pixmap is not None:
                tile.set_pixmap(pixmap)
            else:
                tile.set_placeholder(self.tr("読み込み中..."))
                tile.clear_image()
                self._pending_tiles.setdefault(path, []).append(tile)

        self._viewport_prefetch.schedule()
        self.predict_current()

    def _preview_size(self) -> tuple[int, int]:
        if getattr(self, "tiles", None):
            tile = self.tiles[0]
            return max(200, tile.width()), max(140, tile.height())
        return (420, 260)

    def _paths_for_proxy_row(self, proxy_row: int) -> list[str]:
        if not (0 <= proxy_row < self.proxy.rowCount()):
            return []
        source = self.proxy.mapToSource(self.proxy.index(proxy_row, 0))
        if not source.isValid() or not (0 <= source.row() < len(self._row_index)):
            return []
        try:
            sample = self.samples[self._row_index[source.row()]]
        except (IndexError, TypeError):
            return []
        images = sample.get("images", {}) or {}
        return [p for p in images.values() if isinstance(p, str) and p]

    def _on_image_ready(self, path: str, pixmap, _w: int, _h: int) -> None:
        for tile in self._pending_tiles.pop(path, []):
            tile.set_pixmap(pixmap)

    def move_selection(self, offset: int) -> None:
        rows = self.proxy.rowCount()
        if not rows:
            return
        current = self.table.selectionModel().selectedRows()
        pos = current[0].row() if current else 0
        self.table.selectRow(max(0, min(rows - 1, pos + offset)))

    def _select_next_after(self, positions) -> None:
        if not self.check_auto_next.isChecked() or not positions:
            return
        rows = self.proxy.rowCount()
        if not rows:
            return
        self.table.selectRow(min(max(positions) + 1, rows - 1))

    # ==================================================================
    # 判定
    # ==================================================================
    def classify(self, category: str) -> None:
        indices = self._selected_indices()
        if not indices or not self.root_dir:
            return
        positions = [i.row() for i in self.table.selectionModel().selectedRows()]

        for index in indices:
            sample = self.samples[index]
            old = S.move_sample(sample, category, self.root_dir)
            self.store.append_history(
                "人工分類", model=self._current_model_name(),
                version=0, sample=sample["ts"], label=category,
                result=f"{old} -> {category}",
                detail=f"ConvNeXt score={sample.get('ai_score','')}")

        self.populate()
        self._select_next_after(positions)

    def convert_gray(self, target: str) -> None:
        indices = [i for i, x in enumerate(self.samples) if x.get("cat") == "GRAY"]
        if not indices:
            info(self, "GRAY一括変換", self.tr("GRAYのSampleがありません。"))
            return
        if not ask_yes_no(self, "GRAY一括変換",
                          f"GRAY {len(indices)} Sample → {target}"):
            return
        items = []
        for index in indices:
            sample = self.samples[index]
            old = S.move_sample(sample, target, self.root_dir)
            self.store.append_history("一括分類", model=self._current_model_name(),
                                      version=0, sample=sample["ts"],
                                      label=target, result=f"{old} -> {target}",
                                      detail="GRAY一括変換")
            items.append((sample["ts"], dict(sample["images"]), target))
        self.populate()

    # ==================================================================
    # 特徴と学習
    # ==================================================================
    # ==================================================================
    # ConvNeXt 四视角判定
    # ==================================================================
    def initialize_ai(self) -> bool:
        if self.convnext.ready:
            return True
        warn(self, "ConvNeXt", "先に best_model.pt を選択してください。")
        return False

    def _sample_paths(self, sample: dict) -> list[str]:
        paths = []
        for no in range(1, 5):
            path = sample.get("images", {}).get(no, "")
            if not path or not os.path.isfile(path):
                raise RuntimeError(f"画像{no}がありません。")
            paths.append(path)
        return paths

    def _effective_threshold(self) -> float:
        return float(self.threshold_spin.value())

    def _gray_margin(self) -> float:
        value = float(self.gray_margin_spin.value())
        self.store.ui["convnext_gray_margin"] = value
        return value

    def _clear_ai_view_marks(self) -> None:
        for i, cell in enumerate(getattr(self, "image_cells", [])):
            cell.setStyleSheet("")
            if i < len(getattr(self, "tiles", [])):
                self.tiles[i].clear_defect_annotation()
            if i < len(getattr(self, "_base_header_texts", [])):
                self.headers[i].setText(self._base_header_texts[i])

    def _apply_ai_view_marks(self, result: dict) -> None:
        self._clear_ai_view_marks()
        view_scores = list(result.get("view_scores", [0, 0, 0, 0]))
        view_labels = list(result.get("view_labels", ["OK"] * 4))
        highlighted = set(result.get("highlighted", []))
        gray_highlighted = set(result.get("gray_highlighted", []))
        suspect_index = int(result.get("suspect_index", 0))
        localizations = list(result.get("localizations", []))
        localization_by_view = {
            int(item.get("view_index", -1)): item
            for item in localizations
            if isinstance(item, dict)
        }

        for i in range(4):
            score = float(view_scores[i]) if i < len(view_scores) else 0.0
            label = view_labels[i] if i < len(view_labels) else "OK"
            base = self._base_header_texts[i]
            suffix = f"   AI:{label}  NG Score={score:.3f}"
            loc = localization_by_view.get(i)
            if loc:
                suffix += f"   疑い箇所：{loc.get('source', 'Global')}"
            if i == suspect_index:
                suffix += "   ★最も疑わしい画像"
            self.headers[i].setText(base + suffix)

            if loc and i < len(self.tiles):
                self.tiles[i].set_defect_annotation(
                    loc.get("rect_norm"),
                    f"AI疑似 {max(0.0, min(1.0, score))*100:.0f}%",
                    primary=(i == suspect_index),
                )

            if i in highlighted:
                width = 7 if i == suspect_index else 5
                self.image_cells[i].setStyleSheet(
                    "QWidget {"
                    f"border:{width}px solid #E60000;"
                    "background:#FFF0F0;"
                    "}"
                )
            elif i in gray_highlighted:
                self.image_cells[i].setStyleSheet(
                    "QWidget {"
                    "border:5px solid #FFB000;"
                    "background:#FFF8E8;"
                    "}"
                )
            else:
                self.image_cells[i].setStyleSheet("")

    def predict_current(self) -> None:
        if self.current_index < 0 or self._busy:
            return
        if not self.convnext.ready:
            self.ai_label.setText("ConvNeXtモデルが読み込まれていません。best_model.ptを選択してください。")
            return

        index = self.current_index
        try:
            paths = self._sample_paths(self.samples[index])
        except Exception as exc:
            self._prediction_skipped(index, str(exc))
            return

        threshold = self._effective_threshold()
        margin = self._gray_margin()

        def work(_report, pths):
            return self.convnext.predict(
                pths,
                threshold=threshold,
                gray_margin=margin,
                explain_views=True,
                localize_defects=True,
            )

        task = BackgroundTask(work, paths, parent=self)
        task.finished_ok.connect(lambda payload, i=index: self._show_prediction(i, payload))
        task.failed.connect(lambda message, _d, i=index: self._prediction_skipped(i, message))
        task.start()

    def _show_prediction(self, index: int, payload) -> None:
        if not (0 <= index < len(self.samples)):
            return

        group_score = float(payload.get("score", 0))
        label = payload.get("label", "")
        threshold = float(payload.get("threshold", self._effective_threshold()))
        view_scores = list(payload.get("view_scores", [0, 0, 0, 0]))
        view_labels = list(payload.get("view_labels", ["OK"] * 4))
        suspect_idx = int(payload.get("suspect_index", 0))
        suspect_score = float(view_scores[suspect_idx]) if view_scores else 0.0

        text = f"{label} | 疑い画像{suspect_idx+1}:{suspect_score:.3f}"
        self.samples[index]["ai"] = text
        self.samples[index]["ai_score"] = group_score
        self.samples[index]["ai_label"] = label
        self.samples[index]["ai_payload"] = payload
        self._update_ai_cell(index, text)

        if self.current_index == index:
            self._apply_ai_view_marks(payload)
            per_view = " / ".join(
                f"画像{i+1} {view_labels[i]}:{view_scores[i]:.3f}"
                for i in range(min(4, len(view_scores)))
            )
            locs = list(payload.get("localizations", []))
            top_loc = next(
                (x for x in locs if int(x.get("view_index", -1)) == suspect_idx),
                None,
            )
            where = f" / {top_loc.get('source')}" if top_loc else ""
            self.ai_label.setText(
                f"AI判定：{label} | 判定条件：4枚すべてOKならグループOK、1枚でもNGならグループNG | "
                f"最も疑わしい画像={suspect_idx+1}{where}（{suspect_score:.3f}） | "
                f"全体スコア={group_score:.3f} / 閾値={threshold:.3f} | "
                f"赤丸=AIの疑い箇所 | {per_view}"
            )

    def _prediction_skipped(self, index: int, message: str) -> None:
        text = self.tr("読込不可")
        if 0 <= index < len(self.samples):
            self.samples[index]["ai"] = text
        self.ai_label.setText(f"AI: {text} ({message})")
        self._update_ai_cell(index, text)
        if self.check_skip_error.isChecked() and self.current_index == index:
            self.move_selection(1)

    def _update_ai_cell(self, index: int, text: str) -> None:
        try:
            row = self._row_index.index(index)
        except ValueError:
            return
        values = list(self.table_model.row_at(row))
        if len(values) > 3:
            values[3] = text
            self.table_model.update_row(row, values)

    def ai_anomaly_all(self) -> None:
        if not self.initialize_ai():
            return
        targets = [i for i, x in enumerate(self.samples) if x.get("cat") == "未分類"]
        if not targets:
            info(self, "AI一括検査", self.tr("未分類のSampleはありません。"))
            return
        if not ask_yes_no(
            self, "ConvNeXt一括検査",
            f"未分類 {len(targets)} Sample\\nこの段階では画像を移動しません。"
        ):
            return

        samples = self.samples
        threshold = self._effective_threshold()
        margin = self._gray_margin()
        runtime = self.convnext

        def work(report, indices):
            results, skipped = [], []
            total = len(indices)
            for done, index in enumerate(indices, 1):
                if report.cancelled:
                    break
                sample = samples[index]
                report(f"{done} / {total}  {sample['ts']}")
                try:
                    paths = self._sample_paths(sample)
                    payload = runtime.predict(
                        paths, threshold=threshold, gray_margin=margin,
                        explain_views=True)
                    results.append((index, payload["label"], payload))
                except Exception as exc:
                    skipped.append((sample["ts"], str(exc)))
            return results, skipped

        self._start_task(
            work, targets, done=self._show_anomaly_preview,
            label=self.tr("ConvNeXt検査中..."))

    def _show_anomaly_preview(self, payload) -> None:
        results, skipped = payload
        rows = []
        for index, label, detail in results:
            group_score = float(detail.get("score", 0))
            thr = float(detail.get("threshold", 0))
            view_scores = list(detail.get("view_scores", [0, 0, 0, 0]))
            view_labels = list(detail.get("view_labels", ["OK"] * 4))
            suspect_idx = int(detail.get("suspect_index", 0))
            current = self.samples[index].get("cat", "")

            rows.append([
                index + 1,
                self.samples[index]["ts"],
                current,
                label,
                f"{group_score:.4f}",
                f"{thr:.3f}",
                f"画像{suspect_idx+1}",
                f"{view_labels[0]}:{view_scores[0]:.3f}",
                f"{view_labels[1]}:{view_scores[1]:.3f}",
                f"{view_labels[2]}:{view_scores[2]:.3f}",
                f"{view_labels[3]}:{view_scores[3]:.3f}",
            ])

        headers = [
            self.tr("No."), "タイムスタンプ", "現在の分類", "グループAI判定",
            "グループスコア", "閾値", "最も疑わしい画像",
            "画像1", "画像2", "画像3", "画像4"
        ]
        counts = Counter(r[1] for r in results)
        summary = (
            f"判定条件：画像1～4がすべてOKならグループOK、1枚でもNGならグループNGです。"
            f" | 対象 {len(results)} | OK {counts['OK']} | GRAY {counts['GRAY']} | "
            f"NG {counts['NG']} | スキップ {len(skipped)}"
        )

        dialog = _ResultDialog(
            "ConvNeXt一括検査プレビュー", summary, headers, rows,
            judge_column=3, parent=self)
        dialog.add_apply(
            "AI結果を適用して画像を移動",
            lambda: self._apply_results(results, skipped, "ConvNeXt一括検査"))
        dialog.exec()

    def _apply_results(self, results, skipped, event: str) -> None:
        counts = Counter()
        for index, overall, detail in results:
            try:
                S.move_sample(self.samples[index], overall, self.root_dir)
                score = float(detail.get("score", 0)) if isinstance(detail, dict) else 0
                self.samples[index]["ai"] = f"{overall} {score:.3f}"
                counts[overall] += 1
            except Exception as exc:
                skipped.append((self.samples[index]["ts"], str(exc)))

        self.populate()
        self.store.append_history(
            event, model=self._current_model_name(), version=0,
            count=len(results), result="適用",
            detail=(
                f"OK {counts['OK']} / GRAY {counts['GRAY']} / "
                f"NG {counts['NG']} / スキップ {len(skipped)}"
            ))
        info(
            self, event,
            f"OK {counts['OK']} / GRAY {counts['GRAY']} / "
            f"NG {counts['NG']} / スキップ {len(skipped)}"
        )

    # -- 定位テスト --------------------------------------------------------
    def test_coordinate_system(self) -> None:
        regions = self._regions()
        if not R.inspection_regions(regions) or any(
                x is None for x in R.coordinate_locators(regions)):
            warn(self, "位置合わせテスト",
                 self.tr("先にA原点・B方向・検出区域を1つ以上設定してください。"))
            return
        candidates = []
        for sample in self.samples:
            for no, path in sample.get("images", {}).items():
                if path and os.path.isfile(path):
                    candidates.append((sample["ts"], no, path))
        if not candidates:
            warn(self, "位置合わせテスト", self.tr("テストできる画像がありません。"))
            return

        # 全部やると重いので、80枚を等間隔で抜き出す（原版と同じ）
        limit = min(80, len(candidates))
        step = max(1, len(candidates) // limit)
        targets = candidates[::step][:limit]

        def work(report, items):
            lazy.ensure_pillow()
            results = []
            total = len(items)
            for done, (ts, no, path) in enumerate(items, 1):
                if report.cancelled:
                    break
                report(f"{done} / {total}  {ts}")
                try:
                    with lazy.Image.open(path) as im:
                        coord = R.build_coordinate_system(im.convert("RGB"), regions)
                    results.append((ts, no, "OK", coord["quality"],
                                    coord["angle_deg"], coord["scale"], ""))
                except Exception as exc:
                    results.append((ts, no, "FAIL", 0, 0, 0, str(exc)))
            return results

        self._start_task(work, targets, done=self._show_coordinate_test,
                         label=self.tr("位置合わせテスト中..."))

    def _show_coordinate_test(self, results) -> None:
        ok = [r for r in results if r[2] == "OK"]
        rate = len(ok) / len(results) * 100 if results else 0
        lazy.ensure_numpy()
        avg_quality = (float(lazy.np.mean([r[3] for r in ok])) * 100) if ok else 0.0
        max_angle = max((abs(r[4]) for r in ok), default=0)
        scales = [r[5] for r in ok]

        summary = (f"{self.tr('テスト')} {len(results)} | {self.tr('成功')} {len(ok)} | "
                   f"{self.tr('失敗')} {len(results) - len(ok)} | "
                   f"{self.tr('成功率')} {rate:.1f}% | "
                   f"{self.tr('平均品質')} {avg_quality:.1f}% | "
                   f"{self.tr('最大角度')} {max_angle:.2f}°")
        if scales:
            summary += (f"\n{self.tr('拡縮の幅')} {min(scales):.4f} 〜 {max(scales):.4f}。"
                        + self.tr("成功率98%以上になってから検出テンプレートを作るのが安全です。"))

        headers = ["Timestamp", self.tr("画像"), self.tr("結果"), self.tr("品質"),
                   self.tr("角度"), self.tr("拡縮"), self.tr("説明")]
        rows = [[ts, no, result, f"{q * 100:.1f}%", f"{a:.2f}°", f"{scale:.4f}", detail]
                for ts, no, result, q, a, scale, detail in results]
        _ResultDialog(self.tr("座標系の一括位置合わせテスト"), summary, headers, rows,
                      judge_column=2, parent=self).exec()

    # -- 差分テンプレート庫 -------------------------------------------------
    def build_difference_library(self) -> None:
        regions = self._regions()
        if any(x is None for x in R.coordinate_locators(regions)) or \
                not R.inspection_regions(regions):
            warn(self, "差分テンプレート庫",
                 self.tr("先にA/B座標系と検出区域を設定してください。"))
            return
        targets = [x for x in self.samples if x.get("cat") == "OK"]
        if len(targets) < 5:
            warn(self, "差分テンプレート庫",
                 self.tr("人工OKのSampleが5組以上必要です（20組以上を推奨）。"))
            return

        machine = self.store.machine

        def work(report, items):
            lazy.ensure_pillow()
            library = {"version": 1, "machine": machine, "regions": {},
                       "created": time.strftime("%Y-%m-%d %H:%M:%S")}
            skipped = []
            total = len(items)
            for done, sample in enumerate(items, 1):
                if report.cancelled:
                    break
                report(f"{done} / {total}  {sample['ts']}")
                for slot, path in sample.get("images", {}).items():
                    try:
                        with lazy.Image.open(path) as im:
                            rgb = im.convert("RGB")
                            templates = D.build_library_entry(rgb, regions)
                        for ri, png in templates.items():
                            key = (int(slot), int(ri))
                            entry = library["regions"].setdefault(key, {
                                "name": regions[ri].get("name", f"区域{ri + 1}"),
                                "algorithm": regions[ri].get("algorithm", "template"),
                                "config": dict(regions[ri]),
                                "templates": [],
                            })
                            entry["templates"].append(png)
                    except Exception as exc:
                        skipped.append((sample["ts"], slot, str(exc)))
            for entry in library["regions"].values():
                entry["templates"] = D.cap_templates(entry["templates"])
            return library, skipped

        self._start_task(work, targets, done=self._difference_library_done,
                         label=self.tr("差分テンプレート庫を構築中..."))

    def _difference_library_done(self, payload) -> None:
        library, skipped = payload
        try:
            self.store.save_difference_library(library)
        except Exception as exc:
            error(self, "差分テンプレート庫", str(exc))
            return
        count = sum(len(x["templates"]) for x in library["regions"].values())
        self.ai_label.setText(
            f"{self.tr('差分テンプレート庫 完成')}：{len(library['regions'])}"
            f"{self.tr('箇所')} / {count}{self.tr('枚')}")
        self.store.append_history("差分テンプレート庫構築", model=self._current_model_name(),
                                  version=self.version, count=count, result="成功",
                                  detail=f"区域 {len(library['regions'])} / スキップ {len(skipped)}")
        info(self, "差分テンプレート庫",
             f"{self.tr('区域')}: {len(library['regions'])}\n"
             f"{self.tr('テンプレート総数')}: {count}\n"
             f"{self.tr('スキップ')}: {len(skipped)}")

    def run_difference_preview(self) -> None:
        try:
            library = self.store.load_difference_library()
        except Exception as exc:
            warn(self, "差分検出", str(exc))
            return
        targets = [i for i, x in enumerate(self.samples) if x.get("cat") == "未分類"]
        if not targets:
            info(self, "差分検出", self.tr("未分類のSampleはありません。"))
            return

        regions = self._regions()
        inspectors = R.inspection_regions(regions)
        samples = self.samples

        def work(report, indices):
            lazy.ensure_pillow()
            results, skipped = [], []
            total = len(indices)
            for done, index in enumerate(indices, 1):
                if report.cancelled:
                    break
                sample = samples[index]
                report(f"{done} / {total}  {sample['ts']}")
                overall = "OK"
                images = []
                try:
                    for slot, path in sample.get("images", {}).items():
                        with lazy.Image.open(path) as im:
                            rgb = im.convert("RGB")
                            coord = R.build_coordinate_system(rgb, regions)
                            aligned = R.align_to_reference(rgb, coord)
                        image_label = "OK"
                        region_results = []
                        for ri, r in inspectors:
                            if not r.get("enabled", True):
                                continue
                            entry = library.get("regions", {}).get((int(slot), int(ri)))
                            if not entry:
                                label, area = "GRAY", 0
                            else:
                                label, area, _diff, _comps, _crop = \
                                    D.inspect_difference_region(aligned, r, entry)
                            region_results.append(
                                (r.get("name", f"区域{ri + 1}"),
                                 r.get("algorithm", "template"), label, area))
                            if RANK[label] > RANK[image_label]:
                                image_label = label
                        images.append((slot, image_label, region_results))
                        overall = max((overall, image_label), key=lambda x: RANK[x])
                    results.append((index, overall, images))
                except Exception as exc:
                    skipped.append((sample["ts"], str(exc)))
            return results, skipped

        self._start_task(work, targets, done=self._show_difference_results,
                         label=self.tr("差分検出中..."))

    def _show_difference_results(self, payload) -> None:
        results, skipped = payload
        counts = Counter(r[1] for r in results)
        summary = (f"{self.tr('まだ移動していません')} | OK {counts['OK']} / "
                   f"GRAY {counts['GRAY']} / NG {counts['NG']} / "
                   f"{self.tr('スキップ')} {len(skipped)}")

        headers = [self.tr("No."), "Timestamp", self.tr("全体"),
                   self.tr("各画像・各区域の結果")]
        rows = []
        for index, overall, images in results:
            detail = " / ".join(
                f"{self.tr('画像')}{slot}:{label} " + ",".join(
                    f"{name}[{alg}]={rl}:{area}px" for name, alg, rl, area in rr)
                for slot, label, rr in images)
            rows.append([index + 1, self.samples[index]["ts"], overall, detail])

        dialog = _ResultDialog(self.tr("差分検出結果のプレビュー"), summary, headers, rows,
                               judge_column=2, parent=self)
        dialog.add_apply(self.tr("AI結果のみ保存（画像は移動しない）"),
                         lambda: self._save_difference_ai(results))
        dialog.add_apply(self.tr("結果を適用して画像を分類"),
                         lambda: self._apply_results(
                             [(i, o, d) for i, o, d in results], skipped, "差分一括検出"))
        dialog.exec()

    def _save_difference_ai(self, results) -> None:
        for index, overall, _images in results:
            self.samples[index]["ai"] = "差分:" + overall
        self.populate()

    # ==================================================================
    # バックグラウンド処理の共通部分
    # ==================================================================
    def _start_task(self, func, payload, done, label: str) -> None:
        if self._busy:
            info(self, "処理中", self.tr("ほかの処理を実行中です。"))
            return
        self._busy = True
        self.btn_stop.setEnabled(True)
        self.progress.setRange(0, 0)
        self.set_status(label)
        self.progress_label.setText(label)

        self._task = BackgroundTask(func, payload, parent=self)
        self._task.progress.connect(self._on_progress)
        self._task.finished_ok.connect(lambda result: self._task_finished(done, result))
        self._task.failed.connect(self._task_failed)
        self._task.start()

    def _on_progress(self, text: str) -> None:
        self.progress_label.setText(text)
        self.set_status(text)

    def _task_finished(self, done, result) -> None:
        self._task = None
        self._scan_task = None
        self._busy = False
        self.btn_stop.setEnabled(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        try:
            done(result)
        finally:
            self.update_status()

    def _task_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self._scan_task = None
        self._busy = False
        self.btn_stop.setEnabled(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.set_status(self.tr("失敗しました。"))
        self.log.append_line(message)
        error(self, "エラー", message)

    def stop_task(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.set_status(self.tr("停止しています..."))

    # ==================================================================
    def on_close(self) -> bool:
        if self._task is not None:
            self._task.cancel()
        self.store.ui.update({
            "auto_next": self.check_auto_next.isChecked(),
                        "auto_skip_error": self.check_skip_error.isChecked(),
        })
        try:
            self.store.save_settings(self.root_dir)
        except Exception:
            pass
        return True


# ---------------------------------------------------------------------------
# 記憶庫の構築（画面から切り離してあるので、単体でも呼べる）
# ---------------------------------------------------------------------------
def _fit_memory_banks(training_db: dict, regions: list, coreset_size: int, report=None):
    """OKデータから (画像番号, 区域) ごとの記憶庫を作る。原版 _fit と同じ。

    OKが12組未満なら記憶庫は作らない（空を返す）。
    """
    lazy.ensure_numpy()
    np = lazy.np

    ok_rows = [v for v in training_db.values() if v.get("label") == "OK"]
    if len(ok_rows) < MIN_OK_FOR_FIT:
        return {}

    inspectors = R.inspection_regions(regions) if regions else [(0, {"name": "探針全体"})]
    keys = []
    for slot in range(1, 5):
        for ri, region in inspectors:
            grids = [row["grids"][slot][ri] for row in ok_rows
                     if slot in row.get("grids", {}) and ri in row["grids"][slot]]
            if len(grids) >= MIN_OK_FOR_FIT:
                keys.append((slot, ri, region, grids))

    banks = {}
    total_keys = max(1, len(keys))
    for key_index, (slot, ri, region, grids) in enumerate(keys):
        name = region.get("name", f"区域{ri + 1}")

        def progress(done, total, ki=key_index, sn=slot, rn=name):
            if report is not None:
                fraction = (ki + (done / total if total else 1)) / total_keys
                report(f"記憶庫 {fraction * 100:.1f}%  画像{sn} / {rn}: {done} / {total}")

        bank = V.PatchMemoryBank(coreset_size=coreset_size).fit(
            grids, progress_callback=progress)
        scores = [bank.score(g)[1] for g in grids]
        ok = float(np.quantile(scores, 0.95))
        gray = float(np.quantile(scores, 0.995))
        spread = max(gray - ok, float(np.std(scores)) * 0.4, 1e-4)
        banks[(slot, ri)] = {"bank": bank, "ok_limit": ok, "gray_limit": gray,
                             "spread": spread, "n": len(grids), "region_name": name}
    return banks


def _judge_score(score: float, info_bank: dict):
    """異常スコアを OK/GRAY/NG と 0〜100 の表示値にする。原版 _judge_score と同じ。"""
    ok = info_bank["ok_limit"]
    gray = info_bank["gray_limit"]
    spread = info_bank["spread"]
    display = max(0, min(100, 50 + 25 * (score - ok) / spread))
    label = "OK" if score <= ok else ("GRAY" if score <= gray + 0.35 * spread else "NG")
    return label, display


# ---------------------------------------------------------------------------
# 結果表示のダイアログ（原版の各プレビューを1つにまとめた）
# ---------------------------------------------------------------------------
class _ResultDialog(QDialog):
    """結果の表。列見出しクリックで並べ替えできる。"""

    def __init__(self, title: str, summary: str, headers, rows,
                 judge_column: int = -1, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1180, 700)

        layout = QVBoxLayout(self)
        label = QLabel(summary)
        label.setWordWrap(True)
        label.setStyleSheet("font-weight: bold;")
        layout.addWidget(label)

        def row_color(_index, row):
            if judge_column < 0 or judge_column >= len(row):
                return None
            value = str(row[judge_column])
            return CATEGORY_COLORS.get(value) or (COLOR_MISMATCH if value == "FAIL" else None)

        self.model = SimpleTableModel(list(headers), row_color=row_color)
        self.model.set_rows(rows)
        proxy = NumericSortProxyModel(self)
        proxy.setSourceModel(self.model)

        self.table = QTableView()
        self.table.setModel(proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table, 1)

        self.button_row = QHBoxLayout()
        layout.addLayout(self.button_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        self.button_row.addStretch(1)
        self.button_row.addWidget(buttons)

    def add_apply(self, text: str, callback) -> None:
        button = QPushButton(text)
        button.clicked.connect(lambda: (callback(), self.accept()))
        self.button_row.insertWidget(self.button_row.count() - 2, button)


class _HistoryDialog(QDialog):
    """学習記録。CSVへ出せる。"""

    COLUMNS = ("time", "event", "model", "version", "sample", "label",
               "count", "result", "detail")
    HEADERS = ("日時", "種類", "モデル", "Ver.", "Sample", "分類", "件数", "結果", "内容")

    def __init__(self, store: AiStore, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(f"学習記録 - {store.machine or '未選択'}")
        self.resize(1100, 660)

        layout = QVBoxLayout(self)
        counts = Counter(x.get("event", "") for x in store.learning_history)
        layout.addWidget(QLabel(
            f"記録 {len(store.learning_history)}件 | 学習完了 {counts['学習完了']} | "
            f"人工分類 {counts['人工分類']} | モデル選択 {counts['モデル選択']}"))

        self.model = SimpleTableModel(list(self.HEADERS))
        self.model.set_rows([[rec.get(c, "") for c in self.COLUMNS]
                             for rec in reversed(store.learning_history)])
        proxy = NumericSortProxyModel(self)
        proxy.setSourceModel(self.model)

        table = QTableView()
        table.setModel(proxy)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSortingEnabled(True)
        table.verticalHeader().setVisible(False)
        table.resizeColumnsToContents()
        layout.addWidget(table, 1)

        row = QHBoxLayout()
        export = QPushButton("CSVへ出力")
        export.clicked.connect(self._export)
        row.addWidget(export)

        clear = QPushButton("記録を消す")
        clear.clicked.connect(self._clear)
        row.addWidget(clear)
        row.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        layout.addLayout(row)

    def _export(self) -> None:
        import csv
        if not self.store.learning_history:
            info(self, "学習記録", "出力する記録がありません。")
            return
        default = f"{safe_name(self.store.machine)}_learning_history.csv"
        path, _ = QFileDialog.getSaveFileName(self, "学習記録CSV", default, "CSV (*.csv)")
        if not path:
            return
        fields = ["time", "machine", "event", "model", "version", "sample",
                  "label", "count", "result", "detail"]
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.store.learning_history)
        info(self, "学習記録", f"保存しました。\n{path}")

    def _clear(self) -> None:
        if not ask_yes_no(self, "学習記録",
                          "この機種の学習記録を消しますか？\nモデルと学習データは残ります。"):
            return
        self.store.clear_history()
        self.model.set_rows([])


if __name__ == "__main__":
    raise SystemExit(run_standalone(ClassificationAiTool))
