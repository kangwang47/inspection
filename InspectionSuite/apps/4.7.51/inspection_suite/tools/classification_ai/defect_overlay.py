# -*- coding: utf-8 -*-
"""AI疑似缺陷定位圈显示组件。

定位结果使用原图归一化坐标 [0,1]，所以不依赖显示分辨率。
ImageLoader 即使只读取缩略图，圈的位置仍能正确映射。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QLabel

from core.imageloader import ImageTile


class DefectImageTile(ImageTile):
    """支持在原图缩略图上直接画 AI 疑似缺陷圈。"""

    def __init__(self, placeholder: str = "画像なし", parent=None):
        super().__init__(placeholder, parent)
        self._defect_rect_norm = None
        self._defect_text = ""
        self._defect_primary = False

    def set_defect_annotation(
        self,
        rect_norm,
        text: str = "",
        primary: bool = False,
    ) -> None:
        if not rect_norm or len(rect_norm) != 4:
            self.clear_defect_annotation()
            return
        vals = [max(0.0, min(1.0, float(v))) for v in rect_norm]
        x0, y0, x1, y1 = vals
        if x1 <= x0 or y1 <= y0:
            self.clear_defect_annotation()
            return
        self._defect_rect_norm = (x0, y0, x1, y1)
        self._defect_text = str(text or "")
        self._defect_primary = bool(primary)
        self._apply()

    def clear_defect_annotation(self) -> None:
        self._defect_rect_norm = None
        self._defect_text = ""
        self._defect_primary = False
        self._apply()

    def _apply(self) -> None:
        pix = getattr(self, "_pixmap", None)
        if pix is None:
            return

        scaled = pix.scaled(
            self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )

        if not self._defect_rect_norm:
            QLabel.setPixmap(self, scaled)
            return

        canvas = scaled.copy()
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing, True)

        x0, y0, x1, y1 = self._defect_rect_norm
        w = max(1.0, float(canvas.width()))
        h = max(1.0, float(canvas.height()))

        rx = x0 * w
        ry = y0 * h
        rw = max(8.0, (x1 - x0) * w)
        rh = max(8.0, (y1 - y0) * h)

        # 为了让操作员一眼看见，主疑点画得更粗。
        pen_width = 6 if self._defect_primary else 4
        pen = QPen(QColor("#E60000"))
        pen.setWidth(pen_width)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(rx, ry, rw, rh))

        if self._defect_text and canvas.width() >= 320:
            font = QFont()
            font.setBold(True)
            font.setPointSize(10)
            painter.setFont(font)

            metrics = painter.fontMetrics()
            text = self._defect_text
            tw = metrics.horizontalAdvance(text) + 12
            th = metrics.height() + 6

            tx = max(2, min(int(rx), canvas.width() - tw - 2))
            ty = max(th + 2, min(int(ry) - 4, canvas.height() - 2))

            painter.fillRect(
                tx, ty - th, tw, th,
                QColor("#E60000")
            )
            painter.setPen(QColor("white"))
            painter.drawText(tx + 6, ty - 4, text)

        painter.end()
        QLabel.setPixmap(self, canvas)
