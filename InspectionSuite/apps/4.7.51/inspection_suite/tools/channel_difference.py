# -*- coding: utf-8 -*-
"""RGB / HSV チャンネル差分解析。"""
from __future__ import annotations

import os

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.file_workspace import split_path_text
from core.responsive_layout import constrain_combo
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import PathRow, hint_label
from core.worker import BackgroundTask
from tools.channel_difference_core import (
    CHANNELS_BY_SPACE,
    ComparisonCancelled,
    render_comparison,
    save_comparison_triplet,
)

__all__ = ["ImageChannelDifferenceTool"]

IMAGE_FILTER = "画像ファイル (*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp);;すべてのファイル (*.*)"
PREVIEW_SIZE = QSize(1200, 1200)


def _qimage_from_pil(image, max_size=PREVIEW_SIZE):
    from PIL import Image

    preview = image.copy()
    preview.thumbnail((max_size.width(), max_size.height()), Image.Resampling.LANCZOS)
    rgb = preview.convert("RGB")
    data = rgb.tobytes()
    return QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format_RGB888).copy()


def _preview_worker(report, params, generation):
    result = render_comparison(**params, report=report)
    if report.cancelled:
        raise ComparisonCancelled("新しいプレビューに切り替わりました。")
    images = {
        name: _qimage_from_pil(result[name])
        for name in ("image_a", "image_b", "difference")
    }
    metadata = {key: value for key, value in result.items()
                if key not in ("image_a", "image_b", "difference")}
    return {"generation": generation, "images": images, "result": metadata}


