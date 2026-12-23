# -*- coding: utf-8 -*-
"""画像の上で切り取り範囲をドラッグ指定する部品。

原版【模块09】は tk.Canvas に矩形とハンドルを自前で描き、押した座標が
どのハンドルの近くかを毎回計算していた。拡大縮小もできない。

こちらは QGraphicsView に置き換えてある。
  ・ホイールで拡大縮小、ドラッグでスクロール（細かい位置合わせができる）
  ・枠は8方向のハンドルで変形、内側をドラッグで移動
  ・枠の外は暗く落として、切り取り結果が一目で分かる
  ・座標は常に「元画像のピクセル」で扱う（表示倍率に影響されない）

将来 ROI を指定したくなる場面（模块10のAI側など）でもそのまま使える。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
)

__all__ = ["CropView"]

HANDLE_PX = 9          # ハンドルの見た目の大きさ（画面上のピクセル）
MIN_SIZE_PX = 4        # 切り取り枠の最小サイズ（元画像のピクセル）

# ハンドルの位置。(x方向, y方向) で -1=左/上, 0=中央, 1=右/下
_HANDLES = [
    (-1, -1), (0, -1), (1, -1),
    (-1, 0), (1, 0),
    (-1, 1), (0, 1), (1, 1),
]

_CURSORS = {
    (-1, -1): Qt.SizeFDiagCursor, (1, 1): Qt.SizeFDiagCursor,
    (1, -1): Qt.SizeBDiagCursor, (-1, 1): Qt.SizeBDiagCursor,
    (0, -1): Qt.SizeVerCursor, (0, 1): Qt.SizeVerCursor,
    (-1, 0): Qt.SizeHorCursor, (1, 0): Qt.SizeHorCursor,
}


class _CropRectItem(QGraphicsObject):
    """切り取り枠。座標はシーン座標＝元画像のピクセル座標。"""

    changed = Signal()

    def __init__(self, image_rect: QRectF, parent=None):
        super().__init__(parent)
        self._image_rect = QRectF(image_rect)
        self._rect = QRectF(image_rect)
        self._mode = None          # None / "move" / (hx, hy)
        self._press_scene = QPointF()
        self._press_rect = QRectF()
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.ItemIsFocusable, True)

    # -- 形 -----------------------------------------------------------------
    def boundingRect(self) -> QRectF:  # noqa: N802
        # 枠の外を暗くするので、画像全体が描画範囲になる
        margin = self._handle_size()
        return self._image_rect.adjusted(-margin, -margin, margin, margin)

    def crop_rect(self) -> QRectF:
        return QRectF(self._rect)

    def set_crop_rect(self, rect: QRectF, notify: bool = True) -> None:
        self.prepareGeometryChange()
        self._rect = self._clamp(QRectF(rect))
        self.update()
        if notify:
            self.changed.emit()

    def set_image_rect(self, rect: QRectF) -> None:
        self.prepareGeometryChange()
        self._image_rect = QRectF(rect)
        self._rect = QRectF(rect)
        self.update()

    def _handle_size(self) -> float:
        """画面上で常に同じ大きさに見えるよう、表示倍率で割る。"""
        views = self.scene().views() if self.scene() else []
        scale = views[0].transform().m11() if views else 1.0
        return HANDLE_PX / max(scale, 0.01)

    def _clamp(self, rect: QRectF) -> QRectF:
        rect = rect.normalized()
        bounds = self._image_rect
        x0 = max(bounds.left(), min(rect.left(), bounds.right() - MIN_SIZE_PX))
        y0 = max(bounds.top(), min(rect.top(), bounds.bottom() - MIN_SIZE_PX))
        x1 = min(bounds.right(), max(rect.right(), x0 + MIN_SIZE_PX))
        y1 = min(bounds.bottom(), max(rect.bottom(), y0 + MIN_SIZE_PX))
        return QRectF(QPointF(x0, y0), QPointF(x1, y1))

    # -- 描画 ---------------------------------------------------------------
    def paint(self, painter: QPainter, _option, _widget=None) -> None:
        painter.setRenderHint(QPainter.Antialiasing, False)

        # 枠の外を暗く落とす
        outside = QPainterPath()
        outside.addRect(self._image_rect)
        inner = QPainterPath()
        inner.addRect(self._rect)
        painter.fillPath(outside.subtracted(inner), QBrush(QColor(0, 0, 0, 120)))

        scale = max(self._handle_size() / HANDLE_PX, 0.0001)

        # 枠線（白と黒の二重線にして、明るい画像でも暗い画像でも見えるように）
        painter.setPen(QPen(QColor(0, 0, 0, 200), 3 * scale))
        painter.drawRect(self._rect)
        painter.setPen(QPen(QColor(255, 255, 255), 1 * scale))
        painter.drawRect(self._rect)

        # 三分割のガイド線
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1 * scale, Qt.DashLine))
        for i in (1, 2):
            x = self._rect.left() + self._rect.width() * i / 3
            y = self._rect.top() + self._rect.height() * i / 3
            painter.drawLine(QPointF(x, self._rect.top()), QPointF(x, self._rect.bottom()))
            painter.drawLine(QPointF(self._rect.left(), y), QPointF(self._rect.right(), y))

        # ハンドル
        painter.setPen(QPen(QColor(0, 0, 0), 1 * scale))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        for handle in _HANDLES:
            painter.drawRect(self._handle_rect(handle))

    def _handle_rect(self, handle) -> QRectF:
        size = self._handle_size()
        hx, hy = handle
        cx = {-1: self._rect.left(), 0: self._rect.center().x(), 1: self._rect.right()}[hx]
        cy = {-1: self._rect.top(), 0: self._rect.center().y(), 1: self._rect.bottom()}[hy]
        return QRectF(cx - size / 2, cy - size / 2, size, size)

    def _hit_handle(self, pos: QPointF):
        for handle in _HANDLES:
            if self._handle_rect(handle).contains(pos):
                return handle
        return None

    # -- マウス -------------------------------------------------------------
    def hoverMoveEvent(self, event):  # noqa: N802
        handle = self._hit_handle(event.pos())
        if handle is not None:
            self.setCursor(_CURSORS.get(handle, Qt.SizeAllCursor))
        elif self._rect.contains(event.pos()):
            self.setCursor(Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.CrossCursor)
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            super().mousePressEvent(event)
            return
        self._press_scene = event.scenePos()
        self._press_rect = QRectF(self._rect)

        handle = self._hit_handle(event.pos())
        if handle is not None:
            self._mode = handle
        elif self._rect.contains(event.pos()):
            self._mode = "move"
        else:
            # 枠の外から引くと、その場で新しい枠を作る
            self._mode = (1, 1)
            self._press_rect = QRectF(event.scenePos(), event.scenePos())
            self.set_crop_rect(self._press_rect)
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._mode is None:
            super().mouseMoveEvent(event)
            return

        delta = event.scenePos() - self._press_scene
        rect = QRectF(self._press_rect)

        if self._mode == "move":
            rect.translate(delta)
            bounds = self._image_rect
            if rect.left() < bounds.left():
                rect.translate(bounds.left() - rect.left(), 0)
            if rect.top() < bounds.top():
                rect.translate(0, bounds.top() - rect.top())
            if rect.right() > bounds.right():
                rect.translate(bounds.right() - rect.right(), 0)
            if rect.bottom() > bounds.bottom():
                rect.translate(0, bounds.bottom() - rect.bottom())
            self.prepareGeometryChange()
            self._rect = rect
            self.update()
            self.changed.emit()
        else:
            hx, hy = self._mode
            if hx == -1:
                rect.setLeft(rect.left() + delta.x())
            elif hx == 1:
                rect.setRight(rect.right() + delta.x())
            if hy == -1:
                rect.setTop(rect.top() + delta.y())
            elif hy == 1:
                rect.setBottom(rect.bottom() + delta.y())
            self.set_crop_rect(rect)
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._mode = None
        event.accept()


class CropView(QGraphicsView):
    """画像を表示し、その上で切り取り範囲を指定するビュー。

    座標のやり取りは常に「元画像のピクセル」。表示倍率は関係しない。
    """

    crop_changed = Signal(int, int, int, int)   # x, y, 幅, 高さ

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHints(QPainter.SmoothPixmapTransform)
        self.setBackgroundBrush(QBrush(QColor("#333333")))
        self.setAlignment(Qt.AlignCenter)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setMinimumSize(360, 260)

        self._pixmap_item: QGraphicsPixmapItem | None = None
        self._crop_item: _CropRectItem | None = None
        self._image_size = (0, 0)

    # -- 画像 ---------------------------------------------------------------
    def set_image(self, path: str) -> bool:
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return False

        self._scene.clear()
        self._pixmap_item = self._scene.addPixmap(pixmap)
        self._pixmap_item.setZValue(0)
        self._image_size = (pixmap.width(), pixmap.height())
        image_rect = QRectF(0, 0, pixmap.width(), pixmap.height())
        self._scene.setSceneRect(image_rect)

        self._crop_item = _CropRectItem(image_rect)
        self._crop_item.setZValue(10)
        self._crop_item.changed.connect(self._emit_crop)
        self._scene.addItem(self._crop_item)

        self.fit()
        self._emit_crop()
        return True

    def image_size(self) -> tuple[int, int]:
        return self._image_size

    def has_image(self) -> bool:
        return self._pixmap_item is not None

    # -- 切り取り範囲 -------------------------------------------------------
    def crop_box(self) -> tuple[int, int, int, int]:
        """(x0, y0, x1, y1) を元画像のピクセルで返す。PIL の crop と同じ並び。"""
        if self._crop_item is None:
            return (0, 0, 0, 0)
        r = self._crop_item.crop_rect()
        return (int(round(r.left())), int(round(r.top())),
                int(round(r.right())), int(round(r.bottom())))

    def set_crop_box(self, x0: float, y0: float, x1: float, y1: float) -> None:
        if self._crop_item is None:
            return
        self._crop_item.set_crop_rect(QRectF(QPointF(x0, y0), QPointF(x1, y1)))

    def reset_to_full(self) -> None:
        if self._crop_item is None:
            return
        w, h = self._image_size
        self._crop_item.set_crop_rect(QRectF(0, 0, w, h))

    def _emit_crop(self) -> None:
        x0, y0, x1, y1 = self.crop_box()
        self.crop_changed.emit(x0, y0, x1 - x0, y1 - y0)

    # -- 表示倍率 -----------------------------------------------------------
    def fit(self) -> None:
        if self._pixmap_item is not None:
            self.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
            if self._crop_item is not None:
                self._crop_item.update()

    def zoom(self, factor: float) -> None:
        self.scale(factor, factor)
        if self._crop_item is not None:
            self._crop_item.update()

    def actual_size(self) -> None:
        self.resetTransform()
        if self._crop_item is not None:
            self._crop_item.update()

    def wheelEvent(self, event):  # noqa: N802
        if self._pixmap_item is None:
            return
        self.zoom(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
