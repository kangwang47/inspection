# -*- coding: utf-8 -*-
"""画像一括トリミング（原版【模块09】の移植）。

サンプル画像を1枚選んで切り取り範囲を決め、フォルダ内の他の画像へ同じ範囲を
一括適用する。解像度が違う画像は縦横の比率で範囲を換算する（原版と同じ）。

Qt版で良くなったところ
----------------------
* 枠の指定が QGraphicsView になった（core/cropview.py）
  ホイールで拡大縮小できるので、数ピクセル単位の位置合わせができる。
  原版は固定サイズのCanvasで、縮小表示のままドラッグするしかなかった。
* 枠の外を暗く落とし、三分割ガイドを出すので切り取り結果が一目で分かる
* 数値入力と枠が双方向に連動する
* 実行中に「停止」が効く（区切りの良いところで止まる）
"""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core import lazy
from core.cropview import CropView
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import LogPanel, PathRow, SectionBox, error, hint_label, info, warn
from core.worker import BackgroundTask

__all__ = ["ImageCropTool"]

IMAGE_EXTS = [".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"]


def collect_files(source_dir: str, recursive: bool, ext: str) -> list[str]:
    """原版 _collect_files と同一。拡張子で絞ってソートして返す。"""
    files = []
    ext_lower = ext.lower()
    if recursive:
        for root_dir, _dirs, names in os.walk(source_dir):
            for name in names:
                if name.lower().endswith(ext_lower):
                    files.append(os.path.join(root_dir, name))
    else:
        for name in os.listdir(source_dir):
            full_path = os.path.join(source_dir, name)
            if os.path.isfile(full_path) and name.lower().endswith(ext_lower):
                files.append(full_path)
    files.sort()
    return files


def path_key(path: str) -> str:
    """画像パスをOS差を吸収した設定キーにする。"""
    return os.path.normcase(os.path.abspath(path))


def is_within_directory(path: str, directory: str) -> bool:
    """Return whether path is inside directory, including directory itself."""
    try:
        path_abs = os.path.normcase(os.path.abspath(path))
        directory_abs = os.path.normcase(os.path.abspath(directory))
        return os.path.commonpath((path_abs, directory_abs)) == directory_abs
    except (OSError, ValueError):
        return False


def scaled_box(box, base_size, target_size):
    """基準画像上の範囲を対象画像の解像度へ比例換算する。"""
    base_w, base_h = base_size
    target_w, target_h = target_size
    sx = target_w / base_w if base_w else 1.0
    sy = target_h / base_h if base_h else 1.0
    return (box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy)


def resolve_crop_box(path, image_size, box_true, sample_size, individual_boxes=None):
    """個別設定があれば優先し、画像範囲内の有効な整数座標を返す。"""
    override = (individual_boxes or {}).get(path_key(path))
    if override:
        box, base_size = override
    else:
        box, base_size = box_true, sample_size
    left, top, right, bottom = scaled_box(box, base_size, image_size)
    width, height = image_size
    left = max(0, min(int(round(left)), width - 1))
    top = max(0, min(int(round(top)), height - 1))
    right = max(left + 1, min(int(round(right)), width))
    bottom = max(top + 1, min(int(round(bottom)), height))
    return left, top, right, bottom


def crop_worker(report, files, source_dir, output_dir, box_true, sample_size,
                individual_boxes=None):
    """一括切り取り本体。原版 ImageCropWorker.run と同じ計算をする。

    サンプルと解像度が違う画像は、縦横の比率で切り取り範囲を換算する。
    """
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillowがインストールされていません。")
    Image = lazy.Image

    start = time.time()
    done = converted = failed = 0
    logs: list[str] = []

    for path in files:
        if report.cancelled:
            logs.append("ユーザー操作で停止しました")
            break
        done += 1

        try:
            with Image.open(path) as im:
                w, h = im.size
                box = resolve_crop_box(path, (w, h), box_true, sample_size,
                                       individual_boxes)
                cropped = im.crop(box)

                rel = os.path.relpath(os.path.dirname(path), source_dir)
                if rel == ".":
                    rel = ""
                out_parent = os.path.join(output_dir, rel)
                os.makedirs(out_parent, exist_ok=True)
                cropped.save(os.path.join(out_parent, os.path.basename(path)))

            converted += 1
        except Exception as exc:
            failed += 1
            logs.append(f"エラー: {path} ({exc})")

        if done % 10 == 0 or done == len(files):
            report(f"{done}/{len(files)}  成功{converted} エラー{failed}")

    return {
        "done": done, "total": len(files), "converted": converted, "failed": failed,
        "elapsed": time.time() - start, "stopped": report.cancelled, "logs": logs,
    }


