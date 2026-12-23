# -*- coding: utf-8 -*-
"""画像のチャンネル変換、固定測点、直線走査、熱図、バッチ測定。"""
from __future__ import annotations

import math
import os
import re
import tempfile
from collections import defaultdict

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsSimpleTextItem,
    QGraphicsScene,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QMenu,
    QToolButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QGraphicsView,
    QHeaderView,
)

from core.file_workspace import join_path_text, split_path_text
from core.lazy import ensure_matplotlib
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.file_workspace import file_path_line
from core.widgets import hint_label
from core.worker import BackgroundTask
from tools.image_measurement_core import (
    TRANSFORMS,
    collect_image_paths,
    display_gray8,
    export_csv,
    export_excel,
    load_measurement_plane,
    measure_geometry,
    fixed_45_line,
    normalize_scan_line,
    render_heatmap,
    linear_fit,
    run_measurement_batch,
)

__all__ = ["ImageMeasurementTool"]

IMAGE_FILTER = "画像ファイル (*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp);;すべてのファイル (*.*)"
PREVIEW_LIMIT = (1200, 900)
SURFACE_LIMIT = (56, 56)
LINE_NUMBER_PATTERN = re.compile(r"^(L|H|V|D)(\d+)$")


def _next_line_name(items, prefix):
    numbers = []
    for item in items:
        match = LINE_NUMBER_PATTERN.fullmatch(str(item.get("name", "")))
        if match and match.group(1) == prefix:
            numbers.append(int(match.group(2)))
    return f"{prefix}{max(numbers, default=0) + 1:02d}"


def _renumber_line_items(items):
    counters = defaultdict(int)
    renamed = []
    for raw in items:
        item = dict(raw)
        match = LINE_NUMBER_PATTERN.fullmatch(str(item.get("name", "")))
        if match:
            prefix = match.group(1)
            counters[prefix] += 1
            item["name"] = f"{prefix}{counters[prefix]:02d}"
        renamed.append(item)
    return renamed