class _PreviewCard(QGroupBox):
    """Resizable image preview that retains only a bounded QImage thumbnail."""

    def __init__(self, title, parent=None):
        super().__init__(title, parent)
        self._image = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 7, 7, 7)
        self.image = QLabel("画像を選択してください")
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setMinimumSize(80, 100)
        self.image.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.image.setStyleSheet(
            "QLabel { background:#E9EFF5; color:#526273; border:1px solid #CDD8E3; }"
        )
        layout.addWidget(self.image, 1)

    def set_preview(self, image, title=None):
        self._image = image
        if title is not None:
            self.setTitle(title)
        self._refresh()

    def clear_preview(self, message="画像を選択してください"):
        self._image = None
        self.image.setPixmap(QPixmap())
        self.image.setText(message)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        if self._image is None or self.image.width() < 2 or self.image.height() < 2:
            return
        pixmap = QPixmap.fromImage(self._image).scaled(
            self.image.size() - QSize(8, 8),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        self.image.setText("")
        self.image.setPixmap(pixmap)


class ImageChannelDifferenceTool(ToolTab):
    TITLE = "画像チャンネル差分"
    DESCRIPTION = (
        "1枚または2枚の画像をRGB / HSVチャンネルで比較します。"
        "プレビューは自動更新され、A画像・B画像・差分結果の3枚を保存できます。"
        "Hは0〜255で扱い、H同士は色相環に沿って差分計算します。"
    )
    SETTINGS_FILE = "channel_difference_settings.json"

    def build(self):
        self.store = JsonStore(self.SETTINGS_FILE)
        saved = self.store.all()
        self._restoring = True
        self._generation = 0
        self._preview_tasks = set()
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._start_preview)
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(400)
        self._settings_timer.timeout.connect(self._save_settings_now)
        self._save_task = None
        self._last_preview_params = None
        self._preview_result = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)
        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        root.addWidget(description)

        self.settings_box = QGroupBox("比較条件")
        settings = QVBoxLayout(self.settings_box)
        settings.setContentsMargins(10, 8, 10, 8)
        settings.setSpacing(6)

        controls = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("1枚の画像内で比較", "single_image")
        self.mode_combo.addItem("2枚の画像を比較", "two_images")
        self.channel_mode_combo = QComboBox()
        self.channel_mode_combo.addItem("全チャンネル", "full")
        self.channel_mode_combo.addItem("単チャンネル", "single")
        self.absolute_check = QCheckBox("絶対差分")
        self.absolute_check.setChecked(bool(saved.get("absolute", True)))
        self.amp_spin = QDoubleSpinBox()
        self.amp_spin.setRange(0.0, 20.0)
        self.amp_spin.setSingleStep(0.5)
        self.amp_spin.setDecimals(1)
        self.amp_spin.setSuffix(" ×")
        self.amp_spin.setValue(float(saved.get("amplification", 1.0)))
        controls.addWidget(QLabel("比較方法"))
        controls.addWidget(self.mode_combo)
        controls.addWidget(QLabel("通道数"))
        controls.addWidget(self.channel_mode_combo)
        controls.addWidget(self.absolute_check)
        controls.addWidget(QLabel("差分表示倍率"))
        controls.addWidget(self.amp_spin)
        controls.addStretch(1)
        settings.addLayout(controls)

        self.image_a_row = PathRow(
            "画像A", mode="file", caption="比較する画像Aを選択", file_filter=IMAGE_FILTER,
            label_width=74,
        )
        self.image_b_row = PathRow(
            "画像B", mode="file", caption="比較する画像Bを選択", file_filter=IMAGE_FILTER,
            label_width=74,
        )
        # Dropping two selected files from the common file tree fills A and B.
        self.image_a_row.edit.setProperty("inspectionsuite_multiple_paths", True)
        self.image_a_row.set_value(str(saved.get("image_a_path", "")))
        self.image_b_row.set_value(str(saved.get("image_b_path", "")))
        paths = QHBoxLayout()
        paths.setSpacing(10)
        paths.addWidget(self.image_a_row, 1)
        paths.addWidget(self.image_b_row, 1)
        settings.addLayout(paths)

        self.space_a_combo, self.channel_a_combo = self._make_operand_controls("A")
        self.space_b_combo, self.channel_b_combo = self._make_operand_controls("B")
        self._channel_labels = []
        self.space_a_combo.setCurrentIndex(max(0, self.space_a_combo.findData(saved.get("space_a", "RGB"))))
        self.space_b_combo.setCurrentIndex(max(0, self.space_b_combo.findData(saved.get("space_b", "RGB"))))
        self._set_combo_data(self.mode_combo, saved.get("mode", "single_image"))
        self._set_combo_data(self.channel_mode_combo, saved.get("channel_mode", "single"))
        self._fill_channel_combo(self.channel_a_combo, self.space_a_combo.currentData(), saved.get("channel_a", "R"))
        self._fill_channel_combo(self.channel_b_combo, self.space_b_combo.currentData(), saved.get("channel_b", "G"))

        operands = QHBoxLayout()
        operands.setSpacing(10)
        operands.addWidget(self._operand_group("比較対象A", self.space_a_combo, self.channel_a_combo), 1)
        operands.addWidget(self._operand_group("比較対象B", self.space_b_combo, self.channel_b_combo), 1)
        settings.addLayout(operands)

        output = QHBoxLayout()
        self.output_row = PathRow(
            "保存先", mode="folder", caption="差分画像の保存先を選択", label_width=74,
        )
        self.output_row.set_value(str(saved.get("output_dir", "")))
        self.save_button = QPushButton("3枚を保存")
        self.save_button.setEnabled(False)
        self.save_button.setMinimumHeight(34)
        output.addWidget(self.output_row, 1)
        output.addWidget(self.save_button)
        settings.addLayout(output)
        root.addWidget(self.settings_box)

        previews = QSplitter(Qt.Horizontal)
        previews.setChildrenCollapsible(False)
        previews.setOpaqueResize(True)
        previews.setHandleWidth(8)
        self.preview_a = _PreviewCard("比較画像A")
        self.preview_b = _PreviewCard("比較画像B")
        self.preview_diff = _PreviewCard("差分結果")
        for card in (self.preview_a, self.preview_b, self.preview_diff):
            card.setMinimumWidth(0)
            previews.addWidget(card)
        previews.setStretchFactor(0, 1)
        previews.setStretchFactor(1, 1)
        previews.setStretchFactor(2, 1)
        previews.setSizes([1, 1, 1])
        root.addWidget(previews, 1)

        self.status_label = hint_label("画像を選択すると3枚のプレビューを自動表示します。")
        self.status_label.setMinimumHeight(20)
        root.addWidget(self.status_label)

        self.mode_combo.currentIndexChanged.connect(self._source_mode_changed)
        self.channel_mode_combo.currentIndexChanged.connect(self._channel_mode_changed)
        self.space_a_combo.currentIndexChanged.connect(lambda _index: self._space_changed("A"))
        self.space_b_combo.currentIndexChanged.connect(lambda _index: self._space_changed("B"))
        self.channel_a_combo.currentIndexChanged.connect(self._schedule_preview)
        self.channel_b_combo.currentIndexChanged.connect(self._schedule_preview)
        self.absolute_check.toggled.connect(self._schedule_preview)
        self.amp_spin.valueChanged.connect(self._schedule_preview)
        self.image_a_row.changed.connect(self._image_a_changed)
        self.image_b_row.changed.connect(self._input_changed)
        self.output_row.changed.connect(self._output_changed)
        self.save_button.clicked.connect(self._save_triplet)
        self._source_mode_changed()
        self._channel_mode_changed()
        self._restoring = False
        if self._has_required_inputs():
            self._schedule_preview()

    def _make_operand_controls(self, _side):
        space = QComboBox()
        space.addItem("RGB", "RGB")
        space.addItem("HSV", "HSV")
        channel = QComboBox()
        constrain_combo(space, 5)
        constrain_combo(channel, 5)
        return space, channel

    def _operand_group(self, title, space, channel):
        group = QGroupBox(title)
        row = QHBoxLayout(group)
        row.setContentsMargins(8, 5, 8, 6)
        row.addWidget(QLabel("色空間"))
        row.addWidget(space)
        channel_label = QLabel("チャンネル")
        self._channel_labels.append(channel_label)
        row.addWidget(channel_label)
        row.addWidget(channel)
        return group

    @staticmethod
    def _set_combo_data(combo, value):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _fill_channel_combo(self, combo, space, selected=""):
        blocker = QSignalBlocker(combo)
        combo.clear()
        for channel in CHANNELS_BY_SPACE.get(str(space).upper(), ()):
            combo.addItem(channel, channel)
        index = combo.findData(str(selected).upper())
        combo.setCurrentIndex(index if index >= 0 else 0)
        del blocker

    def _space_changed(self, side):
        if self._restoring:
            return
        if side == "A":
            self._fill_channel_combo(self.channel_a_combo, self.space_a_combo.currentData())
        else:
            self._fill_channel_combo(self.channel_b_combo, self.space_b_combo.currentData())
        self._schedule_preview()

    def _source_mode_changed(self, *_):
        two_images = self.mode_combo.currentData() == "two_images"
        self.image_b_row.setVisible(two_images)
        if not self._restoring:
            self._schedule_preview()

    def _channel_mode_changed(self, *_):
        single = self.channel_mode_combo.currentData() == "single"
        self.channel_a_combo.setVisible(single)
        self.channel_b_combo.setVisible(single)
        for label in self._channel_labels:
            label.setVisible(single)
        if not self._restoring:
            self._schedule_preview()

    def _image_a_changed(self, value):
        paths = split_path_text(value)
        if len(paths) > 1:
            blocker = QSignalBlocker(self.image_a_row.edit)
            self.image_a_row.set_value(paths[0])
            del blocker
            self.image_b_row.set_value(paths[1])
            self._set_combo_data(self.mode_combo, "two_images")
            if len(paths) > 2:
                self.status_label.setText("先頭の2枚を比較対象A・Bに設定しました。")
        self._input_changed()

    def _input_changed(self, *_):
        self._save_settings()
        self._schedule_preview()

    def _output_changed(self, *_):
        self._save_settings()
        self._update_save_enabled()

    def _schedule_preview(self, *_):
        if self._restoring:
            return
        self._generation += 1
        self._preview_timer.stop()
        for task in list(self._preview_tasks):
            if task.is_running:
                task.cancel()
        self._preview_result = None
        self._last_preview_params = None
        self._clear_previews()
        self._save_settings()
        if not self._has_required_inputs():
            self.status_label.setText("画像Aを選択してください。2枚比較では画像Bも選択してください。")
            self._update_save_enabled()
            return
        if self.mode_combo.currentData() == "two_images" and not self.image_b_row.value():
            self.status_label.setText("2枚比較では画像Aと画像Bを選択してください。")
            self._update_save_enabled()
            return
        self.status_label.setText("プレビューを更新しています...")
        self._preview_timer.start()
        self._update_save_enabled()

    def _clear_previews(self):
        self.preview_a.clear_preview("読み込み中...")
        self.preview_b.clear_preview("読み込み中...")
        self.preview_diff.clear_preview("差分を計算しています...")

    def _has_required_inputs(self):
        return bool(self.image_a_row.value())

    def _comparison_params(self):
        image_a = self.image_a_row.value()
        mode = self.mode_combo.currentData()
        image_b = self.image_b_row.value() if mode == "two_images" else image_a
        return {
            "image_a_path": image_a,
            "image_b_path": image_b,
            "mode": mode,
            "channel_mode": self.channel_mode_combo.currentData(),
            "space_a": self.space_a_combo.currentData(),
            "space_b": self.space_b_combo.currentData(),
            "channel_a": self.channel_a_combo.currentData(),
            "channel_b": self.channel_b_combo.currentData(),
            "absolute": self.absolute_check.isChecked(),
            "amplification": self.amp_spin.value(),
        }

    def _start_preview(self):
        generation = self._generation
        params = self._comparison_params()
        task = BackgroundTask(
            _preview_worker, params, generation,
            parent=self, workload="interactive",
        )
        task._channel_difference_generation = generation
        self._preview_tasks.add(task)
        task.progress.connect(self.status_label.setText)
        task.finished_ok.connect(lambda result, task=task: self._preview_finished(task, result))
        task.failed.connect(lambda message, detail, task=task: self._preview_failed(task, message, detail))
        task.start()

    def _preview_finished(self, task, payload):
        self._preview_tasks.discard(task)
        if not payload or payload.get("generation") != self._generation:
            return
        result = payload["result"]
        self.preview_a.set_preview(
            payload["images"]["image_a"],
            self._preview_title("A", result["space_a"], result["channels_a"], result["channel_mode"]),
        )
        self.preview_b.set_preview(
            payload["images"]["image_b"],
            self._preview_title("B", result["space_b"], result["channels_b"], result["channel_mode"]),
        )
        self.preview_diff.set_preview(
            payload["images"]["difference"], self._difference_title(result),
        )
        self._preview_result = result
        self._last_preview_params = self._comparison_params()
        width, height = result["size"]
        self.status_label.setText(
            f"プレビュー完了：{width}×{height} px　{self._pair_summary(result)}"
        )
        self.mark_file_workspace_ready()
        self._update_save_enabled()

    def _preview_failed(self, task, message, _detail):
        self._preview_tasks.discard(task)
        if getattr(task, "_channel_difference_generation", None) != self._generation:
            return
        if not self._has_required_inputs():
            return
        self._preview_result = None
        self._last_preview_params = None
        self.preview_a.clear_preview("プレビューできません")
        self.preview_b.clear_preview("プレビューできません")
        self.preview_diff.clear_preview("差分を計算できません")
        self.status_label.setText(str(message).splitlines()[0] or "画像を処理できませんでした。")
        self._update_save_enabled()

    @staticmethod
    def _preview_title(side, space, channels, channel_mode):
        selection = "全チャンネル" if channel_mode == "full" else f"{channels[0]}"
        return f"比較画像{side}　{space} / {selection}"

    @staticmethod
    def _pair_summary(result):
        pairs = zip(result["channels_a"], result["channels_b"])
        return "　".join(f"{left}↔{right}" for left, right in pairs)

    @classmethod
    def _difference_title(cls, result):
        mode = "絶対差分" if result["absolute"] else "符号付き差分"
        if result["channel_mode"] == "full":
            return f"差分結果　{mode}・各チャンネルをRGB表示"
        return f"差分結果　{mode}・{cls._pair_summary(result)}"

    def _save_settings(self):
        if self._restoring or not hasattr(self, "store"):
            return
        self._settings_timer.start()

    def _save_settings_now(self):
        if not hasattr(self, "store"):
            return
        try:
            self.store.update({
                **self._comparison_params(),
                "output_dir": self.output_row.value(),
            })
            self.store.save()
        except (AttributeError, RuntimeError):
            return

    def _update_save_enabled(self):
        ready = (
            self._preview_result is not None
            and self._last_preview_params == self._comparison_params()
            and bool(self.output_row.value())
            and not (self._save_task and self._save_task.is_running)
        )
        self.save_button.setEnabled(bool(ready))

    def _save_triplet(self):
        if self._preview_result is None or self._last_preview_params is None:
            return
        output_dir = self.output_row.value()
        if not output_dir:
            self.status_label.setText("保存先フォルダーを選択してください。")
            return
        params = dict(self._last_preview_params)
        self.settings_box.setEnabled(False)
        self.status_label.setText("差分画像3枚を保存しています...")
        task = BackgroundTask(
            save_comparison_triplet, params, output_dir,
            parent=self, workload="heavy_io",
        )
        self._save_task = task
        task.progress.connect(self.status_label.setText)
        task.finished_ok.connect(lambda paths, task=task: self._save_finished(task, paths))
        task.failed.connect(lambda message, detail, task=task: self._save_failed(task, message, detail))
        task.start()
        self._update_save_enabled()

    def _save_finished(self, task, paths):
        if self._save_task is task:
            self._save_task = None
        self.settings_box.setEnabled(True)
        self.status_label.setText("3枚を保存しました：" + " / ".join(os.path.basename(p) for p in paths))
        self._update_save_enabled()

    def _save_failed(self, task, message, _detail):
        if self._save_task is task:
            self._save_task = None
        self.settings_box.setEnabled(True)
        self.status_label.setText("保存できませんでした：" + str(message).splitlines()[0])
        self._update_save_enabled()

    def on_close(self):
        if self._save_task is not None and self._save_task.is_running:
            self.status_label.setText("保存が終わってからツールを閉じてください。")
            return False
        self._preview_timer.stop()
        for task in list(self._preview_tasks):
            task.cancel()
        self._settings_timer.stop()
        self._save_settings_now()
        return True


if __name__ == "__main__":
    raise SystemExit(run_standalone(ImageChannelDifferenceTool))