def iter_source_files(source_dir: str, recursive: bool, ext: str):
    """全件listを作らず、対象画像を1件ずつ返す。大型フォルダ用。"""
    ext_lower = ext.lower()
    if recursive:
        for root_dir, dirs, names in os.walk(source_dir):
            dirs.sort()
            for name in sorted(names):
                if name.lower().endswith(ext_lower):
                    yield os.path.join(root_dir, name)
    else:
        with os.scandir(source_dir) as it:
            entries = sorted((e for e in it if e.is_file()), key=lambda e: e.name.lower())
        for entry in entries:
            if entry.name.lower().endswith(ext_lower):
                yield entry.path


def scan_crop_files(report, source_dir: str, recursive: bool, ext: str):
    """個別調整用の一覧をUIを止めずに作る。"""
    files = []
    for path in iter_source_files(source_dir, recursive, ext):
        if report.cancelled:
            return files
        files.append(path)
        if len(files) % 200 == 0:
            report(f"画像を検索中... {len(files)}")
        else:
            report.cooperate()
    return files


def crop_folder_worker(report, source_dir, recursive, ext, output_dir, box_true,
                       sample_size, individual_boxes=None):
    """大型フォルダ向け。列挙→切り取り→保存を1本のworkerで流す。"""
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillowがインストールされていません。")
    Image = lazy.Image
    start = time.time()
    done = converted = failed = 0
    logs: list[str] = []

    for path in iter_source_files(source_dir, recursive, ext):
        if report.cancelled:
            logs.append("ユーザー操作で停止しました")
            break
        done += 1
        try:
            with Image.open(path) as im:
                w, h = im.size
                box = resolve_crop_box(path, (w, h), box_true, sample_size,
                                       individual_boxes)
                cropped = im.crop(box)
                rel = os.path.relpath(os.path.dirname(path), source_dir)
                if rel == ".":
                    rel = ""
                out_parent = os.path.join(output_dir, rel)
                os.makedirs(out_parent, exist_ok=True)
                cropped.save(os.path.join(out_parent, os.path.basename(path)))
            converted += 1
        except Exception as exc:
            failed += 1
            if len(logs) < 300:
                logs.append(f"エラー: {path} ({exc})")
        if done % 10 == 0:
            report(f"処理済み {done}  成功{converted} エラー{failed}")
        else:
            report.cooperate()

    return {
        "done": done, "total": done, "converted": converted, "failed": failed,
        "elapsed": time.time() - start, "stopped": report.cancelled, "logs": logs,
    }