class _CompactPathRow(QWidget):
    changed = Signal(str)

    def __init__(self, label, mode, caption, file_filter=IMAGE_FILTER, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.caption = caption
        self.file_filter = file_filter
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.label = QLabel(label)
        self.label.setMinimumWidth(74)
        self.edit = file_path_line()
        self.edit.setMinimumHeight(32)
        self.edit.setProperty("inspectionsuite_multiple_paths", mode == "files")
        self.button = QPushButton("参照")
        self.button.setMinimumHeight(32)
        layout.addWidget(self.label)
        layout.addWidget(self.edit, 1)
        layout.addWidget(self.button)
        self.edit.textChanged.connect(self.changed.emit)
        self.button.clicked.connect(self._browse)

    def value(self):
        return self.edit.text().strip()

    def set_value(self, value):
        self.edit.setText(str(value or ""))

    def _browse(self):
        if self.mode == "folder":
            value = QFileDialog.getExistingDirectory(self, self.caption, self.value() or os.path.expanduser("~"))
        else:
            value, _ = QFileDialog.getOpenFileName(
                self, self.caption, self.value() or os.path.expanduser("~"), self.file_filter
            )
        if value:
            self.set_value(value)


def _qimage_from_array(array):
    from PIL import Image

    image = array if isinstance(array, Image.Image) else Image.fromarray(array)
    if image.mode == "L":
        image = image.convert("RGB")
    rgb = image.convert("RGB")
    return QImage(rgb.tobytes(), rgb.width, rgb.height, rgb.width * 3,
                  QImage.Format_RGB888).copy()


def _preview_cache_key(path, transform):
    stat = os.stat(path)
    return (os.path.normcase(os.path.realpath(path)), int(stat.st_size), int(stat.st_mtime_ns),
            str(transform).upper())


def _scale_ticks(low, high, color_step=0.0):
    low, high = float(low), float(high)
    if color_step > 0:
        ticks = [low]
        step = float(color_step)
        value = math.ceil(low / step - 1e-12) * step
        if value <= low + 1e-8:
            value += step
        while value < high - 1e-8:
            ticks.append(value)
            value += step
        if high - ticks[-1] > 1e-8:
            ticks.append(high)
        return ticks
    return [low + (high - low) * index / 4 for index in range(5)]


class _HeatScaleLegend(QWidget):
    """Compact image scale whose colors match the rendered 2D heatmap."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(74)
        self.setMaximumWidth(92)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self._image = QImage()
        self._low, self._high = 0.0, 100.0
        self._step = 0.0
        self._unit = "値"

    def set_scale(self, transform, low, high, gamma, color_step, display_mode):
        import numpy as np

        transform = str(transform).upper()
        metadata = TRANSFORMS[transform]
        if str(display_mode) == "gray":
            low, high = float(metadata["minimum"]), float(metadata["maximum"])
            gamma, palette = 1.0, "gray"
        else:
            low, high = float(low), float(high)
            palette = "thermal"
        if high <= low:
            self._image = QImage()
            self.update()
            return
        self._low, self._high = low, high
        self._step = max(0.0, float(color_step))
        self._unit = str(metadata["unit"])
        samples = np.linspace(high, low, 256, dtype=np.float32).reshape(256, 1)
        rendered = render_heatmap(
            samples, transform, low, high, gamma, palette=palette, color_step=self._step,
        )
        self._image = _qimage_from_array(rendered)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setPen(QColor("#26384A"))
        painter.drawText(QRect(0, 2, self.width(), 18), Qt.AlignHCenter | Qt.AlignVCenter, self._unit)
        top, bottom = 25, max(26, self.height() - 21)
        bar = QRect(5, top, 17, max(1, bottom - top))
        if not self._image.isNull():
            painter.drawImage(bar, self._image)
        painter.setPen(QPen(QColor("#7A8794"), 1))
        painter.drawRect(bar)
        ticks = _scale_ticks(self._low, self._high, self._step)
        label_indices = set()
        if len(ticks) <= 9:
            label_indices.update(range(len(ticks)))
        else:
            label_indices.update(round(index * (len(ticks) - 1) / 8) for index in range(9))
        span = max(1e-12, self._high - self._low)
        for index, value in enumerate(ticks):
            y = round(top + (self._high - value) / span * (bottom - top))
            painter.setPen(QPen(QColor("#4B5966"), 1))
            painter.drawLine(22, y, 27, y)
            if index in label_indices:
                painter.setPen(QColor("#334155"))
                label = f"{value:.0f}" if abs(value - round(value)) < 1e-7 else f"{value:.1f}"
                painter.drawText(QRect(29, y - 8, max(1, self.width() - 30), 16),
                                 Qt.AlignLeft | Qt.AlignVCenter, label)
        painter.end()


def _preview_render_job(report, base, transform, low, high, gamma, display_mode, overlay, color_step=0.0):
    import numpy as np

    if report.cancelled:
        return {"cancelled": True}
    preview_values = np.asarray(base["preview_values"], dtype=np.float32)
    display_qimage = None
    if display_mode != "surface":
        if display_mode == "heatmap":
            display = render_heatmap(preview_values, transform, low, high, gamma, color_step=color_step)
        elif display_mode == "gray" and color_step > 0:
            metadata = TRANSFORMS[str(transform).upper()]
            display = render_heatmap(
                preview_values, transform, metadata["minimum"], metadata["maximum"],
                1.0, palette="gray", color_step=color_step,
            )
        else:
            display = display_gray8(preview_values, transform)
        from PIL import Image

        display_image = Image.fromarray(display)
        if overlay:
            original = base["original_preview"]
            if original.size != display_image.size:
                original = original.resize(display_image.size, Image.Resampling.LANCZOS)
            else:
                original = original.copy()
            display_image = Image.blend(original, display_image.convert("RGB"), 0.55)
        display_qimage = _qimage_from_array(display_image)
    if report.cancelled:
        return {"cancelled": True}
    result = dict(base)
    result["transformed"] = display_qimage
    return result


def _preview_job(report, path, transform, cache_key, low, high, gamma, display_mode, overlay, color_step=0.0):
    import numpy as np
    from PIL import Image, ImageOps

    plane, info = load_measurement_plane(path, transform, report)
    report("画像のプレビューを作成中...")
    with Image.open(path) as source:
        oriented = ImageOps.exif_transpose(source)
        oriented.thumbnail(PREVIEW_LIMIT, Image.Resampling.LANCZOS)
        if "A" in oriented.getbands():
            rgba = oriented.convert("RGBA")
            original = Image.new("RGB", rgba.size, (255, 255, 255))
            original.paste(rgba, mask=rgba.getchannel("A"))
        else:
            original = oriented.convert("RGB")
        original_qimage = _qimage_from_array(original)
    preview_plane = Image.fromarray(plane, mode="F")
    preview_plane.thumbnail(PREVIEW_LIMIT, Image.Resampling.LANCZOS)
    preview_values = np.asarray(preview_plane, dtype=np.float32).copy()
    surface_plane = Image.fromarray(preview_values, mode="F")
    surface_plane.thumbnail(SURFACE_LIMIT, Image.Resampling.LANCZOS)
    surface_values = np.asarray(surface_plane, dtype=np.float32).copy()
    stats = {
        "mean": float(np.mean(plane, dtype=np.float64)),
        "stddev": float(np.std(plane, ddof=0, dtype=np.float64)),
        "minimum": float(np.min(plane)),
        "maximum": float(np.max(plane)),
    }
    del plane
    if report.cancelled:
        return {"cancelled": True}
    base = {"path": path, "info": info, "original": original_qimage, "original_preview": original,
            "preview_values": preview_values, "surface": surface_values,
            "stats": stats, "transform": transform, "cache_key": cache_key}
    return _preview_render_job(report, base, transform, low, high, gamma, display_mode, overlay, color_step)


def _batch_job(report, source, recipe, output_dir, save_heatmaps):
    if source.get("mode") == "folder":
        report("画像フォルダーを検索中...")
        paths = collect_image_paths((), source.get("folder", ""), bool(source.get("recursive", True)))
    else:
        paths = collect_image_paths(source.get("paths", ()))
    return run_measurement_batch(report, paths, recipe, output_dir, save_heatmaps)


def _save_heatmap_job(report, path, target, transform, low, high, gamma, color_step=0.0):
    from pathlib import Path
    from PIL import Image

    plane, _info = load_measurement_plane(path, transform, report)
    report("熱図を保存中...")
    image = Image.fromarray(render_heatmap(plane, transform, low, high, gamma, color_step=color_step))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".image_heatmap_", suffix=".png", dir=str(target.parent))
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        image.save(temporary, format="PNG")
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return str(target)


def _export_excel_job(_report, result, path):
    return export_excel(result, path)


def _export_csv_job(_report, result, path):
    return export_csv(result, path)


class _MeasureCanvas(QGraphicsView):
    """Image view with original-pixel coordinate selection and reusable overlays."""
    geometry_changed = Signal(list)
    geometry_selected = Signal(int)

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setMinimumSize(140, 120)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setBackgroundBrush(QColor("#E9EFF5"))
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self._image_item: QGraphicsPixmapItem | None = None
        self._overlay_items = []
        self._preview = None
        self._original_size = (0, 0)
        self._geometry = []
        self._geometry_mode = "area"
        self._coordinate_mode = "normalized"
        self._interaction_mode = "draw"
        self._line_draw_mode = "axis"
        self._selected_index = -1
        self._drawing_start = None
        self._temp_item = None
        self._drag_start = None
        self._drag_origin = None
        self._drag_handle = None
        self.setToolTip(title)

    def set_image(self, image, original_size):
        self.scene.clear()
        self._overlay_items.clear()
        self._drag_handle = None
        self._drag_start = None
        self._drag_origin = None
        self._image_item = None
        self._preview = image
        self._original_size = tuple(original_size or (0, 0))
        if image is None or image.isNull() or min(self._original_size) <= 0:
            self.scene.setSceneRect(QRectF(0, 0, 1, 1))
            self._geometry = []
            self.viewport().update()
            return
        self._image_item = self.scene.addPixmap(QPixmap.fromImage(image))
        sx = self._original_size[0] / max(1, image.width())
        sy = self._original_size[1] / max(1, image.height())
        self._image_item.setTransform(QTransform.fromScale(sx, sy))
        self._image_item.setZValue(0)
        self.scene.setSceneRect(QRectF(0, 0, self._original_size[0], self._original_size[1]))
        self.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
        self._redraw_geometry()

    def set_line_draw_mode(self, mode):
        self._line_draw_mode = str(mode or "axis")

    def set_geometry(self, mode, items, coordinate_mode, selected_index=-1):
        self._geometry_mode = str(mode)
        self._coordinate_mode = str(coordinate_mode)
        self._geometry = [dict(item) for item in items]
        if self._geometry_mode == "lines" and min(self._original_size) > 0:
            self._geometry = [self._axis_aligned_item(item) for item in self._geometry]
        self._selected_index = int(selected_index) if 0 <= int(selected_index) < len(self._geometry) else -1
        self._redraw_geometry()

    def _axis_aligned_item(self, item, coordinate_mode=None):
        coordinate_mode = str(coordinate_mode or self._coordinate_mode)
        item = dict(item)
        width, height = self._original_size
        if coordinate_mode == "normalized":
            for key in ("x0", "x1"):
                if key in item:
                    item[key] = float(item[key]) * max(1, width)
            for key in ("y0", "y1"):
                if key in item:
                    item[key] = float(item[key]) * max(1, height)
        item = normalize_scan_line(item)
        if coordinate_mode == "normalized":
            for key in ("x0", "x1"):
                if key in item:
                    item[key] = float(item[key]) / max(1, width)
            for key in ("y0", "y1"):
                if key in item:
                    item[key] = float(item[key]) / max(1, height)
        return item

    @staticmethod
    def _axis_snap_point(start, end):
        dx, dy = end.x() - start.x(), end.y() - start.y()
        if abs(dx) >= abs(dy):
            return QPointF(end.x(), start.y())
        return QPointF(start.x(), end.y())

    def set_selection_mode(self, mode, interaction_mode="draw"):
        self._geometry_mode = str(mode)
        self._interaction_mode = str(interaction_mode)
        self._drag_start = None
        self._drag_origin = None
        self._drag_handle = None
        if not self._image_item:
            self.setCursor(Qt.ArrowCursor)
        elif self._interaction_mode == "edit":
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.CrossCursor)

    @property
    def selected_index(self):
        return self._selected_index

    def _to_scene_values(self, item):
        width, height = self._original_size
        item = dict(item)
        if self._coordinate_mode == "normalized":
            for key in ("x", "x0", "x1", "width"):
                if key in item:
                    item[key] = float(item[key]) * width
            for key in ("y", "y0", "y1", "height"):
                if key in item:
                    item[key] = float(item[key]) * height
        return item

    def _from_scene_point(self, x, y):
        width, height = self._original_size
        x = max(0.0, min(float(width - 1), float(x)))
        y = max(0.0, min(float(height - 1), float(y)))
        if self._coordinate_mode == "normalized":
            return x / max(1, width), y / max(1, height)
        return x, y

    def _from_scene_values(self, item):
        width, height = self._original_size
        item = dict(item)
        if self._coordinate_mode == "normalized":
            for key in ("x", "x0", "x1", "width"):
                if key in item:
                    item[key] = float(item[key]) / max(1, width)
            for key in ("y", "y0", "y1", "height"):
                if key in item:
                    item[key] = float(item[key]) / max(1, height)
        return item

    def _hit_test(self, point):
        scale = max(0.001, abs(float(self.viewportTransform().m11())))
        tolerance = 10.0 / scale
        for index in range(len(self._geometry) - 1, -1, -1):
            item = self._to_scene_values(self._geometry[index])
            if self._geometry_mode == "area":
                rect = QRectF(float(item["x"]), float(item["y"]),
                              float(item["width"]), float(item["height"])).normalized()
                if rect.contains(point):
                    return index
            elif self._geometry_mode == "points":
                distance = math.hypot(point.x() - float(item["x"]), point.y() - float(item["y"]))
                if distance <= max(tolerance, self._original_size[0] / 200.0):
                    return index
            elif self._geometry_mode == "lines":
                x0, y0, x1, y1 = (float(item[key]) for key in ("x0", "y0", "x1", "y1"))
                dx, dy = x1 - x0, y1 - y0
                length2 = dx * dx + dy * dy
                if length2 <= 1e-12:
                    distance = math.hypot(point.x() - x0, point.y() - y0)
                else:
                    ratio = max(0.0, min(1.0, ((point.x() - x0) * dx + (point.y() - y0) * dy) / length2))
                    distance = math.hypot(point.x() - (x0 + ratio * dx), point.y() - (y0 + ratio * dy))
                if distance <= tolerance:
                    return index
        return -1

    def _line_handle_at(self, point, index):
        if self._geometry_mode != "lines" or index < 0 or index >= len(self._geometry):
            return None
        item = self._to_scene_values(self._geometry[index])
        scale = max(0.001, abs(float(self.viewportTransform().m11())))
        tolerance = 12.0 / scale
        handles = []
        for handle, x_key, y_key in (("start", "x0", "y0"), ("end", "x1", "y1")):
            distance = math.hypot(point.x() - float(item[x_key]), point.y() - float(item[y_key]))
            handles.append((distance, handle))
        distance, handle = min(handles)
        return handle if distance <= tolerance else None

    @staticmethod
    def _resize_line_endpoint(item, point, handle, width, height):
        """Move one endpoint while preserving axis or fixed-diagonal constraints."""
        x_key, y_key = ("x0", "y0") if handle == "start" else ("x1", "y1")
        other_x_key, other_y_key = ("x1", "y1") if handle == "start" else ("x0", "y0")
        anchor_x, anchor_y = float(item[other_x_key]), float(item[other_y_key])
        line_type = str(item.get("line_type") or "axis")

        if line_type in ("diagonal_up", "diagonal_down"):
            root_two = math.sqrt(2.0)
            ux, uy = 1.0 / root_two, (1.0 if line_type == "diagonal_down" else -1.0) / root_two
            candidates = ((-anchor_x / ux, (width - 1 - anchor_x) / ux),
                          (-anchor_y / uy, (height - 1 - anchor_y) / uy))
            low = max(min(pair) for pair in candidates)
            high = min(max(pair) for pair in candidates)
            if handle == "start":
                high = min(high, -1.0)
            else:
                low = max(low, 1.0)
            if low > high:
                return item
            amount = (point.x() - anchor_x) * ux + (point.y() - anchor_y) * uy
            amount = max(low, min(high, amount))
            item[x_key], item[y_key] = anchor_x + amount * ux, anchor_y + amount * uy
            return item

        if line_type == "free":
            item[x_key] = max(0.0, min(float(width - 1), point.x()))
            item[y_key] = max(0.0, min(float(height - 1), point.y()))
            return item

        x0, x1 = float(item["x0"]), float(item["x1"])
        y0, y1 = float(item["y0"]), float(item["y1"])
        if abs(x1 - x0) >= abs(y1 - y0):
            direction = 1.0 if float(item[x_key]) >= anchor_x else -1.0
            maximum = (width - 1 - anchor_x) if direction > 0 else anchor_x
            if maximum < 1.0:
                return item
            amount = max(1.0, min(maximum, (point.x() - anchor_x) * direction))
            item[x_key], item[y_key] = anchor_x + amount * direction, anchor_y
        else:
            direction = 1.0 if float(item[y_key]) >= anchor_y else -1.0
            maximum = (height - 1 - anchor_y) if direction > 0 else anchor_y
            if maximum < 1.0:
                return item
            amount = max(1.0, min(maximum, (point.y() - anchor_y) * direction))
            item[x_key], item[y_key] = anchor_x, anchor_y + amount * direction
        return item

    def _move_selected(self, point):
        if self._selected_index < 0 or not self._drag_origin:
            return
        width, height = self._original_size
        dx = point.x() - self._drag_start.x()
        dy = point.y() - self._drag_start.y()
        item = self._to_scene_values(self._drag_origin[self._selected_index])
        if self._geometry_mode == "area":
            item["x"] = max(0.0, min(float(width) - float(item["width"]), float(item["x"]) + dx))
            item["y"] = max(0.0, min(float(height) - float(item["height"]), float(item["y"]) + dy))
        elif self._geometry_mode == "points":
            item["x"] = max(0.0, min(float(width - 1), float(item["x"]) + dx))
            item["y"] = max(0.0, min(float(height - 1), float(item["y"]) + dy))
        elif self._geometry_mode == "lines":
            if self._drag_handle in ("start", "end"):
                item = self._resize_line_endpoint(item, point, self._drag_handle, width, height)
            else:
                x0, x1 = float(item["x0"]), float(item["x1"])
                y0, y1 = float(item["y0"]), float(item["y1"])
                dx = max(-min(x0, x1), min(float(width - 1) - max(x0, x1), dx))
                dy = max(-min(y0, y1), min(float(height - 1) - max(y0, y1), dy))
                item["x0"], item["x1"] = x0 + dx, x1 + dx
                item["y0"], item["y1"] = y0 + dy, y1 + dy
        self._geometry[self._selected_index] = self._from_scene_values(item)
        self._redraw_geometry()

    def _redraw_geometry(self):
        if self._image_item is None:
            return
        for item in self._overlay_items:
            self.scene.removeItem(item)
        self._overlay_items.clear()
        colors = {"area": QColor("#00A6FF"), "points": QColor("#FFCB3D"), "lines": QColor("#FF4D4F")}
        for index, raw in enumerate(self._geometry, 1):
            selected = index - 1 == self._selected_index
            pen = QPen(QColor("#00C853") if selected else colors.get(self._geometry_mode, QColor("#00A6FF")),
                       max(3.0 if selected else 2.0, self._original_size[0] / 1000.0))
            pen.setCosmetic(True)
            item = self._to_scene_values(raw)
            if self._geometry_mode == "area":
                x, y, w, h = (float(item[k]) for k in ("x", "y", "width", "height"))
                overlay = QGraphicsRectItem(QRectF(x, y, w, h))
                overlay.setPen(pen)
                overlay.setBrush(QBrush(QColor(0, 166, 255, 24)))
                overlay.setZValue(5)
                self.scene.addItem(overlay)
                self._overlay_items.append(overlay)
            elif self._geometry_mode == "points":
                x, y = float(item["x"]), float(item["y"])
                size = max(8.0, self._original_size[0] / 100.0)
                overlay = QGraphicsEllipseItem(QRectF(x - size / 2, y - size / 2, size, size))
                overlay.setPen(pen)
                overlay.setBrush(QBrush(QColor(255, 203, 61, 100)))
                overlay.setZValue(5)
                self.scene.addItem(overlay)
                self._overlay_items.append(overlay)
            elif self._geometry_mode == "lines":
                overlay = QGraphicsLineItem(float(item["x0"]), float(item["y0"]),
                                            float(item["x1"]), float(item["y1"]))
                overlay.setPen(pen)
                overlay.setZValue(5)
                self.scene.addItem(overlay)
                self._overlay_items.append(overlay)
                line_name = str(raw.get("name") or f"測定{index}")
                x0, y0, x1, y1 = (float(item[key]) for key in ("x0", "y0", "x1", "y1"))
                scale = max(0.001, abs(float(self.viewportTransform().m11())))
                if selected:
                    radius = 7.0 / scale
                    handle_pen = QPen(QColor("#FFFFFF"), 1.5)
                    handle_pen.setCosmetic(True)
                    for x, y in ((x0, y0), (x1, y1)):
                        handle_item = QGraphicsEllipseItem(QRectF(x - radius, y - radius,
                                                                 radius * 2, radius * 2))
                        handle_item.setPen(handle_pen)
                        handle_item.setBrush(QBrush(QColor("#00897B")))
                        handle_item.setZValue(8)
                        self.scene.addItem(handle_item)
                        self._overlay_items.append(handle_item)
                screen_step = 16.0 / scale
                if abs(x1 - x0) >= abs(y1 - y0):
                    label_x = min(x0, x1) + (4.0 + (index % 3) * 22.0) / scale
                    label_y = y0 + 4.0 / scale
                else:
                    label_x = x0 + (4.0 + (index % 2) * 26.0) / scale
                    label_y = min(y0, y1) + (index % 3) * screen_step
                label = QGraphicsSimpleTextItem(line_name)
                font = QFont()
                font.setPointSize(9)
                font.setBold(selected)
                label.setFont(font)
                label.setBrush(QBrush(QColor("#FFFFFF")))
                label.setPen(QPen(QColor("#172033"), 2.5))
                label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
                label.setPos(label_x, label_y)
                label.setZValue(7)
                self.scene.addItem(label)
                self._overlay_items.append(label)

    def _scene_point(self, event):
        point = self.mapToScene(event.position().toPoint())
        width, height = self._original_size
        return QPointF(max(0.0, min(width - 1, point.x())), max(0.0, min(height - 1, point.y())))

    def mousePressEvent(self, event):  # noqa: N802
        if self._image_item is not None and event.button() == Qt.LeftButton:
            point = self._scene_point(event)
            if self._interaction_mode == "edit":
                self._selected_index = self._hit_test(point)
                self._drag_handle = self._line_handle_at(point, self._selected_index)
                self._redraw_geometry()
                self.geometry_selected.emit(self._selected_index)
                if self._selected_index >= 0:
                    self._drag_start = point
                    self._drag_origin = [dict(item) for item in self._geometry]
                    self.setCursor(Qt.ClosedHandCursor)
                event.accept()
                return
            if self._geometry_mode == "points":
                x, y = self._from_scene_point(point.x(), point.y())
                items = list(self._geometry)
                items.append({"name": f"P{len(items) + 1:02d}", "x": x, "y": y})
                self._geometry = items
                self._selected_index = len(items) - 1
                self._redraw_geometry()
                self.geometry_selected.emit(self._selected_index)
                self.geometry_changed.emit(items)
                event.accept()
                return
            self._drawing_start = point
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._drag_start is not None and self._interaction_mode == "edit":
            self._move_selected(self._scene_point(event))
            event.accept()
            return
        if self._drawing_start is not None:
            end = self._scene_point(event)
            if self._geometry_mode == "lines" and self._line_draw_mode == "axis":
                end = self._axis_snap_point(self._drawing_start, end)
            if self._temp_item is not None:
                self.scene.removeItem(self._temp_item)
            color = QColor("#00A6FF" if self._geometry_mode == "area" else "#FF4D4F")
            pen = QPen(color, 2, Qt.DashLine)
            if self._geometry_mode == "area":
                self._temp_item = QGraphicsRectItem(QRectF(self._drawing_start, end).normalized())
                self._temp_item.setPen(pen)
                self._temp_item.setBrush(QBrush(QColor(0, 166, 255, 20)))
            else:
                self._temp_item = QGraphicsLineItem(self._drawing_start.x(), self._drawing_start.y(), end.x(), end.y())
                self._temp_item.setPen(pen)
            self._temp_item.setZValue(8)
            self.scene.addItem(self._temp_item)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._drag_start is not None and event.button() == Qt.LeftButton:
            self._drag_start = None
            self._drag_origin = None
            self._drag_handle = None
            self.setCursor(Qt.OpenHandCursor)
            self.geometry_changed.emit([dict(item) for item in self._geometry])
            event.accept()
            return
        if self._drawing_start is not None and event.button() == Qt.LeftButton:
            start, end = self._drawing_start, self._scene_point(event)
            if self._geometry_mode == "lines" and self._line_draw_mode == "axis":
                end = self._axis_snap_point(start, end)
            self._drawing_start = None
            if self._temp_item is not None:
                self.scene.removeItem(self._temp_item)
                self._temp_item = None
            items = list(self._geometry)
            if self._geometry_mode == "area" and abs(start.x() - end.x()) > 2 and abs(start.y() - end.y()) > 2:
                x, y = self._from_scene_point(min(start.x(), end.x()), min(start.y(), end.y()))
                x2, y2 = self._from_scene_point(max(start.x(), end.x()), max(start.y(), end.y()))
                items.append({"name": f"ROI{len(items) + 1:02d}", "x": x, "y": y,
                              "width": x2 - x, "height": y2 - y})
            elif self._geometry_mode == "lines" and math.hypot(end.x() - start.x(), end.y() - start.y()) > 2:
                x0, y0 = self._from_scene_point(start.x(), start.y())
                x1, y1 = self._from_scene_point(end.x(), end.y())
                items.append({"name": _next_line_name(items, "L"), "line_type": self._line_draw_mode,
                              "x0": x0, "y0": y0, "x1": x1, "y1": y1})
            if items != self._geometry:
                self._geometry = items
                self._selected_index = len(items) - 1
                self._redraw_geometry()
                self.geometry_selected.emit(self._selected_index)
                self.geometry_changed.emit(items)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._image_item is not None:
            self.fitInView(self.scene.sceneRect(), Qt.KeepAspectRatio)
            self._redraw_geometry()


class _PlotPane(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.message = QLabel("一括測定後にグラフを表示します。")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setStyleSheet("color:#718096")
        layout.addWidget(self.message, 1)
        self.fit_info = QLabel("")
        self.fit_info.setWordWrap(True)
        self.fit_info.setStyleSheet("color:#334155; padding:4px; background:#F1F5F9; border-radius:4px")
        self.fit_info.hide()
        layout.addWidget(self.fit_info)
        self.figure = None
        self.canvas = None
        self._layout = layout

    def ensure_chart(self):
        if self.canvas is not None:
            return True
        if not ensure_matplotlib():
            return False
        from core import lazy
        self.figure = lazy.Figure(figsize=(8, 4), tight_layout=True)
        self.canvas = lazy.FigureCanvas(self.figure)
        self._layout.removeWidget(self.message)
        self.message.hide()
        self._layout.addWidget(self.canvas, 1)
        return True

    def plot(self, result, chart_kind="scatter", mode="image_series", selected_image="", source="summary",
             selected_line="", profile_count=1, selected_lines=None, show_fit_lines=True,
             fit_segments=None):
        # Keep the previous private call shape working for existing embedders/tests.
        if mode in ("batch", "profile"):
            source, mode = ("summary", "image_series") if mode == "batch" else ("profile", "image_positions")
        if not self.ensure_chart():
            self.message.show()
            self.message.setText("グラフ表示には matplotlib が必要です。")
            return
        self.figure.clear()
        axis = self.figure.add_subplot(111)
        summary = [row for row in result.get("summary_rows", []) if row.get("status") == "OK"]
        profiles = result.get("profile_rows", [])
        groups = defaultdict(list)
        fit_notes = []
        x_label, y_label = "画像順", "測定平均値"
        if source == "profile":
            selected_image = str(selected_image or "")
            image_profiles = [row for row in profiles
                              if not selected_image or str(row.get("image", "")) == selected_image]
            line_names = list(dict.fromkeys(str(row.get("line", "測定線")) for row in image_profiles))
            selected_line = str(selected_line or (line_names[0] if line_names else ""))
            if selected_lines is None:
                # Preserve the old private call shape for embedders that still pass
                # a starting line and a contiguous display count.
                try:
                    start_index = line_names.index(selected_line)
                except ValueError:
                    start_index = 0
                    selected_line = line_names[0] if line_names else ""
                visible_lines = line_names[start_index:start_index + max(1, int(profile_count))]
            else:
                requested_lines = {str(name) for name in selected_lines}
                visible_lines = [name for name in line_names if name in requested_lines]
            selected_profiles = [row for row in image_profiles
                                 if str(row.get("line", "測定線")) in visible_lines]
            for row in selected_profiles:
                groups[(os.path.basename(str(row.get("image", ""))), row.get("line", "測定線"))].append(row)
            for index, ((image, line), rows) in enumerate(groups.items()):
                rows.sort(key=lambda item: float(item.get("distance_px", 0.0)))
                x = [float(item["distance_px"]) for item in rows if item.get("value") is not None]
                y = [float(item["value"]) for item in rows if item.get("value") is not None]
                if len(x) < 1:
                    continue
                label = f"{image} / {line}"
                if chart_kind == "hist":
                    axis.hist(y, bins=min(30, max(5, int(len(y) ** 0.5))), alpha=0.45, label=label)
                    continue
                if chart_kind == "line":
                    series = axis.plot(x, y, marker="o", markersize=2, linewidth=1, label=label)[0]
                    series_color = series.get_color()
                else:
                    series = axis.scatter(x, y, s=13, label=label)
                    colors = series.get_facecolors()
                    series_color = colors[0] if len(colors) else None
                if show_fit_lines:
                    ranges = list(fit_segments or []) or [(min(x), max(x))]
                    for segment_index, (range_start, range_end) in enumerate(ranges, start=1):
                        segment_samples = [(x_value, y_value) for x_value, y_value in zip(x, y)
                                           if float(range_start) <= x_value <= float(range_end)]
                        segment_x = [sample[0] for sample in segment_samples]
                        segment_y = [sample[1] for sample in segment_samples]
                        fit = linear_fit(segment_x, segment_y)
                        if fit["slope"] is None:
                            if fit_segments:
                                fit_notes.append(
                                    f"{image}/{line} [{range_start:g}–{range_end:g}px]: "
                                    "フィットに必要な異なるX座標が2点未満です。"
                                )
                            continue
                        fit_x = [min(segment_x), max(segment_x)]
                        fit_y = [fit["slope"] * value + fit["intercept"] for value in fit_x]
                        fit_label = f"{line} フィット {segment_index}" if fit_segments else f"{line} フィット"
                        axis.plot(fit_x, fit_y, linestyle="--", linewidth=1.5, alpha=0.9,
                                  color=series_color, label=fit_label if len(groups) <= 4 else None)
                        fit_notes.append(
                            f"{image}/{line} [{range_start:g}–{range_end:g}px]: "
                            f"y={fit['slope']:.4g}x{fit['intercept']:+.4g}, "
                            f"R²={fit['r_squared']:.4f}, n={len(segment_x)}"
                        )
            x_label, y_label = "走査距離 (px)", "測定値"
        elif mode == "image_positions":
            selected_image = str(selected_image or "")
            rows = [row for row in summary
                    if (not selected_image or str(row.get("image", "")) == selected_image)
                    and row.get("mean") is not None and row.get("x_px") is not None]
            rows.sort(key=lambda row: (float(row["x_px"]), str(row.get("measurement", ""))))
            groups["位置平均"] = rows
            x = [float(row["x_px"]) for row in rows]
            y = [float(row["mean"]) for row in rows]
            if chart_kind == "hist":
                if y:
                    axis.hist(y, bins=min(30, max(5, int(len(y) ** 0.5))), alpha=0.6)
                x_label, y_label = "位置平均の分布", "頻度"
            elif x:
                if chart_kind == "line":
                    series = axis.plot(x, y, marker="o", markersize=4, linewidth=1, label="位置平均")[0]
                    series_color = series.get_color()
                else:
                    series = axis.scatter(x, y, s=28, label="位置平均")
                    colors = series.get_facecolors()
                    series_color = colors[0] if len(colors) else "C0"
                if show_fit_lines:
                    fit = linear_fit(x, y)
                    if fit["slope"] is not None:
                        fit_x = [min(x), max(x)]
                        fit_y = [fit["slope"] * value + fit["intercept"] for value in fit_x]
                        axis.plot(fit_x, fit_y, linestyle="--", linewidth=1.8, color=series_color,
                                  label="X座標に対する線形フィット")
                        fit_notes.append(f"X座標(px): y={fit['slope']:.4g}x{fit['intercept']:+.4g}, "
                                         f"R²={fit['r_squared']:.4f}, n={fit['sample_count']}")
                    elif len(x) >= 2:
                        fit_notes.append(f"位置 {len(x)} 件のX座標が同一のため、線形フィットを計算できません。")
                    else:
                        fit_notes.append("線形フィットには異なるX座標の測定位置が2点以上必要です。")
                if len(rows) <= 24:
                    for row, x_value, y_value in zip(rows, x, y):
                        axis.annotate(str(row.get("measurement", "")), (x_value, y_value),
                                      xytext=(3, 3), textcoords="offset points", fontsize=7)
            x_label, y_label = "画像X座標 (px)", "測定平均値"
        else:
            image_order = {}
            for row in summary:
                image_order.setdefault(str(row.get("image", "")), len(image_order) + 1)
            for row in summary:
                groups[row.get("measurement", "測定")].append(row)
            for name, rows in list(groups.items())[:12]:
                samples = [row for row in rows if row.get("mean") is not None]
                x = [image_order[str(row.get("image", ""))] for row in samples]
                y = [float(row["mean"]) for row in samples]
                if chart_kind == "hist":
                    axis.hist(y, bins=min(30, max(5, int(len(y) ** 0.5))),
                              alpha=0.45, label=str(name))
                elif chart_kind == "line":
                    series = axis.plot(x, y, marker="o", markersize=3, linewidth=1, label=str(name))[0]
                    series_color = series.get_color()
                else:
                    series = axis.scatter(x, y, s=20, label=str(name))
                    colors = series.get_facecolors()
                    series_color = colors[0] if len(colors) else None
                if chart_kind != "hist" and show_fit_lines:
                    fit = linear_fit(x, y)
                    if fit["slope"] is not None:
                        fit_x = [min(x), max(x)]
                        fit_y = [fit["slope"] * value + fit["intercept"] for value in fit_x]
                        axis.plot(fit_x, fit_y, linestyle="--", linewidth=1.5, alpha=0.9,
                                  color=series_color,
                                  label=f"{name} フィット" if len(groups) <= 4 else None)
                        fit_notes.append(f"{name}: y={fit['slope']:.4g}x{fit['intercept']:+.4g}, "
                                         f"R²={fit['r_squared']:.4f}, n={fit['sample_count']}")
        if chart_kind == "hist":
            x_label, y_label = "測定値の分布", "頻度"
        axis.set_xlabel(x_label)
        axis.set_ylabel(y_label)
        axis.grid(True, alpha=0.25)
        if show_fit_lines and chart_kind != "hist" and fit_notes:
            self.fit_info.setText("線形フィット（点線）  •  " + "  |  ".join(fit_notes[:8]))
            self.fit_info.show()
        else:
            self.fit_info.hide()
        has_data = bool(groups and any(groups.values()))
        if not has_data:
            axis.text(0.5, 0.5, "選択条件に一致する測定結果がありません。",
                      transform=axis.transAxes, ha="center", va="center", color="#718096")
            self.fit_info.hide()
        if len(groups) > 1 or (groups and len(next(iter(groups.values()))) > 1):
            axis.legend(loc="best", fontsize=8)
        self.canvas.draw_idle()


class _SurfacePane(QWidget):
    """Small interactive 3D surface view; mouse drag rotates the surface."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        self.message = QLabel("3D表面図はチャンネル変換後に表示します。")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setStyleSheet("color:#718096")
        layout.addWidget(self.message, 1)
        self.figure = None
        self.canvas = None
        self.axis = None
        self.colorbar = None
        self.surface_collection = None
        self._layout = layout

    def ensure_chart(self):
        if self.canvas is not None:
            return True
        if not ensure_matplotlib():
            self.message.show()
            self.message.setText("3D表面図の表示には matplotlib が必要です。")
            return False
        from core import lazy

        self.figure = lazy.Figure(figsize=(7, 5), tight_layout=True)
        self.canvas = lazy.FigureCanvas(self.figure)
        self._layout.removeWidget(self.message)
        self.message.hide()
        self._layout.addWidget(self.canvas, 1)
        return True

    def plot(self, values, transform, image_size, low, high, gamma, color_step=0.0):
        import numpy as np

        if values is None or np.asarray(values).ndim != 2 or not values.size:
            self.clear()
            return
        if not self.ensure_chart():
            return
        self.message.hide()
        self.canvas.show()
        from matplotlib.colors import BoundaryNorm, ListedColormap, Normalize
        from matplotlib.ticker import FixedLocator

        values = np.asarray(values, dtype=np.float32)
        low, high, gamma = float(low), float(high), max(0.01, float(gamma))
        color_step = max(0.0, float(color_step))
        color_values = render_heatmap(values, transform, low, high, gamma, color_step=color_step)
        color_values = np.concatenate((color_values.astype(np.float32) / 255.0,
                                       np.ones((*values.shape, 1), dtype=np.float32)), axis=2)
        z_low, z_high = (float(value) for value in np.percentile(values, (2, 98)))
        if z_high - z_low <= 1e-8:
            padding = max(0.5, abs(z_low) * 0.01)
            z_low, z_high = z_low - padding, z_high + padding
        surface = np.clip(values, z_low, z_high)
        width, height = image_size
        x = np.linspace(0.0, max(0.0, width - 1.0), values.shape[1], dtype=np.float32)
        y = np.linspace(0.0, max(0.0, height - 1.0), values.shape[0], dtype=np.float32)
        grid_x, grid_y = np.meshgrid(x, y)
        if self.axis is None:
            axis = self.figure.add_subplot(111, projection="3d")
            view_elev, view_azim = 32, -128
        else:
            axis = self.axis
            view_elev, view_azim = float(axis.elev), float(axis.azim)
            axis.clear()
        self.surface_collection = axis.plot_surface(
            grid_x, grid_y, surface, facecolors=color_values, rstride=1, cstride=1,
            linewidth=0, antialiased=False, shade=False,
        )
        self.axis = axis
        axis.set_xlim(0, max(1, width - 1))
        axis.set_ylim(max(1, height - 1), 0)
        axis.set_zlim(z_low, z_high)
        axis.set_xlabel("X (px)", labelpad=3)
        axis.set_ylabel("Y (px)", labelpad=3)
        axis.set_zlabel(TRANSFORMS[transform]["unit"], labelpad=2)
        axis.set_title("熱図 3D表面（高さはP2–P98、ドラッグで回転）", pad=8)
        axis.view_init(elev=view_elev, azim=view_azim)
        axis.set_box_aspect((1.2, 1.0, 0.55))
        boundaries = _scale_ticks(low, high, color_step)
        if color_step > 0:
            samples = np.asarray(boundaries[:-1], dtype=np.float32).reshape(1, -1)
            colors = render_heatmap(samples, transform, low, high, gamma, color_step=color_step)[0]
            cmap = ListedColormap(colors.astype(np.float32) / 255.0)
            norm = BoundaryNorm(boundaries, cmap.N, clip=True)
        else:
            samples = np.linspace(low, high, 256, dtype=np.float32).reshape(1, -1)
            colors = render_heatmap(samples, transform, low, high, gamma)[0]
            cmap = ListedColormap(colors.astype(np.float32) / 255.0)
            norm = Normalize(vmin=low, vmax=high, clip=True)
        from matplotlib.cm import ScalarMappable
        scalar = ScalarMappable(norm=norm, cmap=cmap)
        scalar.set_array(values)
        if self.colorbar is None:
            self.colorbar = self.figure.colorbar(scalar, ax=axis, shrink=0.67, pad=0.12,
                                                 label=TRANSFORMS[transform]["unit"])
        else:
            self.colorbar.update_normal(scalar)
            self.colorbar.set_label(TRANSFORMS[transform]["unit"])
        if color_step > 0:
            label_ticks = boundaries if len(boundaries) <= 9 else [
                boundaries[round(index * (len(boundaries) - 1) / 8)] for index in range(9)
            ]
            self.colorbar.ax.yaxis.set_major_locator(FixedLocator(label_ticks))
            self.colorbar.ax.yaxis.set_minor_locator(FixedLocator(boundaries))
        else:
            self.colorbar.ax.yaxis.set_minor_locator(FixedLocator([]))
        self.canvas.draw_idle()

    def clear(self):
        self.message.setText("3D表面図は画像を読み込むと表示します。")
        self.message.show()
        if self.canvas is not None:
            self.canvas.hide()


class ImageMeasurementTool(ToolTab):
    TITLE = "画像明度測定"
    DESCRIPTION = "画像をチャンネル変換し、固定測点・直線走査・熱図・統計グラフで明度分布を測定します。"
    SETTINGS_FILE = "image_measurement_settings.json"

    def build(self):
        self.store = JsonStore(self.SETTINGS_FILE)
        saved = self.store.all()
        self._restoring = True
        self._preview_generation = 0
        self._preview_task = None
        self._batch_task = None
        self._heatmap_task = None
        self._export_task = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(220)
        self._preview_timer.timeout.connect(self._start_preview)
        self._settings_timer = QTimer(self)
        self._settings_timer.setSingleShot(True)
        self._settings_timer.setInterval(400)
        self._settings_timer.timeout.connect(self._save_settings)
        self._image_size = (0, 0)
        self._preview_path = ""
        self._preview_cache = None
        self._preview_stats = None
        self._result = {"summary_rows": [], "profile_rows": [], "heatmap_paths": []}
        self._graph_selected_lines = None
        self._graph_active_line = ""
        self._graph_available_lines = []
        self._graph_line_actions = {}
        self._show_fit_lines = True
        self._fit_segments = []
        self._geometry_by_mode = {"area": [], "points": [], "lines": []}
        self._selected_geometry_by_mode = {"area": -1, "points": -1, "lines": -1}
        self._surface_values = None
        self._reference_size = (0, 0)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)
        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        root.addWidget(description)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.setup_page = QWidget()
        self.result_page = QWidget()
        self.tabs.addTab(self.setup_page, "画像／測定条件")
        self.tabs.addTab(self.result_page, "集計／グラフ")
        self._build_setup_page(saved)
        self._build_result_page()
        self._connect_signals()
        self._restore(saved)
        self._restoring = False
        self._schedule_preview()

    def _build_setup_page(self, saved):
        root = QVBoxLayout(self.setup_page)
        root.setContentsMargins(2, 4, 2, 2)
        root.setSpacing(5)
        controls = QWidget()
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(4)

        source_row = QHBoxLayout()
        self.source_mode = QComboBox()
        self.source_mode.addItem("画像を選択", "files")
        self.source_mode.addItem("フォルダーを選択", "folder")
        self.image_row = _CompactPathRow("画像", "files", "測定画像を選択", IMAGE_FILTER)
        self.image_row.edit.setProperty("inspectionsuite_multiple_paths", True)
        self.multi_button = QPushButton("複数選択")
        self.multi_button.setMinimumHeight(34)
        self.folder_row = _CompactPathRow("フォルダー", "folder", "測定画像フォルダーを選択")
        self.recursive_check = QCheckBox("サブフォルダーも検索")
        self.recursive_check.setChecked(True)
        source_row.addWidget(QLabel("入力"))
        source_row.addWidget(self.source_mode)
        source_row.addWidget(self.image_row, 3)
        source_row.addWidget(self.multi_button)
        source_row.addWidget(self.folder_row, 2)
        source_row.addWidget(self.recursive_check)
        controls_layout.addLayout(source_row)

        recipe_row = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(140)
        self.save_preset_button = QPushButton("測定方案を保存")
        self.delete_preset_button = QPushButton("方案を削除")
        self.transform_combo = QComboBox()
        for key, item in TRANSFORMS.items():
            self.transform_combo.addItem(item["label"], key)
        self.transform_combo.setCurrentIndex(max(0, self.transform_combo.findData("LAB_L")))
        self.geometry_mode_combo = QComboBox()
        self.geometry_mode_combo.addItem("測定範囲（ROI）", "area")
        self.geometry_mode_combo.addItem("固定測点", "points")
        self.geometry_mode_combo.addItem("直線走査", "lines")
        self.coordinate_combo = QComboBox()
        self.coordinate_combo.addItem("画像サイズに追従", "normalized")
        self.coordinate_combo.addItem("固定ピクセル座標", "pixel")
        recipe_row.addWidget(QLabel("測定方案"))
        recipe_row.addWidget(self.preset_combo)
        recipe_row.addWidget(self.save_preset_button)
        recipe_row.addWidget(self.delete_preset_button)
        recipe_row.addSpacing(10)
        recipe_row.addWidget(QLabel("変換"))
        recipe_row.addWidget(self.transform_combo, 2)
        recipe_row.addWidget(QLabel("測定方法"))
        recipe_row.addWidget(self.geometry_mode_combo)
        recipe_row.addWidget(self.coordinate_combo)
        controls_layout.addLayout(recipe_row)

        sampling_row = QHBoxLayout()
        self.point_size = QSpinBox()
        self.point_size.setRange(1, 101)
        self.point_size.setSingleStep(2)
        self.point_size.setValue(5)
        self.point_size.setSuffix(" px")
        self.line_step = QSpinBox()
        self.line_step.setRange(1, 100)
        self.line_step.setValue(1)
        self.line_step.setSuffix(" px")
        self.line_width = QSpinBox()
        self.line_width.setRange(1, 101)
        self.line_width.setSingleStep(2)
        self.line_width.setValue(1)
        self.line_width.setSuffix(" px")
        self.line_count = QSpinBox()
        self.line_count.setRange(1, 101)
        self.line_count.setValue(11)
        self.line_count.setSuffix(" 本")
        self.heat_low = QDoubleSpinBox()
        self.heat_high = QDoubleSpinBox()
        self.heat_gamma = QDoubleSpinBox()
        self.heat_color_step = QSpinBox()
        self.heat_color_step.setRange(0, 255)
        self.heat_color_step.setValue(0)
        self.heat_color_step.setSpecialValueText("連続")
        self.heat_color_step.setSuffix(" 値")
        self.heat_color_step.setToolTip("0は連続表示です。5なら5値ごと、10なら10値ごとに色を切り替えます。")
        for spin in (self.heat_low, self.heat_high):
            spin.setDecimals(1)
            spin.setSingleStep(1.0)
            spin.setMinimumWidth(84)
        self.heat_gamma.setRange(0.2, 5.0)
        self.heat_gamma.setSingleStep(0.1)
        self.heat_gamma.setDecimals(1)
        self.heat_gamma.setValue(1.0)
        self.heat_display = QComboBox()
        self.heat_display.addItem("熱図（差異を強調）", "heatmap")
        self.heat_display.addItem("変換値グレースケール", "gray")
        self.heat_display.addItem("3D表面図（高さ＋色）", "surface")
        self.overlay_check = QCheckBox("元画像と重ねる")
        self.overlay_check.setChecked(False)
        for widget, text in ((self.point_size, "測点幅"), (self.line_step, "測線間隔"),
                             (self.line_width, "測線幅"), (self.line_count, "密集線")):
            sampling_row.addWidget(QLabel(text))
            sampling_row.addWidget(widget)
        sampling_row.addWidget(QLabel("表示下限"))
        sampling_row.addWidget(self.heat_low)
        sampling_row.addWidget(QLabel("上限"))
        sampling_row.addWidget(self.heat_high)
        sampling_row.addWidget(QLabel("γ"))
        sampling_row.addWidget(self.heat_gamma)
        sampling_row.addWidget(QLabel("色変化間隔"))
        sampling_row.addWidget(self.heat_color_step)
        sampling_row.addWidget(self.heat_display)
        sampling_row.addWidget(self.overlay_check)
        controls_layout.addLayout(sampling_row)

        geometry_row = QHBoxLayout()
        self.draw_hint = hint_label("追加：ドラッグで測線を描画。選択・移動：線上で平行移動、端点で長さと位置を調整。")
        self.interaction_mode_combo = QComboBox()
        self.interaction_mode_combo.addItem("位置を追加", "draw")
        self.interaction_mode_combo.addItem("選択・移動", "edit")
        self.geometry_combo = QComboBox()
        self.geometry_combo.setMinimumWidth(120)
        self.copy_geometry_button = QPushButton("位置を複製")
        self.delete_geometry_button = QPushButton("選択を削除")
        self.clear_geometry_button = QPushButton("全位置を削除")
        geometry_row.addWidget(self.draw_hint, 1)
        geometry_row.addWidget(self.interaction_mode_combo)
        geometry_row.addWidget(QLabel("位置"))
        geometry_row.addWidget(self.geometry_combo)
        geometry_row.addWidget(self.copy_geometry_button)
        geometry_row.addWidget(self.delete_geometry_button)
        geometry_row.addWidget(self.clear_geometry_button)
        controls_layout.addLayout(geometry_row)

        geometry_tools_row = QHBoxLayout()
        self.cross_button = QPushButton("上下左右の走査線")
        self.horizontal_button = QPushButton("水平密集線")
        self.vertical_button = QPushButton("垂直密集線")
        self.cross_button.setToolTip("配置範囲を基準に、上下左右へ伸びる4本の線を追加します。")
        self.horizontal_button.setToolTip("配置範囲の横幅全体に、指定本数の水平線を追加します。")
        self.vertical_button.setToolTip("配置範囲の高さ全体に、指定本数の垂直線を追加します。")
        self.line_region_combo = QComboBox()
        self.line_region_combo.addItem("画像全体", "full")
        self.line_region_combo.addItem("最後のROI", "roi")
        self.line_region_combo.setToolTip("一括配置する線の範囲です。画像全体を選ぶと、既存ROIに制限されません。")
        self.line_draw_mode_combo = QComboBox()
        self.line_draw_mode_combo.addItem("水平・垂直固定", "axis")
        self.line_draw_mode_combo.addItem("自由角度", "free")
        self.diagonal_direction_combo = QComboBox()
        self.diagonal_direction_combo.addItem("左上→右下 45°", "diagonal_down")
        self.diagonal_direction_combo.addItem("左下→右上 45°", "diagonal_up")
        self.diagonal_button = QPushButton("固定対角線を追加")
        self.diagonal_button.setToolTip("画像全体または最後のROIの中央に45°線を作成します。追加後は端点をドラッグして長さと位置を調整できます。")
        geometry_tools_row.addWidget(QLabel("一括配置"))
        geometry_tools_row.addWidget(self.cross_button)
        geometry_tools_row.addWidget(self.horizontal_button)
        geometry_tools_row.addWidget(self.vertical_button)
        geometry_tools_row.addSpacing(10)
        geometry_tools_row.addWidget(QLabel("配置範囲"))
        geometry_tools_row.addWidget(self.line_region_combo)
        geometry_tools_row.addSpacing(12)
        geometry_tools_row.addWidget(QLabel("手描き直線"))
        geometry_tools_row.addWidget(self.line_draw_mode_combo)
        geometry_tools_row.addWidget(self.diagonal_direction_combo)
        geometry_tools_row.addWidget(self.diagonal_button)
        geometry_tools_row.addStretch(1)
        controls_layout.addLayout(geometry_tools_row)

        output_row = QHBoxLayout()
        self.output_row = _CompactPathRow("出力フォルダー", "folder", "熱図の保存先を選択")
        self.save_heatmaps_check = QCheckBox("一括測定時に熱図も保存")
        self.save_heatmaps_check.setChecked(False)
        self.measure_button = QPushButton("測定実行")
        self.cancel_button = QPushButton("停止")
        self.cancel_button.setEnabled(False)
        self.save_heatmap_button = QPushButton("表示中の熱図を保存")
        for button in (self.measure_button, self.cancel_button, self.save_heatmap_button):
            button.setMinimumHeight(34)
        output_row.addWidget(self.output_row, 2)
        output_row.addWidget(self.save_heatmaps_check)
        output_row.addWidget(self.measure_button)
        output_row.addWidget(self.cancel_button)
        output_row.addWidget(self.save_heatmap_button)
        controls_layout.addLayout(output_row)

        top_scroll = QScrollArea()
        top_scroll.setWidgetResizable(True)
        top_scroll.setFrameShape(QScrollArea.NoFrame)
        top_scroll.setMaximumHeight(235)
        top_scroll.setWidget(controls)
        root.addWidget(top_scroll)

        preview_split = QSplitter(Qt.Horizontal)
        preview_split.setChildrenCollapsible(False)
        self.original_canvas = _MeasureCanvas("原画像")
        self.transformed_canvas = _MeasureCanvas("変換図／熱図")
        self.heat_scale = _HeatScaleLegend()
        self.heat_scale.hide()
        self.heatmap_view = QWidget()
        heatmap_layout = QHBoxLayout(self.heatmap_view)
        heatmap_layout.setContentsMargins(0, 0, 0, 0)
        heatmap_layout.setSpacing(2)
        heatmap_layout.addWidget(self.transformed_canvas, 1)
        heatmap_layout.addWidget(self.heat_scale)
        self.surface_pane = _SurfacePane()
        self.transformed_stack = QStackedWidget()
        self.transformed_stack.addWidget(self.heatmap_view)
        self.transformed_stack.addWidget(self.surface_pane)
        preview_split.addWidget(self.original_canvas)
        preview_split.addWidget(self.transformed_stack)
        preview_split.setSizes([1, 1])
        root.addWidget(preview_split, 1)
        self.preview_status = hint_label("画像を選択すると、変換図と熱図を自動表示します。")
        root.addWidget(self.preview_status)

    def _build_result_page(self):
        root = QVBoxLayout(self.result_page)
        root.setContentsMargins(2, 4, 2, 2)
        toolbar = QHBoxLayout()
        self.analysis_mode_combo = QComboBox()
        self.analysis_mode_combo.addItem("画像間推移（同一位置）", "image_series")
        self.analysis_mode_combo.addItem("画像内分布（複数位置）", "image_positions")
        self.graph_image_label = QLabel("対象画像")
        self.graph_image_combo = QComboBox()
        self.graph_image_combo.setMinimumWidth(150)
        self.graph_image_combo.setMaximumWidth(280)
        self.chart_source_label = QLabel("表示データ")
        self.chart_source = QComboBox()
        self.chart_source.addItem("位置統計（平均値）", "summary")
        self.chart_source.addItem("直線プロファイル", "profile")
        self.graph_line_label = QLabel("表示測線")
        self.graph_lines_button = QToolButton()
        self.graph_lines_button.setText("測定線 0/0")
        self.graph_lines_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.graph_lines_button.setPopupMode(QToolButton.InstantPopup)
        self.graph_lines_menu = QMenu(self.graph_lines_button)
        self.graph_lines_button.setMenu(self.graph_lines_menu)
        self.fit_lines_check = QCheckBox("フィット線")
        self.fit_lines_check.setChecked(True)
        self.fit_ranges_button = QPushButton("フィット区間：全体")
        self.fit_ranges_button.setMaximumWidth(150)
        self.chart_kind = QComboBox()
        self.chart_kind.addItem("散布図", "scatter")
        self.chart_kind.addItem("折れ線", "line")
        self.chart_kind.addItem("分布", "hist")
        self.result_table_toggle = QCheckBox("結果一覧を表示")
        self.result_table_toggle.setChecked(False)
        self.export_excel_button = QPushButton("Excel（表・散布図）")
        self.export_csv_button = QPushButton("CSV出力")
        toolbar.addWidget(QLabel("分析"))
        toolbar.addWidget(self.analysis_mode_combo)
        toolbar.addWidget(self.graph_image_label)
        toolbar.addWidget(self.graph_image_combo)
        toolbar.addWidget(self.chart_source_label)
        toolbar.addWidget(self.chart_source)
        toolbar.addWidget(self.graph_line_label)
        toolbar.addWidget(self.graph_lines_button)
        toolbar.addWidget(self.fit_lines_check)
        toolbar.addWidget(self.fit_ranges_button)
        toolbar.addWidget(QLabel("グラフ"))
        toolbar.addWidget(self.chart_kind)
        toolbar.addWidget(self.result_table_toggle)
        toolbar.addStretch(1)
        toolbar.addWidget(self.export_excel_button)
        toolbar.addWidget(self.export_csv_button)
        root.addLayout(toolbar)

        self.result_splitter = QSplitter(Qt.Vertical)
        self.result_splitter.setChildrenCollapsible(False)
        self.result_table = QTableWidget(0, 10)
        self.result_table.setHorizontalHeaderLabels(
            ["画像", "測定位置／線", "X座標 (px)", "平均", "標準偏差", "最小", "最大", "極差", "CV (%)", "状態"]
        )
        self.result_table.setAlternatingRowColors(True)
        self.result_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.result_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.result_table.horizontalHeader().setStretchLastSection(True)
        self.result_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.result_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.plot_pane = _PlotPane()
        self.result_splitter.addWidget(self.plot_pane)
        self.result_splitter.addWidget(self.result_table)
        self.result_splitter.setStretchFactor(0, 3)
        self.result_splitter.setStretchFactor(1, 1)
        self.result_splitter.setSizes([650, 300])
        root.addWidget(self.result_splitter, 1)
        self.result_table.hide()
        self.result_status = hint_label("測定結果はまだありません。")
        root.addWidget(self.result_status)
        self._update_graph_mode_controls()

    def _update_graph_mode_controls(self):
        positions_mode = self.analysis_mode_combo.currentData() == "image_positions"
        self.graph_image_label.setVisible(positions_mode)
        self.graph_image_combo.setVisible(positions_mode)
        self.chart_source_label.setVisible(positions_mode)
        self.chart_source.setVisible(positions_mode)
        profile_mode = positions_mode and self.chart_source.currentData() == "profile"
        self.graph_line_label.setVisible(profile_mode)
        self.graph_lines_button.setVisible(profile_mode)
        self._update_fit_control_visibility()
        if not positions_mode:
            self.chart_source.blockSignals(True)
            self.chart_source.setCurrentIndex(self.chart_source.findData("summary"))
            self.chart_source.blockSignals(False)
            self.chart_kind.setCurrentIndex(max(0, self.chart_kind.findData("line")))
        elif self.chart_source.currentData() == "summary":
            self.chart_kind.setCurrentIndex(max(0, self.chart_kind.findData("scatter")))
        else:
            self.chart_kind.setCurrentIndex(max(0, self.chart_kind.findData("line")))

    def _set_result_table_visible(self, visible):
        self.result_table.setVisible(bool(visible))
        if visible:
            QTimer.singleShot(0, lambda: self.result_splitter.setSizes([650, 300]))

    def _connect_signals(self):
        self.image_row.changed.connect(lambda _value: self._source_changed())
        self.folder_row.changed.connect(lambda _value: self._source_changed())
        self.source_mode.currentIndexChanged.connect(lambda _index: self._source_changed())
        self.recursive_check.toggled.connect(lambda _checked: self._schedule_settings())
        self.multi_button.clicked.connect(self._browse_multiple_images)
        self.transform_combo.currentIndexChanged.connect(self._transform_changed)
        self.geometry_mode_combo.currentIndexChanged.connect(self._geometry_mode_changed)
        self.interaction_mode_combo.currentIndexChanged.connect(self._interaction_mode_changed)
        self.coordinate_combo.currentIndexChanged.connect(self._coordinate_mode_changed)
        self.heat_low.valueChanged.connect(self._schedule_preview)
        self.heat_high.valueChanged.connect(self._schedule_preview)
        self.heat_gamma.valueChanged.connect(self._schedule_preview)
        self.heat_color_step.valueChanged.connect(self._schedule_preview)
        self.heat_display.currentIndexChanged.connect(self._display_mode_changed)
        self.overlay_check.toggled.connect(self._schedule_preview)
        self.point_size.valueChanged.connect(self._schedule_settings)
        self.line_step.valueChanged.connect(self._schedule_settings)
        self.line_width.valueChanged.connect(self._schedule_settings)
        self.line_count.valueChanged.connect(self._schedule_settings)
        self.preset_combo.currentIndexChanged.connect(self._preset_selected)
        self.save_preset_button.clicked.connect(self._save_preset)
        self.delete_preset_button.clicked.connect(self._delete_preset)
        self.geometry_combo.currentIndexChanged.connect(self._geometry_combo_selected)
        self.copy_geometry_button.clicked.connect(self._duplicate_selected_geometry)
        self.delete_geometry_button.clicked.connect(self._delete_selected_geometry)
        self.clear_geometry_button.clicked.connect(self._clear_geometry)
        self.cross_button.clicked.connect(self._add_cross_lines)
        self.horizontal_button.clicked.connect(lambda: self._add_parallel_lines("horizontal"))
        self.vertical_button.clicked.connect(lambda: self._add_parallel_lines("vertical"))
        self.line_draw_mode_combo.currentIndexChanged.connect(self._line_draw_mode_changed)
        self.line_region_combo.currentIndexChanged.connect(self._schedule_settings)
        self.diagonal_button.clicked.connect(self._add_fixed_diagonal)
        self.original_canvas.geometry_changed.connect(self._geometry_updated)
        self.transformed_canvas.geometry_changed.connect(self._geometry_updated)
        self.original_canvas.geometry_selected.connect(self._geometry_selected)
        self.transformed_canvas.geometry_selected.connect(self._geometry_selected)
        self.measure_button.clicked.connect(self._run_batch)
        self.cancel_button.clicked.connect(self._cancel_batch)
        self.save_heatmap_button.clicked.connect(self._save_current_heatmap)
        self.export_excel_button.clicked.connect(self._export_excel)
        self.export_csv_button.clicked.connect(self._export_csv)
        self.analysis_mode_combo.currentIndexChanged.connect(self._graph_mode_changed)
        self.graph_image_combo.currentIndexChanged.connect(self._graph_image_changed)
        self.chart_source.currentIndexChanged.connect(self._graph_source_changed)
        self.graph_lines_menu.aboutToShow.connect(self._refresh_graph_lines_menu)
        self.fit_lines_check.toggled.connect(self._fit_lines_changed)
        self.fit_ranges_button.clicked.connect(self._edit_fit_segments)
        self.chart_kind.currentIndexChanged.connect(self._chart_kind_changed)
        self.result_table_toggle.toggled.connect(self._set_result_table_visible)
        self.tabs.currentChanged.connect(lambda _index: self._refresh_chart())

    def _restore(self, saved):
        self.image_row.set_value(str(saved.get("image_paths", "")))
        self.folder_row.set_value(str(saved.get("folder", "")))
        self.output_row.set_value(str(saved.get("output_dir", "")))
        self._set_combo_data(self.source_mode, saved.get("source_mode", "files"))
        self._set_combo_data(self.transform_combo, saved.get("transform", "LAB_L"))
        self._set_combo_data(self.geometry_mode_combo, saved.get("geometry_mode", "area"))
        self._set_combo_data(self.line_draw_mode_combo, saved.get("line_draw_mode", "axis"))
        self._set_combo_data(self.line_region_combo, saved.get("line_region", "full"))
        self._set_combo_data(self.coordinate_combo, saved.get("coordinate_mode", "normalized"))
        self.recursive_check.setChecked(bool(saved.get("recursive", True)))
        self.save_heatmaps_check.setChecked(bool(saved.get("save_heatmaps", False)))
        self._set_spin(self.point_size, saved.get("point_size", 5))
        self._set_spin(self.line_step, saved.get("line_step", 1))
        self._set_spin(self.line_width, saved.get("line_width", 1))
        self._set_spin(self.line_count, saved.get("line_count", 11))
        saved_graph_lines = saved.get("graph_profile_lines")
        if isinstance(saved_graph_lines, list):
            self._graph_selected_lines = {str(name) for name in saved_graph_lines if str(name)}
        self._graph_active_line = str(saved.get("graph_active_line", "") or "")
        self._show_fit_lines = bool(saved.get("show_fit_lines", True))
        self.fit_lines_check.blockSignals(True)
        self.fit_lines_check.setChecked(self._show_fit_lines)
        self.fit_lines_check.blockSignals(False)
        saved_segments = saved.get("graph_fit_segments", [])
        if isinstance(saved_segments, list):
            for pair in saved_segments:
                try:
                    start, end = float(pair[0]), float(pair[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if math.isfinite(start) and math.isfinite(end) and end > start:
                    self._fit_segments.append((start, end))
        self._update_fit_ranges_button()
        self._set_combo_data(self.heat_display, saved.get("display_mode", "heatmap"))
        self.heat_gamma.setValue(float(saved.get("heat_gamma", 1.0)))
        self._set_spin(self.heat_color_step, saved.get("heat_color_step", 0))
        self.overlay_check.setChecked(bool(saved.get("overlay", False)))
        self._apply_transform_range(saved.get("heat_low"), saved.get("heat_high"))
        geometry = saved.get("geometry", {})
        if isinstance(geometry, dict):
            for mode in self._geometry_by_mode:
                items = geometry.get(mode, [])
                if isinstance(items, list):
                    self._geometry_by_mode[mode] = [dict(item) for item in items if isinstance(item, dict)]
        presets = saved.get("presets", {})
        self._presets = presets if isinstance(presets, dict) else {}
        self._refresh_preset_combo(saved.get("active_preset", ""))
        if self._active_geometry_mode() == "lines" and self._geometry_by_mode["lines"]:
            selected = self._selected_geometry_by_mode.get("lines", -1)
            if not 0 <= selected < len(self._geometry_by_mode["lines"]):
                self._selected_geometry_by_mode["lines"] = 0
            self._set_combo_data(self.interaction_mode_combo, "edit")

    @staticmethod
    def _set_spin(widget, value):
        try:
            widget.setValue(int(value))
        except (TypeError, ValueError):
            pass

    @staticmethod
    def _set_combo_data(widget, value):
        index = widget.findData(value)
        if index >= 0:
            widget.setCurrentIndex(index)

    def _active_geometry_mode(self):
        return str(self.geometry_mode_combo.currentData() or "area")

    def _active_geometry(self):
        mode = self._active_geometry_mode()
        items = self._geometry_by_mode[mode]
        if mode == "lines" and min(self._image_size) > 0:
            items = [self.original_canvas._axis_aligned_item(item, self._coordinate_mode()) for item in items]
            self._geometry_by_mode[mode] = items
        return items

    def _coordinate_mode(self):
        return str(self.coordinate_combo.currentData() or "normalized")

    def _configure_canvases(self):
        mode = self._active_geometry_mode()
        coordinate = self._coordinate_mode()
        items = self._active_geometry()
        selected = self._selected_geometry_by_mode.get(mode, -1)
        interaction = str(self.interaction_mode_combo.currentData() or "draw")
        self._refresh_geometry_combo(selected)
        self.original_canvas.set_geometry(mode, items, coordinate, selected)
        self.transformed_canvas.set_geometry(mode, items, coordinate, selected)
        line_draw_mode = str(self.line_draw_mode_combo.currentData() or "axis")
        self.original_canvas.set_line_draw_mode(line_draw_mode)
        self.transformed_canvas.set_line_draw_mode(line_draw_mode)
        self.original_canvas.set_selection_mode(mode, interaction)
        self.transformed_canvas.set_selection_mode(mode, interaction)

    def _refresh_geometry_combo(self, selected=-1):
        if not hasattr(self, "geometry_combo"):
            return
        mode = self._active_geometry_mode()
        items = self._geometry_by_mode[mode]
        selected = int(selected) if 0 <= int(selected) < len(items) else -1
        self.geometry_combo.blockSignals(True)
        self.geometry_combo.clear()
        if not items:
            self.geometry_combo.addItem("位置なし", -1)
        else:
            self.geometry_combo.addItem("位置を選択", -1)
            for index, item in enumerate(items):
                self.geometry_combo.addItem(f"{index + 1:02d}  {item.get('name', '測定位置')}", index)
            self.geometry_combo.setCurrentIndex(selected + 1 if selected >= 0 else 0)
        self.geometry_combo.blockSignals(False)
        self.copy_geometry_button.setEnabled(bool(items) and selected >= 0)
        self.delete_geometry_button.setEnabled(bool(items) and selected >= 0)

    def _geometry_combo_selected(self, _index=None):
        selected = self.geometry_combo.currentData()
        if (self._active_geometry_mode() == "lines" and selected is not None and int(selected) >= 0
                and self.interaction_mode_combo.currentData() != "edit"):
            self._set_combo_data(self.interaction_mode_combo, "edit")
        self._geometry_selected(int(selected) if selected is not None else -1)

    def _geometry_selected(self, index):
        mode = self._active_geometry_mode()
        items = self._geometry_by_mode[mode]
        index = int(index)
        if index < 0 or index >= len(items):
            index = -1
        self._selected_geometry_by_mode[mode] = index
        if mode == "lines" and index >= 0:
            self._graph_active_line = str(items[index].get("name") or f"測定{index + 1}")
        self._refresh_geometry_combo(index)
        self.original_canvas.set_geometry(mode, items, self._coordinate_mode(), index)
        self.transformed_canvas.set_geometry(mode, items, self._coordinate_mode(), index)

    def _geometry_mode_changed(self, _index=None):
        if self._active_geometry_mode() == "lines" and self._geometry_by_mode["lines"]:
            selected = self._selected_geometry_by_mode.get("lines", -1)
            if not 0 <= selected < len(self._geometry_by_mode["lines"]):
                self._selected_geometry_by_mode["lines"] = 0
            if self.interaction_mode_combo.currentData() != "edit":
                self._set_combo_data(self.interaction_mode_combo, "edit")
        self._configure_canvases()
        self._schedule_settings()

    def _interaction_mode_changed(self, _index=None):
        self._configure_canvases()
        self._schedule_settings()

    def _display_mode_changed(self, _index=None):
        self._show_transformed_view()
        self._schedule_preview()

    def _show_transformed_view(self):
        if self.heat_display.currentData() == "surface":
            self.heat_scale.hide()
            self.transformed_stack.setCurrentWidget(self.surface_pane)
            self._render_surface()
        else:
            self._update_heat_scale()
            self.heat_scale.show()
            self.transformed_stack.setCurrentWidget(self.heatmap_view)

    def _update_heat_scale(self):
        self.heat_scale.set_scale(
            str(self.transform_combo.currentData() or "LAB_L"),
            self.heat_low.value(), self.heat_high.value(), self.heat_gamma.value(),
            self.heat_color_step.value(), str(self.heat_display.currentData() or "heatmap"),
        )

    def _render_surface(self):
        if self._surface_values is None or min(self._image_size) <= 0:
            return
        self.surface_pane.plot(
            self._surface_values, str(self.transform_combo.currentData() or "LAB_L"), self._image_size,
            self.heat_low.value(), self.heat_high.value(), self.heat_gamma.value(),
            self.heat_color_step.value(),
        )

    def _coordinate_mode_changed(self, _index=None):
        old_mode = getattr(self, "_last_coordinate_mode", "normalized")
        new_mode = self._coordinate_mode()
        width, height = self._image_size
        if old_mode != new_mode and width > 0 and height > 0:
            for items in self._geometry_by_mode.values():
                for item in items:
                    for key in ("x", "x0", "x1"):
                        if key in item:
                            item[key] = float(item[key]) * width if old_mode == "normalized" else float(item[key]) / width
                    for key in ("y", "y0", "y1"):
                        if key in item:
                            item[key] = float(item[key]) * height if old_mode == "normalized" else float(item[key]) / height
                    if "width" in item:
                        item["width"] = float(item["width"]) * width if old_mode == "normalized" else float(item["width"]) / width
                    if "height" in item:
                        item["height"] = float(item["height"]) * height if old_mode == "normalized" else float(item["height"]) / height
        self._last_coordinate_mode = new_mode
        self._configure_canvases()
        self._schedule_settings()

    def _transform_changed(self, _index=None):
        self._apply_transform_range()
        self._schedule_preview()
        self._schedule_settings()

    def _apply_transform_range(self, low=None, high=None):
        meta = TRANSFORMS[str(self.transform_combo.currentData() or "LAB_L")]
        lower, upper = float(meta["minimum"]), float(meta["maximum"])
        for spin in (self.heat_low, self.heat_high):
            spin.setRange(lower, upper)
        default_low = lower + (upper - lower) * 0.25
        default_high = lower + (upper - lower) * 0.75
        chosen_low = default_low if low is None else float(low)
        chosen_high = default_high if high is None else float(high)
        if chosen_high <= chosen_low or chosen_low < lower or chosen_high > upper:
            chosen_low, chosen_high = default_low, default_high
        self.heat_low.setValue(chosen_low)
        self.heat_high.setValue(chosen_high)

    def _source_changed(self):
        self._schedule_preview()
        self._schedule_settings()

    def _browse_multiple_images(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "測定画像を選択", self.image_row.value() or os.path.expanduser("~"), IMAGE_FILTER)
        if paths:
            self.source_mode.setCurrentIndex(self.source_mode.findData("files"))
            self.image_row.set_value(join_path_text(paths))

    def _selected_paths(self):
        if self.source_mode.currentData() == "folder":
            return collect_image_paths((), self.folder_row.value(), self.recursive_check.isChecked())
        explicit = split_path_text(self.image_row.value())
        if explicit:
            return collect_image_paths(explicit)
        if self.folder_row.value():
            return collect_image_paths((), self.folder_row.value(), self.recursive_check.isChecked())
        return []

    def _preview_path_from_inputs(self):
        if self.source_mode.currentData() == "files":
            for path in split_path_text(self.image_row.value()):
                if os.path.isfile(path):
                    return path
            return ""
        root = self.folder_row.value()
        if not root or not os.path.isdir(root):
            return ""
        try:
            paths = collect_image_paths((), root, self.recursive_check.isChecked())
        except ValueError:
            return ""
        return paths[0] if paths else ""

    def _schedule_preview(self, *_args):
        if self._restoring:
            return
        if hasattr(self, "heat_scale"):
            self._update_heat_scale()
        self._preview_timer.start()
        self._schedule_settings()

    def _start_preview(self):
        path = self._preview_path_from_inputs()
        if not path:
            self._preview_generation += 1
            if self._preview_task and self._preview_task.is_running:
                self._preview_task.cancel()
            self._preview_cache = None
            self.original_canvas.set_image(None, (0, 0))
            self.transformed_canvas.set_image(None, (0, 0))
            self.heat_scale.hide()
            self._surface_values = None
            self.surface_pane.clear()
            self.preview_status.setText("画像を選択してください。")
            return
        transform = str(self.transform_combo.currentData())
        try:
            cache_key = _preview_cache_key(path, transform)
        except OSError as exc:
            self._on_preview_failed(str(exc), "")
            return
        self._preview_generation += 1
        generation = self._preview_generation
        if self._preview_task and self._preview_task.is_running:
            self._preview_task.cancel()
        display_mode = str(self.heat_display.currentData())
        render_options = (transform, self.heat_low.value(), self.heat_high.value(),
                          self.heat_gamma.value(), display_mode, self.overlay_check.isChecked(),
                          self.heat_color_step.value())
        if self._preview_cache and self._preview_cache.get("cache_key") == cache_key:
            task = BackgroundTask(
                _preview_render_job, self._preview_cache, *render_options,
                parent=self, workload="interactive",
            )
        else:
            self._preview_cache = None
            task = BackgroundTask(
                _preview_job, path, transform, cache_key, *render_options[1:],
                parent=self, workload="interactive",
            )
        task._measurement_generation = generation
        task._measurement_cache_key = cache_key
        task.finished_ok.connect(self._on_preview_ready)
        task.failed.connect(self._on_preview_failed)
        self._preview_task = task
        task.start()

    def _on_preview_ready(self, result):
        task = self.sender()
        if task is not None and getattr(task, "_measurement_generation", None) != self._preview_generation:
            return
        if result.get("cancelled"):
            return
        cache_key = result["cache_key"]
        same_base = bool(self._preview_cache and self._preview_cache.get("cache_key") == cache_key)
        self._preview_cache = {
            key: result[key] for key in
            ("path", "info", "original", "original_preview", "preview_values", "surface",
             "stats", "transform", "cache_key")
        }
        self._preview_path = result["path"]
        info = result["info"]
        if not same_base:
            self._image_size = (info["width"], info["height"])
            self._reference_size = self._image_size
            self._preview_stats = result["stats"]
            self.original_canvas.set_image(result["original"], self._image_size)
        self._surface_values = result.get("surface")
        if result.get("transformed") is not None:
            self.transformed_canvas.set_image(result["transformed"], self._image_size)
        if not same_base or result.get("transformed") is not None:
            self._configure_canvases()
        self._show_transformed_view()
        stats = result["stats"]
        if not same_base:
            self.preview_status.setText(
                f"{os.path.basename(self._preview_path)}  {info['width']}×{info['height']} px  |  "
                f"平均 {stats['mean']:.3f}  標準偏差 {stats['stddev']:.3f}  "
                f"最小 {stats['minimum']:.3f}  最大 {stats['maximum']:.3f}"
            )
        self.mark_file_workspace_ready()
        self._schedule_settings()

    def _on_preview_failed(self, message, _traceback):
        self.preview_status.setText(f"プレビューを表示できません: {message}")

    def _geometry_updated(self, items, selected_index=None):
        mode = self._active_geometry_mode()
        copied_items = [dict(item) for item in items]
        if mode == "lines" and min(self._image_size) > 0:
            copied_items = [self.original_canvas._axis_aligned_item(item, self._coordinate_mode())
                            for item in copied_items]
        self._geometry_by_mode[mode] = copied_items
        if selected_index is None:
            selected_index = self._selected_geometry_by_mode.get(mode, -1)
        selected_index = int(selected_index)
        if selected_index < 0 or selected_index >= len(copied_items):
            selected_index = -1
        self._selected_geometry_by_mode[mode] = selected_index
        self._configure_canvases()
        self._invalidate_measurement_results()
        self._schedule_settings()

    def _invalidate_measurement_results(self):
        if not self._result.get("summary_rows") and not self._result.get("profile_rows"):
            return
        self._result = {"summary_rows": [], "profile_rows": [], "heatmap_paths": []}
        self.result_table.setRowCount(0)
        self.graph_image_combo.clear()
        self._graph_available_lines = []
        self._refresh_graph_lines_menu()
        self.result_status.setText("測定位置を変更しました。新しい条件で再測定してください。")
        self._refresh_chart()

    def _clear_geometry(self):
        self._geometry_updated([], -1)

    def _duplicate_selected_geometry(self):
        mode = self._active_geometry_mode()
        items = self._geometry_by_mode[mode]
        selected = self._selected_geometry_by_mode.get(mode, -1)
        if selected < 0 or selected >= len(items):
            return
        width, height = self._image_size
        if min(width, height) <= 0:
            return
        pixel_item = dict(items[selected])
        if self._coordinate_mode() == "normalized":
            for key in ("x", "x0", "x1", "width"):
                if key in pixel_item:
                    pixel_item[key] = float(pixel_item[key]) * max(1, width)
            for key in ("y", "y0", "y1", "height"):
                if key in pixel_item:
                    pixel_item[key] = float(pixel_item[key]) * max(1, height)
        offset_x = max(4.0, width * 0.01)
        offset_y = max(4.0, height * 0.01)
        base_name = str(pixel_item.get("name") or {"area": "ROI", "points": "P", "lines": "L"}[mode])
        if mode == "lines":
            match = LINE_NUMBER_PATTERN.fullmatch(base_name)
            prefix = match.group(1) if match else (
                "D" if str(pixel_item.get("line_type", "")).startswith("diagonal") else "L"
            )
            pixel_item["name"] = _next_line_name(items, prefix)
        else:
            suffix = 1
            names = {str(item.get("name", "")) for item in items}
            while f"{base_name}_複製{suffix}" in names:
                suffix += 1
            pixel_item["name"] = f"{base_name}_複製{suffix}"
        if mode == "area":
            pixel_item["x"] = max(0.0, min(max(0.0, width - pixel_item["width"]), pixel_item["x"] + offset_x))
            pixel_item["y"] = max(0.0, min(max(0.0, height - pixel_item["height"]), pixel_item["y"] + offset_y))
        elif mode == "points":
            pixel_item["x"] = max(0.0, min(max(0.0, width - 1.0), pixel_item["x"] + offset_x))
            pixel_item["y"] = max(0.0, min(max(0.0, height - 1.0), pixel_item["y"] + offset_y))
        else:
            x0, x1 = float(pixel_item["x0"]), float(pixel_item["x1"])
            y0, y1 = float(pixel_item["y0"]), float(pixel_item["y1"])
            dx = max(-min(x0, x1), min(max(0.0, width - 1.0) - max(x0, x1), offset_x))
            dy = max(-min(y0, y1), min(max(0.0, height - 1.0) - max(y0, y1), offset_y))
            pixel_item["x0"], pixel_item["x1"] = x0 + dx, x1 + dx
            pixel_item["y0"], pixel_item["y1"] = y0 + dy, y1 + dy
        duplicate = self._pixels_to_current_coordinates(pixel_item)
        self._geometry_updated(items + [duplicate], len(items))

    def _delete_selected_geometry(self):
        mode = self._active_geometry_mode()
        items = self._geometry_by_mode[mode]
        selected = self._selected_geometry_by_mode.get(mode, -1)
        if selected < 0 or selected >= len(items):
            return
        remaining = [dict(item) for index, item in enumerate(items) if index != selected]
        if mode == "lines":
            remaining = _renumber_line_items(remaining)
        next_selected = min(selected, len(remaining) - 1) if remaining else -1
        self._geometry_updated(remaining, next_selected)

    def _pixels_to_current_coordinates(self, item):
        item = dict(item)
        if self._coordinate_mode() == "normalized":
            width, height = self._image_size
            for key in ("x", "x0", "x1", "width"):
                if key in item:
                    item[key] = float(item[key]) / max(1, width)
            for key in ("y", "y0", "y1", "height"):
                if key in item:
                    item[key] = float(item[key]) / max(1, height)
        return item

    def _selected_area_bounds(self):
        width, height = self._image_size
        areas = self._geometry_by_mode.get("area", [])
        if self.line_region_combo.currentData() == "roi" and areas:
            area = dict(areas[-1])
            if self._coordinate_mode() == "normalized":
                area["x"] *= width
                area["width"] *= width
                area["y"] *= height
                area["height"] *= height
            return (max(0.0, float(area["x"])), max(0.0, float(area["y"])),
                    min(float(width), float(area["x"]) + float(area["width"])),
                    min(float(height), float(area["y"]) + float(area["height"])))
        return 0.0, 0.0, float(width), float(height)

    def _activate_lines(self):
        self._set_combo_data(self.geometry_mode_combo, "lines")
        self._set_combo_data(self.interaction_mode_combo, "edit")
        self._configure_canvases()

    def _line_draw_mode_changed(self, *_args):
        mode = str(self.line_draw_mode_combo.currentData() or "axis")
        self.original_canvas.set_line_draw_mode(mode)
        self.transformed_canvas.set_line_draw_mode(mode)

    def _add_cross_lines(self):
        if min(self._image_size) <= 0:
            return
        self._activate_lines()
        left, top, right, bottom = self._selected_area_bounds()
        cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
        lines = self._active_geometry()
        pixels = [
            {"name": "上", "line_type": "axis", "x0": cx, "y0": cy, "x1": cx, "y1": top},
            {"name": "下", "line_type": "axis", "x0": cx, "y0": cy, "x1": cx, "y1": bottom},
            {"name": "左", "line_type": "axis", "x0": cx, "y0": cy, "x1": left, "y1": cy},
            {"name": "右", "line_type": "axis", "x0": cx, "y0": cy, "x1": right, "y1": cy},
        ]
        self._geometry_updated(lines + [self._pixels_to_current_coordinates(item) for item in pixels], len(lines))

    def _add_fixed_diagonal(self):
        if min(self._image_size) <= 0:
            return
        self._activate_lines()
        left, top, right, bottom = self._selected_area_bounds()
        if min(right - left, bottom - top) < 2:
            return
        lines = self._active_geometry()
        direction = str(self.diagonal_direction_combo.currentData() or "diagonal_down")
        line = fixed_45_line({
            "name": _next_line_name(lines, "D"), "line_type": direction,
            "x0": left, "y0": top, "x1": right, "y1": bottom,
        }, direction)
        self._geometry_updated(lines + [self._pixels_to_current_coordinates(line)], len(lines))

    def _add_parallel_lines(self, orientation):
        if min(self._image_size) <= 0:
            return
        self._activate_lines()
        left, top, right, bottom = self._selected_area_bounds()
        count = self.line_count.value()
        lines = self._active_geometry()
        pixels = []
        for index in range(count):
            fraction = 0.5 if count == 1 else index / (count - 1)
            if orientation == "horizontal":
                y = top + fraction * max(0.0, bottom - top - 1)
                name = _next_line_name(lines + pixels, "H")
                pixels.append({"name": name, "line_type": "axis", "x0": left, "y0": y, "x1": right, "y1": y})
            else:
                x = left + fraction * max(0.0, right - left - 1)
                name = _next_line_name(lines + pixels, "V")
                pixels.append({"name": name, "line_type": "axis", "x0": x, "y0": top, "x1": x, "y1": bottom})
        self._geometry_updated(lines + [self._pixels_to_current_coordinates(item) for item in pixels], len(lines))

    def _recipe(self):
        mode = self._active_geometry_mode()
        geometry = [dict(item) for item in self._active_geometry()]
        return {
            "transform": str(self.transform_combo.currentData() or "LAB_L"),
            "geometry_mode": mode,
            "geometry": geometry,
            "coordinate_mode": self._coordinate_mode(),
            "reference_size": list(self._image_size) if min(self._image_size) > 0 else None,
            "sample_size": self.point_size.value(),
            "step_px": self.line_step.value(),
            "line_width_px": self.line_width.value(),
            "heat_low": self.heat_low.value(),
            "heat_high": self.heat_high.value(),
            "heat_gamma": self.heat_gamma.value(),
            "heat_color_step": self.heat_color_step.value(),
            "heat_palette": "thermal",
        }

    def _run_batch(self):
        if self._batch_task and self._batch_task.is_running:
            return
        try:
            if self.source_mode.currentData() == "folder":
                if not self.folder_row.value() or not os.path.isdir(self.folder_row.value()):
                    raise ValueError("測定画像フォルダーを指定してください。")
                source = {"mode": "folder", "folder": self.folder_row.value(),
                          "recursive": self.recursive_check.isChecked()}
                display_count = "フォルダー内"
            else:
                paths = split_path_text(self.image_row.value())
                paths = [path for path in paths if os.path.isfile(path)]
                if not paths:
                    raise ValueError("測定画像を指定してください。")
                source = {"mode": "files", "paths": paths}
                display_count = f"{len(paths)}"
            if self._active_geometry_mode() != "area" and not self._active_geometry():
                raise ValueError("測定点または測定線を設定してください。")
            if (self._coordinate_mode() == "pixel" and self._active_geometry()
                    and min(self._image_size) <= 0):
                raise ValueError("固定ピクセル座標を使う場合は、最初の画像プレビューが読み込まれてから実行してください。")
            if self.save_heatmaps_check.isChecked() and not self.output_row.value():
                raise ValueError("熱図の出力フォルダーを指定してください。")
        except Exception as exc:
            QMessageBox.warning(self, "測定条件", str(exc))
            return
        recipe = self._recipe()
        output_dir = self.output_row.value()
        self.measure_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.preview_status.setText(f"測定を開始します（{display_count} 画像）。")
        task = BackgroundTask(
            _batch_job, source, recipe, output_dir,
            self.save_heatmaps_check.isChecked(), parent=self, workload="heavy_io",
        )
        task.progress.connect(self.preview_status.setText)
        task.finished_ok.connect(self._on_batch_ready)
        task.failed.connect(self._on_batch_failed)
        self._batch_task = task
        task.start()

    def _cancel_batch(self):
        if self._batch_task and self._batch_task.is_running:
            self._batch_task.cancel()
            self.preview_status.setText("停止要求を送信しました。処理中の画像が終わり次第停止します。")

    def _on_batch_ready(self, result):
        self._batch_task = None
        self.measure_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self._result = result
        self._populate_results()
        self._populate_graph_images()
        self._populate_graph_lines()
        image_count = len({str(row.get("image", "")) for row in result.get("summary_rows", [])
                           if row.get("image")})
        self.analysis_mode_combo.blockSignals(True)
        self._set_combo_data(self.analysis_mode_combo,
                             "image_positions" if image_count == 1 else "image_series")
        self.analysis_mode_combo.blockSignals(False)
        self._update_graph_mode_controls()
        ok = sum(row.get("status") == "OK" for row in result["summary_rows"])
        failed = sum(row.get("status") != "OK" for row in result["summary_rows"])
        heatmap_failures = len(result.get("heatmap_errors", []))
        self.result_status.setText(
            f"測定完了：画像 {result['image_count']} 枚、測定行 {len(result['summary_rows'])} 件、"
            f"成功 {ok} 件、失敗 {failed} 件、直線サンプル {len(result['profile_rows'])} 点、"
            f"熱図保存失敗 {heatmap_failures} 件。"
        )
        self.preview_status.setText("バッチ測定が完了しました。集計／グラフを確認してください。")
        self._refresh_chart()
        self.tabs.setCurrentWidget(self.result_page)

    def _on_batch_failed(self, message, _traceback):
        self._batch_task = None
        self.measure_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.preview_status.setText(f"測定を完了できませんでした: {message}")
        QMessageBox.critical(self, "測定エラー", message)

    def _populate_results(self):
        rows = self._result.get("summary_rows", [])
        self.result_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            filename = os.path.basename(str(row.get("image", "")))
            values = [filename, row.get("measurement", ""), row.get("x_px"), row.get("mean"),
                      row.get("stddev"), row.get("minimum"), row.get("maximum"), row.get("range"), row.get("cv_percent"),
                      row.get("status", "")]
            for column, value in enumerate(values):
                if isinstance(value, float):
                    text = "" if value is None else f"{value:.4f}"
                else:
                    text = "" if value is None else str(value)
                cell = QTableWidgetItem(text)
                if column == 0:
                    cell.setToolTip(str(row.get("image", "")))
                if row.get("status") != "OK":
                    cell.setBackground(QColor("#FDE8E7"))
                    cell.setToolTip(str(row.get("error", "")))
                self.result_table.setItem(row_index, column, cell)
        self.result_table.resizeRowsToContents()

    def _populate_graph_images(self):
        current = str(self.graph_image_combo.currentData() or "")
        images = list(dict.fromkeys(str(row.get("image", "")) for row in self._result.get("summary_rows", [])
                                    if row.get("image")))
        if not current and self._preview_path in images:
            current = self._preview_path
        self.graph_image_combo.blockSignals(True)
        self.graph_image_combo.clear()
        for image_path in images:
            self.graph_image_combo.addItem(os.path.basename(image_path), image_path)
            self.graph_image_combo.setItemData(self.graph_image_combo.count() - 1, image_path, Qt.ToolTipRole)
        index = self.graph_image_combo.findData(current)
        self.graph_image_combo.setCurrentIndex(index if index >= 0 else (0 if images else -1))
        self.graph_image_combo.blockSignals(False)

    def _populate_graph_lines(self):
        image_path = str(self.graph_image_combo.currentData() or "")
        available = list(dict.fromkeys(
            str(row.get("line", "")) for row in self._result.get("profile_rows", [])
            if row.get("line") and (not image_path or str(row.get("image", "")) == image_path)
        ))
        previous = self._graph_selected_lines
        selected = set()
        if previous is None:
            default_line = self._graph_active_line
            if not default_line:
                items = self._geometry_by_mode.get("lines", [])
                index = self._selected_geometry_by_mode.get("lines", -1)
                if 0 <= index < len(items):
                    default_line = str(items[index].get("name") or f"測定{index + 1}")
            if default_line not in available:
                default_line = available[0] if available else ""
            if default_line:
                selected.add(default_line)
        else:
            selected = set(previous).intersection(available)
            # If changing the target image makes every prior choice unavailable,
            # start with the active measurement line. An intentionally empty set
            # remains empty so users can hide every curve when they need to.
            if previous and available and not selected:
                default_line = self._graph_active_line
                if default_line not in available:
                    default_line = available[0]
                selected.add(default_line)
        self._graph_available_lines = available
        self._graph_selected_lines = selected

        if self._graph_active_line not in available or (
                selected and self._graph_active_line not in selected):
            items = self._geometry_by_mode.get("lines", [])
            index = self._selected_geometry_by_mode.get("lines", -1)
            geometry_line = (str(items[index].get("name") or f"測定{index + 1}")
                             if 0 <= index < len(items) else "")
            preferred = geometry_line if geometry_line in selected else ""
            self._graph_active_line = (preferred or next((name for name in available if name in selected), "")
                                       or (available[0] if available else ""))
        self._refresh_graph_lines_menu()
        self._set_active_graph_line(self._graph_active_line)

    def _refresh_graph_lines_menu(self):
        if not hasattr(self, "graph_lines_menu"):
            return
        self.graph_lines_menu.clear()
        self._graph_line_actions = {}
        select_all = self.graph_lines_menu.addAction("すべて表示")
        select_all.setEnabled(bool(self._graph_available_lines))
        select_all.triggered.connect(self._select_all_graph_lines)
        clear_selection = self.graph_lines_menu.addAction("すべて非表示")
        clear_selection.setEnabled(bool(self._graph_available_lines))
        clear_selection.triggered.connect(self._clear_graph_lines_selection)
        if self._graph_available_lines:
            self.graph_lines_menu.addSeparator()
        for line_name in self._graph_available_lines:
            action = self.graph_lines_menu.addAction(line_name)
            action.setCheckable(True)
            action.setChecked(line_name in (self._graph_selected_lines or set()))
            action.toggled.connect(lambda checked, name=line_name: self._graph_line_toggled(name, checked))
            self._graph_line_actions[line_name] = action
        self._update_graph_lines_button()

    def _update_graph_lines_button(self):
        selected = self._graph_selected_lines or set()
        self.graph_lines_button.setText(
            f"測定線 {len(selected)}/{len(self._graph_available_lines)}"
        )
        names = [name for name in self._graph_available_lines if name in selected]
        self.graph_lines_button.setToolTip(
            "表示中：" + ("、".join(names) if names else "なし")
            + "\nクリックして表示する測定線を個別に選択できます。"
        )
        self.graph_lines_button.setEnabled(bool(self._graph_available_lines))

    def _apply_graph_line_selection(self, selected):
        self._graph_selected_lines = set(selected).intersection(self._graph_available_lines)
        for name, action in self._graph_line_actions.items():
            action.blockSignals(True)
            action.setChecked(name in self._graph_selected_lines)
            action.blockSignals(False)
        if self._graph_selected_lines and self._graph_active_line not in self._graph_selected_lines:
            self._graph_active_line = next(
                name for name in self._graph_available_lines if name in self._graph_selected_lines
            )
            self._set_active_graph_line(self._graph_active_line)
        self._update_graph_lines_button()
        self._refresh_chart()
        self._schedule_settings()

    def _graph_line_toggled(self, line_name, checked):
        selected = set(self._graph_selected_lines or set())
        if checked:
            selected.add(line_name)
            self._graph_active_line = line_name
            self._set_active_graph_line(line_name)
        else:
            selected.discard(line_name)
            if self._graph_active_line == line_name and selected:
                self._graph_active_line = next(
                    name for name in self._graph_available_lines if name in selected
                )
        self._apply_graph_line_selection(selected)

    def _select_all_graph_lines(self, *_args):
        self._apply_graph_line_selection(self._graph_available_lines)

    def _clear_graph_lines_selection(self, *_args):
        self._apply_graph_line_selection(set())

    def _set_active_graph_line(self, line_name, redraw=True):
        if not line_name:
            return
        items = self._geometry_by_mode.get("lines", [])
        for index, item in enumerate(items):
            if str(item.get("name") or f"測定{index + 1}") == line_name:
                self._graph_active_line = line_name
                self._selected_geometry_by_mode["lines"] = index
                if redraw and self._active_geometry_mode() == "lines":
                    self._configure_canvases()
                return

    def _update_fit_ranges_button(self):
        if self._fit_segments:
            self.fit_ranges_button.setText(f"フィット区間：{len(self._fit_segments)}")
            ranges = "、".join(f"{start:g}–{end:g}px" for start, end in self._fit_segments)
            self.fit_ranges_button.setToolTip("各区間を独立して近似します。\n" + ranges)
        else:
            self.fit_ranges_button.setText("フィット区間：全体")
            self.fit_ranges_button.setToolTip(
                "区間を登録すると、その範囲ごとに別々の回帰線を表示します。"
            )

    def _fit_lines_changed(self, visible):
        self._show_fit_lines = bool(visible)
        self._refresh_chart()
        self._schedule_settings()

    def _chart_kind_changed(self, *_args):
        self._update_fit_control_visibility()
        self._refresh_chart()

    def _update_fit_control_visibility(self):
        profile_mode = (
            self.analysis_mode_combo.currentData() == "image_positions"
            and self.chart_source.currentData() == "profile"
        )
        fit_supported = self.chart_kind.currentData() != "hist"
        self.fit_lines_check.setVisible(fit_supported)
        self.fit_ranges_button.setVisible(profile_mode and fit_supported)

    def _edit_fit_segments(self):
        image_path = str(self.graph_image_combo.currentData() or "")
        distances = [
            float(row["distance_px"]) for row in self._result.get("profile_rows", [])
            if row.get("distance_px") is not None
            and (not image_path or str(row.get("image", "")) == image_path)
        ]
        if not distances:
            QMessageBox.information(self, "フィット区間", "先に直線プロファイルを測定してください。")
            return
        min_distance, max_distance = min(distances), max(distances)
        if max_distance <= min_distance:
            QMessageBox.information(self, "フィット区間", "測定距離に異なるX座標がありません。")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("直線プロファイルのフィット区間")
        dialog.resize(380, 420)
        layout = QVBoxLayout(dialog)
        hint = QLabel(
            "区間を設定しない場合は測定範囲全体をフィットします。"
            "複数区間を登録すると、区間ごとに別の回帰線を作成します。"
            "設定した区間は表示中の測定線すべてに適用します。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        range_row = QHBoxLayout()
        start_spin = QDoubleSpinBox()
        end_spin = QDoubleSpinBox()
        for spin in (start_spin, end_spin):
            spin.setRange(min_distance, max_distance)
            spin.setDecimals(1)
            spin.setSingleStep(1.0)
            spin.setSuffix(" px")
        start_spin.setValue(min_distance)
        end_spin.setValue(max_distance)
        range_row.addWidget(QLabel("開始 X"))
        range_row.addWidget(start_spin)
        range_row.addWidget(QLabel("終了 X"))
        range_row.addWidget(end_spin)
        add_button = QPushButton("区間を追加")
        range_row.addWidget(add_button)
        layout.addLayout(range_row)

        segment_list = QListWidget()
        layout.addWidget(segment_list, 1)
        segments = list(self._fit_segments)

        def refresh_segment_list():
            segment_list.clear()
            for start, end in segments:
                segment_list.addItem(f"X = {start:g}–{end:g} px")

        def add_segment():
            start, end = start_spin.value(), end_spin.value()
            if end <= start:
                QMessageBox.warning(dialog, "区間を確認", "終了 X は開始 X より大きくしてください。")
                return
            segments.append((start, end))
            segments.sort(key=lambda pair: (pair[0], pair[1]))
            refresh_segment_list()
            start_spin.setValue(end)
            end_spin.setValue(max_distance)

        def remove_segments():
            rows = sorted((segment_list.row(item) for item in segment_list.selectedItems()), reverse=True)
            for row in rows:
                if 0 <= row < len(segments):
                    segments.pop(row)
            refresh_segment_list()

        add_button.clicked.connect(add_segment)
        edit_row = QHBoxLayout()
        remove_button = QPushButton("選択区間を削除")
        remove_button.clicked.connect(remove_segments)
        clear_button = QPushButton("全体フィットに戻す")
        clear_button.clicked.connect(lambda: (segments.clear(), refresh_segment_list()))
        edit_row.addWidget(remove_button)
        edit_row.addWidget(clear_button)
        layout.addLayout(edit_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        refresh_segment_list()
        if dialog.exec() == QDialog.Accepted:
            self._fit_segments = segments
            self._update_fit_ranges_button()
            self._refresh_chart()
            self._schedule_settings()

    def _graph_mode_changed(self, *_args):
        self._update_graph_mode_controls()
        self._refresh_chart()

    def _graph_source_changed(self, *_args):
        if self.analysis_mode_combo.currentData() == "image_positions":
            self.chart_kind.setCurrentIndex(max(0, self.chart_kind.findData(
                "line" if self.chart_source.currentData() == "profile" else "scatter")))
        self._populate_graph_lines()
        self._update_graph_mode_controls()
        self._refresh_chart()

    def _graph_image_changed(self, *_args):
        self._populate_graph_lines()
        self._refresh_chart()

    def _refresh_chart(self, *_args):
        if not hasattr(self, "plot_pane"):
            return
        selected_lines = None
        if self._graph_selected_lines is not None:
            selected_lines = [name for name in self._graph_available_lines
                              if name in self._graph_selected_lines]
        self.plot_pane.plot(
            self._result, str(self.chart_kind.currentData() or "scatter"),
            str(self.analysis_mode_combo.currentData() or "image_series"),
            str(self.graph_image_combo.currentData() or ""),
            str(self.chart_source.currentData() or "summary"),
            self._graph_active_line, selected_lines=selected_lines,
            show_fit_lines=self.fit_lines_check.isChecked(),
            fit_segments=self._fit_segments,
        )

    def _save_current_heatmap(self):
        path = self._preview_path
        if not path:
            QMessageBox.information(self, "熱図保存", "先に画像を選択してください。")
            return
        suggested = os.path.join(self.output_row.value() or os.path.dirname(path),
                                 os.path.splitext(os.path.basename(path))[0] + "_heatmap.png")
        target, _ = QFileDialog.getSaveFileName(self, "熱図を保存", suggested, "PNG (*.png)")
        if not target:
            return
        task = BackgroundTask(
            _save_heatmap_job, path, target, str(self.transform_combo.currentData()),
            self.heat_low.value(), self.heat_high.value(), self.heat_gamma.value(),
            self.heat_color_step.value(),
            parent=self, workload="interactive",
        )
        self._heatmap_task = task
        self.save_heatmap_button.setEnabled(False)
        task.finished_ok.connect(self._on_heatmap_saved)
        task.failed.connect(self._on_heatmap_save_failed)
        task.start()

    def _on_heatmap_saved(self, target):
        self._heatmap_task = None
        self.save_heatmap_button.setEnabled(True)
        self.preview_status.setText(f"熱図を保存しました: {target}")

    def _on_heatmap_save_failed(self, message, _traceback):
        self._heatmap_task = None
        self.save_heatmap_button.setEnabled(True)
        QMessageBox.critical(self, "熱図保存", message)

    def _export_excel(self):
        if not self._result.get("summary_rows"):
            QMessageBox.information(self, "Excel出力", "先に測定を実行してください。")
            return
        target, _ = QFileDialog.getSaveFileName(self, "測定結果をExcelに保存", "image_measurement.xlsx",
                                                "Excel (*.xlsx)")
        if not target:
            return
        if not target.lower().endswith(".xlsx"):
            target += ".xlsx"
        task = BackgroundTask(_export_excel_job, self._result, target, parent=self, workload="interactive")
        self._export_task = task
        self.export_excel_button.setEnabled(False)
        task.finished_ok.connect(self._on_excel_exported)
        task.failed.connect(self._on_excel_export_failed)
        task.start()

    def _on_excel_exported(self, result):
        self._export_task = None
        self.export_excel_button.setEnabled(True)
        QMessageBox.information(self, "Excel出力", f"保存しました。\n{result}")

    def _on_excel_export_failed(self, message, _traceback):
        self._export_task = None
        self.export_excel_button.setEnabled(True)
        QMessageBox.critical(self, "Excel出力", message)

    def _export_csv(self):
        if not self._result.get("summary_rows"):
            QMessageBox.information(self, "CSV出力", "先に測定を実行してください。")
            return
        target, _ = QFileDialog.getSaveFileName(self, "測定結果をCSVに保存", "image_measurement.csv", "CSV (*.csv)")
        if not target:
            return
        if not target.lower().endswith(".csv"):
            target += ".csv"
        task = BackgroundTask(_export_csv_job, self._result, target, parent=self, workload="interactive")
        self._export_task = task
        self.export_csv_button.setEnabled(False)
        task.finished_ok.connect(self._on_csv_exported)
        task.failed.connect(self._on_csv_export_failed)
        task.start()

    def _on_csv_exported(self, paths):
        self._export_task = None
        self.export_csv_button.setEnabled(True)
        QMessageBox.information(self, "CSV出力", "保存しました。\n" + "\n".join(paths))

    def _on_csv_export_failed(self, message, _traceback):
        self._export_task = None
        self.export_csv_button.setEnabled(True)
        QMessageBox.critical(self, "CSV出力", message)

    def _preset_data(self):
        return {"transform": self.transform_combo.currentData(),
                "geometry_mode": self._active_geometry_mode(),
                "coordinate_mode": self._coordinate_mode(),
                "reference_size": list(self._image_size),
                "geometry": {key: [dict(item) for item in items]
                             for key, items in self._geometry_by_mode.items()},
                "point_size": self.point_size.value(), "line_step": self.line_step.value(),
                "line_width": self.line_width.value(), "line_count": self.line_count.value(),
                "heat_low": self.heat_low.value(), "heat_high": self.heat_high.value(),
                "heat_gamma": self.heat_gamma.value(),
                "heat_color_step": self.heat_color_step.value(),
                "display_mode": self.heat_display.currentData()}

    def _refresh_preset_combo(self, selected=""):
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("方案なし", "")
        for name in sorted(self._presets, key=str.casefold):
            self.preset_combo.addItem(name, name)
        index = self.preset_combo.findData(selected)
        self.preset_combo.setCurrentIndex(index if index >= 0 else 0)
        self.preset_combo.blockSignals(False)

    def _save_preset(self):
        name, accepted = QInputDialog.getText(self, "測定方案を保存", "方案名")
        name = name.strip()
        if not accepted or not name:
            return
        self._presets[name] = self._preset_data()
        self._refresh_preset_combo(name)
        self._schedule_settings()

    def _delete_preset(self):
        name = str(self.preset_combo.currentData() or "")
        if not name:
            return
        self._presets.pop(name, None)
        self._refresh_preset_combo()
        self._schedule_settings()

    def _preset_selected(self, _index=None):
        if self._restoring:
            return
        name = str(self.preset_combo.currentData() or "")
        preset = self._presets.get(name)
        if not isinstance(preset, dict):
            self._schedule_settings()
            return
        self._restoring = True
        self._set_combo_data(self.transform_combo, preset.get("transform", "LAB_L"))
        self._set_combo_data(self.geometry_mode_combo, preset.get("geometry_mode", "area"))
        self._set_combo_data(self.coordinate_combo, preset.get("coordinate_mode", "normalized"))
        self._last_coordinate_mode = self._coordinate_mode()
        geometry = preset.get("geometry", {})
        self._geometry_by_mode = {mode: [dict(item) for item in geometry.get(mode, [])]
                                  for mode in ("area", "points", "lines")}
        self._set_spin(self.point_size, preset.get("point_size", 5))
        self._set_spin(self.line_step, preset.get("line_step", 1))
        self._set_spin(self.line_width, preset.get("line_width", 1))
        self._set_spin(self.line_count, preset.get("line_count", 11))
        self._set_combo_data(self.heat_display, preset.get("display_mode", "heatmap"))
        self.heat_gamma.setValue(float(preset.get("heat_gamma", 1.0)))
        self._set_spin(self.heat_color_step, preset.get("heat_color_step", 0))
        self._apply_transform_range(preset.get("heat_low"), preset.get("heat_high"))
        self._restoring = False
        self._configure_canvases()
        self._schedule_preview()

    def _schedule_settings(self, *_args):
        if not self._restoring:
            self._settings_timer.start()

    def _save_settings(self):
        self.store.replace({
            "image_paths": self.image_row.value(), "folder": self.folder_row.value(),
            "output_dir": self.output_row.value(), "source_mode": self.source_mode.currentData(),
            "recursive": self.recursive_check.isChecked(), "save_heatmaps": self.save_heatmaps_check.isChecked(),
            "transform": self.transform_combo.currentData(), "geometry_mode": self._active_geometry_mode(),
            "line_draw_mode": self.line_draw_mode_combo.currentData(),
            "line_region": self.line_region_combo.currentData(),
            "coordinate_mode": self._coordinate_mode(), "point_size": self.point_size.value(),
            "line_step": self.line_step.value(), "line_width": self.line_width.value(),
            "line_count": self.line_count.value(), "heat_low": self.heat_low.value(),
            "graph_profile_lines": ([name for name in self._graph_available_lines
                                      if name in self._graph_selected_lines]
                                     if self._graph_selected_lines is not None else None),
            "graph_active_line": self._graph_active_line,
            "show_fit_lines": self.fit_lines_check.isChecked(),
            "graph_fit_segments": [[start, end] for start, end in self._fit_segments],
            "heat_high": self.heat_high.value(), "heat_gamma": self.heat_gamma.value(),
            "heat_color_step": self.heat_color_step.value(),
            "display_mode": self.heat_display.currentData(), "overlay": self.overlay_check.isChecked(),
            "geometry": self._geometry_by_mode, "presets": self._presets,
            "active_preset": self.preset_combo.currentData(),
        })
        self.store.save()

    def on_close(self):
        self._preview_timer.stop()
        self._settings_timer.stop()
        if self._preview_task and self._preview_task.is_running:
            self._preview_task.cancel()
        if self._batch_task and self._batch_task.is_running:
            QMessageBox.information(self, "測定中", "バッチ測定を停止してから画面を閉じてください。")
            self._batch_task.cancel()
            return False
        if any(task and task.is_running for task in (self._heatmap_task, self._export_task)):
            QMessageBox.information(self, "出力中", "ファイル出力が完了してから画面を閉じてください。")
            return False
        self._save_settings()
        return True


if __name__ == "__main__":
    raise SystemExit(run_standalone(ImageMeasurementTool))
