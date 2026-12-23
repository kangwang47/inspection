"""Consistent realistic tool icons backed by a bundled four-by-three atlas."""
from pathlib import Path

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QPen, QColor


_ATLAS_PATH = Path(__file__).resolve().parents[1] / "assets" / "tool_icon_atlas.png"
_ATLAS: QPixmap | None = None
_ICON_CACHE: dict[tuple[int, int], QIcon] = {}
_ATLAS_CELL_BY_TOOL = {
    "image_gallery": 0,
    "repeatability": 1,
    "csv_cleaner": 2,
    "csv_editor": 3,
    "csv_merger": 4,
    "manual": 5,
    "accuracy_up": 6,
    "image_crop": 7,
    "jpeg_rename": 8,
    "tool_metric": 9,
    "pallet_tracker": 10,
    "vision_studio_bridge": 11,
}
_CUSTOM_ICON_PATH_BY_TOOL = {
    "pallet_replacement": Path(__file__).resolve().parents[1] / "assets" / "pallet_replacement.png",
    "channel_difference": Path(__file__).resolve().parents[1] / "assets" / "channel_difference.png",
    "image_measurement": Path(__file__).resolve().parents[1] / "assets" / "image_measurement.png",
}
_CUSTOM_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def _atlas_icon(index: int, size: int) -> QIcon | None:
    global _ATLAS
    key = (index, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    if _ATLAS is None:
        _ATLAS = QPixmap(str(_ATLAS_PATH))
    if _ATLAS.isNull():
        return None

    cell_width = _ATLAS.width() // 4
    cell_height = _ATLAS.height() // 3
    row, column = divmod(index, 4)
    image = _ATLAS.copy(column * cell_width, row * cell_height,
                        cell_width, cell_height)
    image = image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    icon = QIcon(image)
    _ICON_CACHE[key] = icon
    return icon


def tool_icon(module, size=64):
    kind = module.rsplit('.', 1)[-1]
    custom_path = _CUSTOM_ICON_PATH_BY_TOOL.get(kind)
    if custom_path is not None and custom_path.is_file():
        key = (kind, size)
        cached = _CUSTOM_ICON_CACHE.get(key)
        if cached is not None:
            return cached
        image = QPixmap(str(custom_path))
        if not image.isNull():
            icon = QIcon(image.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            _CUSTOM_ICON_CACHE[key] = icon
            return icon

    atlas_index = _ATLAS_CELL_BY_TOOL.get(kind)
    if atlas_index is not None:
        icon = _atlas_icon(atlas_index, size)
        if icon is not None:
            return icon

    # Keep a compact vector fallback for report/export controls and custom
    # deployments where the bundled atlas has been removed.
    colors = {'vision_studio_bridge':'#2563EB', 'repeatability':'#0D9488', 'accuracy_up':'#EA7B16'}
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 64, size / 64)
    p.setPen(QPen(QColor(colors.get(kind, '#526F91')), 3, Qt.SolidLine,
                  Qt.RoundCap, Qt.RoundJoin))

    def line(x, y, a, b):
        p.drawLine(x, y, a, b)

    def box(x, y, w, h):
        p.drawRoundedRect(QRectF(x, y, w, h), 3, 3)

    if kind == 'vision_studio_bridge':
        box(4, 16, 21, 29); box(39, 16, 21, 29)
        line(27, 25, 37, 25); line(34, 22, 37, 25)
        line(27, 37, 37, 37); line(27, 37, 30, 40)
    elif kind == 'repeatability':
        box(21, 21, 22, 22); p.drawArc(6, 6, 52, 52, 35 * 16, 285 * 16)
        line(53, 7, 57, 18); line(57, 18, 46, 17)
    elif kind == 'accuracy_up':
        p.drawEllipse(7, 7, 48, 48); p.drawEllipse(19, 19, 24, 24)
        line(25, 32, 31, 38); line(31, 38, 47, 19)
    elif kind == 'image_gallery':
        box(5, 7, 36, 34); line(9, 34, 19, 22); line(19, 22, 29, 33)
        p.drawEllipse(29, 13, 5, 5); box(29, 29, 30, 29)
        line(29, 39, 59, 39); line(39, 29, 39, 58); line(49, 29, 49, 58)
    elif kind in ('csv_editor', 'csv_cleaner', 'csv_merger', 'tool_metric', 'report'):
        box(10, 8, 36, 46); line(10, 20, 46, 20); line(22, 8, 22, 54)
        line(10, 31, 38, 31)
        if kind == 'csv_editor':
            line(35, 49, 55, 29); line(38, 53, 58, 33)
        elif kind == 'csv_cleaner':
            line(33, 34, 59, 34); line(33, 34, 45, 46)
            line(59, 34, 49, 46); line(45, 46, 45, 58)
        elif kind == 'csv_merger':
            box(33, 29, 25, 28); line(45, 32, 45, 51)
            line(40, 46, 45, 51); line(45, 51, 50, 46)
        else:
            line(31, 49, 31, 39); line(39, 49, 39, 32); line(47, 49, 47, 25)
    elif kind == 'pallet_tracker':
        for x in (14, 30, 46):
            for y in (14, 30, 46):
                p.drawEllipse(x - 3, y - 3, 6, 6)
        line(14, 14, 30, 30); line(30, 30, 46, 14); line(46, 14, 46, 46)
    else:
        box(9, 9, 44, 40); line(12, 43, 26, 26); line(26, 26, 39, 39)
        p.drawEllipse(37, 15, 7, 7)
        if kind == 'image_crop':
            line(4, 20, 43, 20); line(20, 4, 20, 58); line(43, 20, 43, 58)
        elif kind == 'manual':
            line(34, 48, 42, 56); line(42, 56, 59, 37)
        else:
            line(24, 56, 56, 56); line(49, 50, 56, 56); line(56, 56, 49, 62)
    p.end()
    return QIcon(pix)