class ImageCropTool(ToolTab):
    TITLE = "画像一括トリミング"
    DESCRIPTION = ("サンプル画像で切り取り範囲を決め、フォルダ内の画像へ一括適用します。"
                   "解像度が違う画像は比率で換算し、必要な画像だけ個別調整できます。")

    SETTINGS_FILE = "image_crop_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)
        self.sample_path = ""
        self._task = None
        self._updating_spins = False
        self._loading_individual = False
        self._individual_files: list[str] = []
        self._individual_boxes: dict[str, tuple[tuple[int, int, int, int], tuple[int, int]]] = {}
        self._individual_signature = None
        self._individual_generation = 0
        self._scan_task = None
        self._common_crop_box = None
        self._common_crop_size = None
        self._current_individual_default = None
        self.selected_files: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        layout.addWidget(self._build_sample_row())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_preview_box())
        splitter.addWidget(self._build_side_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([900, 340])
        layout.addWidget(splitter, 1)

        layout.addWidget(self._build_progress_box())
        layout.addWidget(self._build_log_box())

        self._individual_reload_timer = QTimer(self)
        self._individual_reload_timer.setSingleShot(True)
        self._individual_reload_timer.setInterval(300)
        self._individual_reload_timer.timeout.connect(self._reload_individual_files)
        self.source_path.changed.connect(self._schedule_individual_reload)
        self.source_path.changed.connect(self._store_paths)
        self.output_path.changed.connect(self._store_paths)
        self.ext_combo.currentTextChanged.connect(self._schedule_individual_reload)
        self.ext_combo.currentTextChanged.connect(self._store_paths)
        self.recursive.toggled.connect(self._schedule_individual_reload)
        self.recursive.toggled.connect(self._store_paths)
        self.target_scope.currentIndexChanged.connect(self._on_target_scope_changed)
        self._restore_settings()
        self._on_target_scope_changed()

    def prepare_file_shell(self):
        # 入力・出力先はこのツール画面内に置く。
        return None

    def file_settings_widget(self):
        # 共通ファイルツリーの横に独立した設定欄を追加しない。
        return None

    # -- サンプル画像 -------------------------------------------------------
    def _build_sample_row(self) -> SectionBox:
        box = SectionBox("サンプル画像", horizontal=True)
        self.bind(box.setTitle, "サンプル画像")

        self.sample_label = QLabel()
        self.bind(self.sample_label.setText, "未選択")
        box.add(self.sample_label)
        box.body().addStretch(1)

        self.btn_sample = QPushButton()
        self.bind(self.btn_sample.setText, "サンプル画像を選択")
        self.btn_sample.clicked.connect(self.choose_sample)
        box.add(self.btn_sample)
        return box

    # -- プレビュー ---------------------------------------------------------
    def _build_preview_box(self) -> SectionBox:
        box = SectionBox("プレビュー（枠をドラッグして切り取り範囲を調整）")
        self.bind(box.setTitle, "プレビュー（枠をドラッグして切り取り範囲を調整）")

        self.view = CropView()
        self.view.crop_changed.connect(self._on_crop_changed)
        box.add(self.view)

        zoom_row = QHBoxLayout()
        self.zoom_hint = hint_label("", wrap=False)
        self.bind(self.zoom_hint.setText,
                  "ホイールで拡大縮小。枠の内側をドラッグで移動、四隅・辺で変形。")
        zoom_row.addWidget(self.zoom_hint)
        zoom_row.addStretch(1)

        self.btn_fit = QPushButton()
        self.bind(self.btn_fit.setText, "全体表示")
        self.btn_fit.clicked.connect(self.view.fit)
        zoom_row.addWidget(self.btn_fit)

        self.btn_actual = QPushButton()
        self.bind(self.btn_actual.setText, "等倍")
        self.btn_actual.clicked.connect(self.view.actual_size)
        zoom_row.addWidget(self.btn_actual)
        box.add(zoom_row)
        return box

    # -- 右側の設定 ---------------------------------------------------------
    def _build_side_panel(self) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # 切り取り範囲（数値入力）
        box = SectionBox("切り取り範囲（元画像のピクセル）")
        self.bind(box.setTitle, "切り取り範囲（元画像のピクセル）")

        grid = QGridLayout()
        self.spins: dict[str, QSpinBox] = {}
        for row, (key, ja_label) in enumerate((("x", "X"), ("y", "Y"), ("w", "幅"), ("h", "高さ"))):
            label = QLabel()
            self.bind(label.setText, ja_label)
            grid.addWidget(label, row, 0)

            spin = QSpinBox()
            spin.setRange(0, 100000)
            spin.setMaximumWidth(120)
            spin.valueChanged.connect(self._on_spin_changed)
            grid.addWidget(spin, row, 1)
            self.spins[key] = spin
        grid.setColumnStretch(1, 1)
        box.add(grid)

        self.size_label = hint_label("")
        box.add(self.size_label)

        self.btn_reset = QPushButton()
        self.bind(self.btn_reset.setText, "画像全体にリセット")
        self.btn_reset.clicked.connect(self.view.reset_to_full)
        box.add(self.btn_reset)
        layout.addWidget(box)

        # 一括対象
        target = SectionBox("一括切り取り対象")
        self.bind(target.setTitle, "一括切り取り対象")

        scope_row = QHBoxLayout()
        self.scope_label = QLabel()
        self.bind(self.scope_label.setText, "処理範囲")
        self.scope_label.setMinimumWidth(88)
        scope_row.addWidget(self.scope_label)
        self.target_scope = QComboBox()
        self.target_scope.addItem(self.tr("フォルダー内の画像すべて"), "folder")
        self.target_scope.addItem(self.tr("選択した画像のみ"), "selected")
        scope_row.addWidget(self.target_scope, 1)
        target.add(scope_row)

        self.source_path = PathRow("対象フォルダ", mode="folder",
                                   caption="対象フォルダを選択", label_width=88)
        target.add(self.source_path)

        self.output_path = PathRow("出力フォルダ", mode="folder",
                                   caption="出力フォルダを選択", label_width=88)
        target.add(self.output_path)

        ext_row = QHBoxLayout()
        self.ext_label = QLabel()
        self.bind(self.ext_label.setText, "拡張子")
        self.ext_label.setMinimumWidth(88)
        ext_row.addWidget(self.ext_label)

        self.ext_combo = QComboBox()
        self.ext_combo.setEditable(True)
        self.ext_combo.addItems(IMAGE_EXTS)
        ext_row.addWidget(self.ext_combo, 1)
        target.add(ext_row)

        self.recursive = QCheckBox()
        self.bind(self.recursive.setText, "サブフォルダも検索")
        self.recursive.setChecked(True)
        target.add(self.recursive)

        self.selection_panel = QWidget()
        selection_layout = QVBoxLayout(self.selection_panel)
        selection_layout.setContentsMargins(0, 0, 0, 0)
        selection_layout.setSpacing(4)
        selection_buttons = QHBoxLayout()
        self.btn_add_images = QPushButton()
        self.bind(self.btn_add_images.setText, "画像を追加...")
        self.btn_add_images.clicked.connect(self.choose_target_images)
        selection_buttons.addWidget(self.btn_add_images)
        self.btn_remove_images = QPushButton()
        self.bind(self.btn_remove_images.setText, "選択行を解除")
        self.btn_remove_images.clicked.connect(self.remove_selected_target_images)
        selection_buttons.addWidget(self.btn_remove_images)
        self.btn_clear_images = QPushButton()
        self.bind(self.btn_clear_images.setText, "すべて解除")
        self.btn_clear_images.clicked.connect(self.clear_target_images)
        selection_buttons.addWidget(self.btn_clear_images)
        selection_layout.addLayout(selection_buttons)

        self.selected_files_list = QListWidget()
        self.selected_files_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.selected_files_list.setMaximumHeight(112)
        self.selected_files_list.setToolTip(self.tr(
            "Ctrl／Shiftで複数行を選び、「選択行を解除」で対象から外せます。"
        ))
        self.selection_count = QLabel()
        self.bind(self.selection_count.setText, "選択画像: 0件")
        selection_layout.addWidget(self.selection_count)
        selection_layout.addWidget(self.selected_files_list)
        self.selection_panel.setVisible(False)
        target.add(self.selection_panel)

        self.individual_toggle = QCheckBox()
        self.bind(self.individual_toggle.setText, "画像ごとに範囲を調整")
        self.individual_toggle.setToolTip(
            self.tr("共通範囲を基本にし、一覧で選んだ画像だけ切り取り範囲を個別調整します。")
        )
        self.individual_toggle.toggled.connect(self._on_individual_toggled)
        target.add(self.individual_toggle)

        individual_row = QHBoxLayout()
        self.individual_label = QLabel()
        self.bind(self.individual_label.setText, "個別調整する画像")
        self.individual_label.setMinimumWidth(88)
        individual_row.addWidget(self.individual_label)
        self.individual_combo = QComboBox()
        self.individual_combo.setEnabled(False)
        self.individual_combo.currentIndexChanged.connect(self._on_individual_selected)
        individual_row.addWidget(self.individual_combo, 1)
        target.add(individual_row)

        self.individual_hint = hint_label("")
        self.bind(self.individual_hint.setText,
                  "個別調整を有効にすると、処理対象の画像一覧を読み込みます。")
        target.add(self.individual_hint)

        self.btn_run = QPushButton()
        self.bind(self.btn_run.setText, "一括切り取り実行")
        self.btn_run.clicked.connect(self.start_crop)
        target.add(self.btn_run)

        self.btn_stop = QPushButton()
        self.bind(self.btn_stop.setText, "停止")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_crop)
        target.add(self.btn_stop)

        self._shell_path_section = target
        layout.addWidget(target)
        layout.addStretch(1)
        return holder

    def _build_progress_box(self) -> SectionBox:
        box = SectionBox("進捗")
        self.bind(box.setTitle, "進捗")

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        box.add(self.progress)

        row = QHBoxLayout()
        self.progress_label = QLabel("0 / 0")
        row.addWidget(self.progress_label)
        row.addStretch(1)
        self.status_label = QLabel()
        self.bind(self.status_label.setText, "サンプル画像を選択してください")
        row.addWidget(self.status_label)
        box.add(row)
        return box

    def _build_log_box(self) -> SectionBox:
        box = SectionBox("ログ")
        self.bind(box.setTitle, "ログ")
        self.log = LogPanel()
        self.log.setMaximumHeight(150)
        box.add(self.log)
        return box

    # ------------------------------------------------------------------
    # サンプル画像
    # ------------------------------------------------------------------
    def choose_sample(self) -> None:
        start = self.store.get("last_sample_dir", os.path.expanduser("~"))
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("サンプル画像を選択"), start,
            "画像ファイル (*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp);;すべてのファイル (*.*)"
        )
        if not path:
            return
        self.load_sample(path)

    def load_sample(self, path: str) -> None:
        if self.individual_toggle.isChecked():
            self.individual_toggle.setChecked(False)
        self._individual_boxes.clear()
        self._common_crop_box = None
        self._common_crop_size = None
        if not self.view.set_image(path):
            error(self, "読み込みエラー", self.tr("画像を開けませんでした。") + f"\n{path}")
            return

        self.sample_path = path
        self.sample_label.setText(path)
        width, height = self.view.image_size()

        self._set_spin_ranges(width, height)
        self._common_crop_size = (width, height)
        self._common_crop_box = self.view.crop_box()
        x0, y0, x1, y1 = self._common_crop_box
        self._on_crop_changed(x0, y0, x1 - x0, y1 - y0)

        if not self.source_path.value():
            self.source_path.set_value(os.path.dirname(path))
        if not self.output_path.value():
            self.output_path.set_value(os.path.join(os.path.dirname(path), "cropped"))

        self.store.set("last_sample_dir", os.path.dirname(path))
        self.store.save()

        self.status_label.setText(
            f"{self.tr('サンプル画像')}: {os.path.basename(path)} （{width}×{height}）"
        )
        self.set_status(self.status_label.text())
        self.mark_file_workspace_ready()

    def _set_spin_ranges(self, width: int, height: int) -> None:
        self.spins["x"].setRange(0, max(0, width - 1))
        self.spins["y"].setRange(0, max(0, height - 1))
        self.spins["w"].setRange(1, max(1, width))
        self.spins["h"].setRange(1, max(1, height))

    def _on_individual_toggled(self, checked: bool) -> None:
        if checked:
            if not self.sample_path or not self.view.has_image():
                self.individual_toggle.setChecked(False)
                warn(self, "入力エラー", self.tr("先にサンプル画像を選択してください。"))
                return
            self._common_crop_box = self.view.crop_box()
            self._common_crop_size = self.view.image_size()
            self.individual_combo.setEnabled(True)
            self.individual_hint.setText(self.tr("対象フォルダの画像一覧を読み込み中..."))
            self._schedule_individual_reload()
            return

        if hasattr(self, "_individual_reload_timer"):
            self._individual_reload_timer.stop()
        self._individual_generation += 1
        if self._scan_task is not None:
            self._scan_task.cancel()
            self._scan_task = None
        self.individual_combo.blockSignals(True)
        self.individual_combo.clear()
        self.individual_combo.blockSignals(False)
        self.individual_combo.setEnabled(False)
        self._individual_files = []
        self._individual_signature = None
        self._current_individual_default = None
        if self.sample_path and os.path.isfile(self.sample_path):
            self._show_crop_image(self.sample_path, self._common_crop_box,
                                  self._common_crop_size)
            self.individual_hint.setText(self.tr(
                "共通範囲を全画像に適用します。個別調整は必要な画像だけ一覧から選びます。"
            ))

    def _schedule_individual_reload(self, *_args) -> None:
        if self.individual_toggle.isChecked():
            self._individual_reload_timer.start()

    def _on_target_scope_changed(self, *_args) -> None:
        selected_mode = self.target_scope.currentData() == "selected"
        self.selection_panel.setVisible(selected_mode)
        self.ext_combo.setEnabled(not selected_mode)
        self.recursive.setEnabled(not selected_mode)
        if hasattr(self, "individual_toggle"):
            self._schedule_individual_reload()
        if hasattr(self, "btn_run"):
            self._store_paths()

    def choose_target_images(self) -> None:
        source_dir = self.source_path.value().strip()
        if not source_dir or not os.path.isdir(source_dir):
            warn(self, "入力エラー", self.tr("先に有効な対象フォルダを指定してください。"))
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("切り取り対象の画像を選択"), source_dir,
            self.tr("画像ファイル (*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp);;すべてのファイル (*.*)")
        )
        if not paths:
            return
        accepted = []
        outside = []
        for path in paths:
            if not is_within_directory(path, source_dir):
                outside.append(path)
            elif os.path.isfile(path):
                accepted.append(path)
        if outside:
            warn(self, "選択範囲エラー", self.tr(
                "対象フォルダ内の画像を選択してください。対象フォルダ外のファイルは追加しませんでした。"
            ) + "\n" + "\n".join(outside[:5]))
        self._set_selected_files([*self.selected_files, *accepted])

    def _set_selected_files(self, paths) -> None:
        deduplicated = {}
        for path in paths:
            absolute = os.path.abspath(path)
            deduplicated.setdefault(path_key(absolute), absolute)
        self.selected_files = sorted(deduplicated.values(), key=lambda item: item.casefold())

        self.selected_files_list.blockSignals(True)
        self.selected_files_list.clear()
        source_dir = self.source_path.value().strip()
        for path in self.selected_files:
            label = os.path.relpath(path, source_dir) if source_dir and is_within_directory(path, source_dir) else path
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.selected_files_list.addItem(item)
        self.selected_files_list.blockSignals(False)
        self.selection_count.setText(self.tr("選択画像") + f": {len(self.selected_files)}" + self.tr("件"))
        self.btn_remove_images.setEnabled(bool(self.selected_files))
        self.btn_clear_images.setEnabled(bool(self.selected_files))
        self._store_paths()
        self._schedule_individual_reload()

    def remove_selected_target_images(self) -> None:
        removed = {path_key(item.data(Qt.UserRole))
                   for item in self.selected_files_list.selectedItems()}
        if removed:
            self._set_selected_files(path for path in self.selected_files
                                     if path_key(path) not in removed)

    def clear_target_images(self) -> None:
        self._set_selected_files([])

    def _reload_individual_files(self) -> None:
        if not self.individual_toggle.isChecked():
            return
        source_dir = self.source_path.value()
        ext = self.ext_combo.currentText().strip()
        if ext and not ext.startswith("."):
            ext = "." + ext
        selected_mode = self.target_scope.currentData() == "selected"
        signature = (os.path.abspath(source_dir) if source_dir else "",
                     self.recursive.isChecked(), ext.lower(), selected_mode,
                     tuple(path_key(path) for path in self.selected_files) if selected_mode else ())
        if not source_dir or not os.path.isdir(source_dir):
            self._individual_generation += 1
            if self._scan_task is not None:
                self._scan_task.cancel()
                self._scan_task = None
            self._individual_files = []
            self._individual_signature = None
            self.individual_combo.clear()
            self.individual_hint.setText(self.tr("有効な対象フォルダを指定してください。"))
            return
        if selected_mode:
            files = [path for path in self.selected_files
                     if os.path.isfile(path) and is_within_directory(path, source_dir)]
            if signature == self._individual_signature and self._scan_task is None:
                return
            self._individual_signature = signature
            self._individual_generation += 1
            generation = self._individual_generation
            if self._scan_task is not None:
                self._scan_task.cancel()
                self._scan_task = None
            self._on_individual_scan_done(generation, None, signature, files)
            return
        if not ext:
            self._individual_generation += 1
            if self._scan_task is not None:
                self._scan_task.cancel()
                self._scan_task = None
            self._individual_files = []
            self._individual_signature = None
            self.individual_combo.clear()
            self.individual_hint.setText(self.tr("対象画像の拡張子を指定してください。"))
            return
        if signature == self._individual_signature and self._scan_task is None:
            return

        self._individual_signature = signature
        self._individual_generation += 1
        generation = self._individual_generation
        if self._scan_task is not None:
            self._scan_task.cancel()
            self._scan_task = None
        self.individual_hint.setText(self.tr("対象フォルダの画像一覧を読み込み中..."))
        task = BackgroundTask(scan_crop_files, source_dir, self.recursive.isChecked(), ext,
                              parent=self, workload="interactive")
        self._scan_task = task
        task.progress.connect(self.individual_hint.setText)
        task.finished_ok.connect(
            lambda files, g=generation, t=task, s=signature: self._on_individual_scan_done(
                g, t, s, files
            )
        )
        task.failed.connect(
            lambda message, _detail, g=generation, t=task: self._on_individual_scan_failed(
                g, t, message
            )
        )
        task.start()

    def _on_individual_scan_done(self, generation, task, signature, files) -> None:
        if generation != self._individual_generation or not self.individual_toggle.isChecked():
            if task is not None:
                task.deleteLater()
            return
        old_path = self._current_individual_path()
        self._scan_task = None
        self._individual_files = files
        self.individual_combo.blockSignals(True)
        self.individual_combo.clear()
        source_dir = signature[0]
        for path in files:
            try:
                label = os.path.relpath(path, source_dir)
            except ValueError:
                label = os.path.basename(path)
            self.individual_combo.addItem(label, path)
            self.individual_combo.setItemData(self.individual_combo.count() - 1, path,
                                              Qt.ToolTipRole)
        selected = next((i for i, path in enumerate(files) if path == old_path), 0)
        if files:
            self.individual_combo.setCurrentIndex(selected)
        self.individual_combo.blockSignals(False)
        if task is not None:
            task.deleteLater()
        if files:
            self._on_individual_selected(self.individual_combo.currentIndex())
            self.individual_hint.setText(self.tr("画像を選び、枠を調整してください。"))
        else:
            self.individual_hint.setText(self.tr("対象フォルダに一致する画像がありません。"))

    def _on_individual_scan_failed(self, generation, task, message) -> None:
        if generation == self._individual_generation:
            self._scan_task = None
            self.individual_hint.setText(self.tr("画像一覧の読み込みに失敗しました。") + f" {message}")
        task.deleteLater()

    def _current_individual_path(self):
        index = self.individual_combo.currentIndex()
        return self._individual_files[index] if 0 <= index < len(self._individual_files) else ""

    def _on_individual_selected(self, index: int) -> None:
        if not self.individual_toggle.isChecked() or not (0 <= index < len(self._individual_files)):
            return
        path = self._individual_files[index]
        if not os.path.isfile(path):
            self.individual_hint.setText(self.tr("選択した画像が見つかりません。") + f"\n{path}")
            return
        try:
            self._loading_individual = True
            if not self.view.set_image(path):
                raise OSError("画像を表示できません")
            width, height = self.view.image_size()
            self._set_spin_ranges(width, height)
            override = self._individual_boxes.get(path_key(path))
            box, base_size = override if override else (
                self._common_crop_box, self._common_crop_size
            )
            if box is None or base_size is None:
                box, base_size = (0, 0, width, height), (width, height)
            scaled = resolve_crop_box(path, (width, height), box, base_size)
            self.view.set_crop_box(*scaled)
            x0, y0, x1, y1 = self.view.crop_box()
            self._current_individual_default = resolve_crop_box(
                path, (width, height), self._common_crop_box or box,
                self._common_crop_size or base_size
            )
            self._on_crop_changed(x0, y0, x1 - x0, y1 - y0)
            self._loading_individual = False
            self.individual_hint.setText(
                self.tr("個別設定あり") if override else self.tr("共通範囲を適用中（未変更）")
            )
        except Exception as exc:
            self._loading_individual = False
            self.individual_hint.setText(self.tr("画像を読み込めませんでした。") + f" {exc}")

    def _show_crop_image(self, path, box, base_size) -> None:
        if not path or not os.path.isfile(path):
            return
        self._loading_individual = True
        try:
            if not self.view.set_image(path):
                return
            width, height = self.view.image_size()
            self._set_spin_ranges(width, height)
            if box is None or base_size is None:
                box, base_size = (0, 0, width, height), (width, height)
            self.view.set_crop_box(*resolve_crop_box(path, (width, height), box, base_size))
            x0, y0, x1, y1 = self.view.crop_box()
            self._on_crop_changed(x0, y0, x1 - x0, y1 - y0)
        finally:
            self._loading_individual = False

    def _store_paths(self, *_args) -> None:
        if not hasattr(self, "store"):
            return
        self.store.update({
            "source_dir": self.source_path.value(),
            "output_dir": self.output_path.value(),
            "ext": self.ext_combo.currentText().strip(),
            "recursive": self.recursive.isChecked(),
            "target_scope": self.target_scope.currentData(),
            "selected_files": self.selected_files,
        })
        self.store.save()

    # -- 枠と数値の連動 -----------------------------------------------------
    def _on_crop_changed(self, x: int, y: int, w: int, h: int) -> None:
        self._updating_spins = True
        self.spins["x"].setValue(x)
        self.spins["y"].setValue(y)
        self.spins["w"].setValue(w)
        self.spins["h"].setValue(h)
        self._updating_spins = False

        img_w, img_h = self.view.image_size()
        percent = (w * h) / (img_w * img_h) * 100 if img_w and img_h else 0
        self.size_label.setText(
            f"{w} × {h} px  （{self.tr('元画像の')} {percent:.1f}%）"
        )
        if self._loading_individual:
            return
        box = self.view.crop_box()
        if self.individual_toggle.isChecked():
            path = self._current_individual_path()
            if not path:
                return
            key = path_key(path)
            if box == self._current_individual_default:
                self._individual_boxes.pop(key, None)
            else:
                self._individual_boxes[key] = (box, self.view.image_size())
            overrides = sum(path_key(item) in self._individual_boxes
                            for item in self._individual_files)
            self.individual_hint.setText(
                self.tr("個別調整済み") + f": {overrides}/{len(self._individual_files)}"
            )
        else:
            self._common_crop_box = box
            self._common_crop_size = self.view.image_size()

    def _on_spin_changed(self, _value: int) -> None:
        if self._updating_spins or not self.view.has_image():
            return
        x = self.spins["x"].value()
        y = self.spins["y"].value()
        w = max(1, self.spins["w"].value())
        h = max(1, self.spins["h"].value())
        self.view.set_crop_box(x, y, x + w, y + h)

    # ------------------------------------------------------------------
    # 一括実行
    # ------------------------------------------------------------------
    def start_crop(self) -> None:
        if self._task is not None:
            return
        if not lazy.ensure_pillow():
            error(self, "エラー", self.tr("Pillowがインストールされていません。"))
            return
        if not self.view.has_image():
            warn(self, "入力エラー",
                 self.tr("先にサンプル画像を選択し、切り取り範囲を指定してください。"))
            return
        if self.individual_toggle.isChecked() and self._scan_task is not None:
            warn(self, "処理中", self.tr("画像一覧の読み込みが終わってから実行してください。"))
            return

        source_dir = self.source_path.value()
        if not source_dir or not os.path.isdir(source_dir):
            warn(self, "入力エラー", self.tr("有効な対象フォルダを選択してください。"))
            return

        output_dir = self.output_path.value()
        if not output_dir:
            warn(self, "入力エラー", self.tr("出力フォルダを指定してください。"))
            return
        try:
            os.makedirs(output_dir, exist_ok=True)
        except Exception as exc:
            error(self, "出力エラー", self.tr("出力フォルダを作成できません。") + f"\n{exc}")
            return

        selected_mode = self.target_scope.currentData() == "selected"
        ext = self.ext_combo.currentText().strip()
        if not selected_mode:
            if not ext:
                warn(self, "入力エラー", self.tr("拡張子を指定してください。"))
                return
            if not ext.startswith("."):
                ext = "." + ext
                self.ext_combo.setCurrentText(ext)
        else:
            if not self.selected_files:
                warn(self, "入力エラー", self.tr("切り取り対象の画像を追加してください。"))
                return
            invalid = [path for path in self.selected_files
                       if not is_within_directory(path, source_dir) or not os.path.isfile(path)]
            if invalid:
                warn(self, "対象画像エラー", self.tr(
                    "対象フォルダ外または見つからない画像があります。画像の選択を見直してください。"
                ) + "\n" + "\n".join(invalid[:8]))
                return

        if self.individual_toggle.isChecked():
            box = self._common_crop_box or self.view.crop_box()
            sample_size = self._common_crop_size or self.view.image_size()
            individual_boxes = dict(self._individual_boxes)
        else:
            box = self.view.crop_box()
            sample_size = self.view.image_size()
            individual_boxes = None
        self.log.clear()
        self.log.append_line(
            f"{self.tr('開始')}: "
            f"{self.tr('選択画像')}={len(self.selected_files)}  " if selected_mode else
            f"{self.tr('開始')}: {self.tr('対象を逐次列挙')}  "
        )
        self.log.append_line(
            f"{self.tr('共通切り取り範囲')}={box}  "
            f"{self.tr('個別調整')}={len(individual_boxes or {})}"
        )

        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.individual_toggle.setEnabled(False)
        self.target_scope.setEnabled(False)
        self.source_path.setEnabled(False)
        self.output_path.setEnabled(False)
        self.ext_combo.setEnabled(False)
        self.recursive.setEnabled(False)
        self.btn_add_images.setEnabled(False)
        self.btn_remove_images.setEnabled(False)
        self.btn_clear_images.setEnabled(False)
        self.selected_files_list.setEnabled(False)
        # 件数を先に数えるための全走査をしない。処理中はindeterminate animation。
        self.progress.setRange(0, 0)
        self.progress_label.setText(self.tr("対象を検索しながら処理中..."))
        self.status_label.setText(self.tr("処理中..."))

        self._total = 0
        if selected_mode:
            self.progress.setRange(0, len(self.selected_files))
            self.progress_label.setText(f"0 / {len(self.selected_files)}")
            self._task = BackgroundTask(
                crop_worker, list(self.selected_files), source_dir, output_dir,
                box, sample_size, individual_boxes,
                parent=self, workload="heavy_io",
            )
        else:
            self._task = BackgroundTask(
                crop_folder_worker, source_dir, self.recursive.isChecked(), ext,
                output_dir, box, sample_size, individual_boxes,
                parent=self, workload="heavy_io",
            )
        self._task.progress.connect(self._on_progress)
        self._task.finished_ok.connect(self._on_done)
        self._task.failed.connect(self._on_failed)
        self._task.start()

    def stop_crop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self.status_label.setText(self.tr("停止中..."))

    def _on_progress(self, text: str) -> None:
        self.progress_label.setText(text)
        self.set_status(text)
        head = text.split()[0] if text else ""
        if "/" in head:
            try:
                done, total = head.split("/")
                self.progress.setRange(0, int(total))
                self.progress.setValue(int(done))
            except ValueError:
                pass

    def _on_done(self, result: dict) -> None:
        self._task = None
        self._set_processing_controls(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(100 if not result["stopped"] else 0)

        for line in result["logs"][:200]:
            self.log.append_line(line)

        summary = (f"{self.tr('完了')}: {result['done']}/{result['total']}, "
                   f"{self.tr('成功')}={result['converted']}, "
                   f"{self.tr('エラー')}={result['failed']}, "
                   f"{self.tr('時間')}={result['elapsed']:.1f}s")
        self.log.append_line(summary)
        self.status_label.setText(self.tr("停止") if result["stopped"] else self.tr("完了"))
        self.set_status(summary)
        info(self, "完了", summary)

    def _on_failed(self, message: str, detail: str) -> None:
        self._task = None
        self._set_processing_controls(False)
        self.progress.setRange(0, 100)
        self.log.append_line(f"{message}\n{detail}")
        error(self, "エラー", message)

    def _set_processing_controls(self, processing: bool) -> None:
        self.btn_run.setEnabled(not processing)
        self.btn_stop.setEnabled(processing)
        self.individual_toggle.setEnabled(not processing)
        self.target_scope.setEnabled(not processing)
        self.source_path.setEnabled(not processing)
        self.output_path.setEnabled(not processing)
        self.ext_combo.setEnabled(not processing and self.target_scope.currentData() != "selected")
        self.recursive.setEnabled(not processing and self.target_scope.currentData() != "selected")
        self.btn_add_images.setEnabled(not processing)
        has_files = bool(self.selected_files)
        self.btn_remove_images.setEnabled(not processing and has_files)
        self.btn_clear_images.setEnabled(not processing and has_files)
        self.selected_files_list.setEnabled(not processing)

    # ------------------------------------------------------------------
    def _restore_settings(self) -> None:
        # Read everything first because path setters emit change signals that
        # persist the current form while the remaining values are restoring.
        source_dir = self.store.get("source_dir", "")
        output_dir = self.store.get("output_dir", "")
        ext = self.store.get("ext", ".jpg")
        recursive = bool(self.store.get("recursive", True))
        selected_scope = self.store.get("target_scope", "folder")
        selected_files = self.store.get("selected_files", [])

        self.source_path.set_value(source_dir)
        self.output_path.set_value(output_dir)
        self.ext_combo.setCurrentText(ext)
        self.recursive.setChecked(recursive)
        scope_index = self.target_scope.findData(selected_scope)
        self.target_scope.setCurrentIndex(scope_index if scope_index >= 0 else 0)
        self._set_selected_files(selected_files)

    def on_close(self) -> bool:
        if self._task is not None:
            self._task.cancel()
        self.store.update({
            "source_dir": self.source_path.value(),
            "output_dir": self.output_path.value(),
            "ext": self.ext_combo.currentText().strip(),
            "recursive": self.recursive.isChecked(),
            "target_scope": self.target_scope.currentData(),
            "selected_files": self.selected_files,
        })
        self.store.save()
        return True


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(ImageCropTool))
