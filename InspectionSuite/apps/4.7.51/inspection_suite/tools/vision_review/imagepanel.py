# -*- coding: utf-8 -*-
"""1Sample分（最大4枚）の画像表示パネルと、拡大ビューア。

原版はここで毎回「原寸デコード → コピー → 縮小」をUIスレッド上で
4回やっていた。数百回連続で送る作業なので、これが体感の重さの主因だった。

こちらでは core/imageloader.py の ImageLoader を使う。
  ・縮小デコード（原寸に展開しない）
  ・次のSampleを裏で先読み
  ・LRUキャッシュ（戻ってもデコードし直さない）

さらに、原版に無かった「画像をクリックで拡大（ホイールで拡大縮小・
ドラッグで移動）」を足してある。傷や異物を見るのに実際に要る機能。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QApplication,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.imageloader import ImageLoader
from tools.classification_ai.defect_overlay import DefectImageTile

__all__ = ["SampleImagePanel", "ImageViewerDialog", "FourImageViewerDialog"]

# ヘッダーの色。NGツールが付いている画像は赤系、そうでなければ緑系（原版と同じ）。
HEADER_NG_BG = "#FCE4D6"
HEADER_NG_FG = "#C00000"
HEADER_OK_BG = "#E2F0D9"
HEADER_OK_FG = "#375623"


class _ClickableTile(DefectImageTile):
    """クリックで拡大を要求するタイル。"""

    clicked = Signal(int)

    def __init__(self, slot: int, placeholder: str, parent=None):
        super().__init__(placeholder, parent)
        self._slot = slot
        self.setCursor(Qt.PointingHandCursor)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._slot)
        super().mouseDoubleClickEvent(event)


class SampleImagePanel(QWidget):
    """2×2で4枚を表示するパネル。

    ``show_sample(sample)`` に原版と同じ形のSample辞書を渡すだけでよい。
    """

    def __init__(self, loader: ImageLoader, parent: QWidget | None = None):
        super().__init__(parent)
        self.loader = loader
        self.loader.ready.connect(self._on_image_ready)

        self._pending: dict[str, list[ImageTile]] = {}
        self._current_paths: list[str] = ["", "", "", ""]
        self._sample = None
        self._multi_viewer: FourImageViewerDialog | None = None

        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        for i in range(2):
            grid.setRowStretch(i, 1)
            grid.setColumnStretch(i, 1)

        self.headers: list[QLabel] = []
        self.tiles: list[_ClickableTile] = []
        self.cells: list[QWidget] = []
        self._base_header_texts: list[str] = ["画像1", "画像2", "画像3", "画像4"]

        for i in range(4):
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(2)

            header = QLabel(f"画像{i + 1}")
            header.setWordWrap(True)
            header.setStyleSheet(
                f"QLabel {{ background: {HEADER_OK_BG}; color: {HEADER_OK_FG};"
                f" border: 1px solid #c8c8c8; padding: 4px 6px; font-weight: bold; }}"
            )
            cell_layout.addWidget(header)
            self.headers.append(header)

            tile = _ClickableTile(i, tr("Sampleを選択してください"))
            tile.setMinimumSize(200, 130)
            tile.clicked.connect(self._open_viewer)
            cell_layout.addWidget(tile, 1)
            self.tiles.append(tile)

            self.cells.append(cell)
            grid.addWidget(cell, i // 2, i % 2)

    # -- 表示 ---------------------------------------------------------------
    def clear(self) -> None:
        self._sample = None
        self._pending.clear()
        self._current_paths = ["", "", "", ""]
        self.clear_ai_suggestion()
        for i in range(4):
            self.headers[i].setText(f"画像{i + 1}")
            self._base_header_texts[i] = f"画像{i + 1}"
            self._set_header_style(i, False)
            self.tiles[i].set_placeholder(tr("Sampleを選択してください"))
            self.tiles[i].clear_image()
        if self._multi_viewer is not None:
            self._multi_viewer.clear_images()

    def show_sample(self, sample: dict) -> None:
        """原版 show_sample の画像部分と同じ内容を表示する。"""
        self._sample = sample
        self._pending.clear()
        self.clear_ai_suggestion()

        csv_result = sample.get("csv_result", "")
        image_tool_map = sample.get("ng_tools_by_image", {1: [], 2: [], 3: [], 4: []})
        common_tools = sample.get("common_ng_tools", [])
        display_date = sample.get("image_timestamp") or sample.get("timestamp") or "-"

        width, height = self._tile_size()

        for i in range(4):
            number = i + 1
            specific = list(image_tool_map.get(number, []) or [])
            if specific:
                shown_tools = specific
            elif csv_result == "NG":
                shown_tools = list(common_tools)
            else:
                shown_tools = []

            if shown_tools:
                tool_text = "、".join(shown_tools)
            elif csv_result:
                tool_text = tr("CSVにエラーツールなし")
            else:
                tool_text = tr("CSV未読み込み")

            header_text = (
                f"{tr('日付')}：{display_date}    {tr('画像')}{number}"
                f"    {tr('参考')}：{tool_text}"
            )
            self._base_header_texts[i] = header_text
            self.headers[i].setText(header_text)
            self._set_header_style(i, bool(shown_tools))

            info = sample.get("images", {}).get(number)
            tile = self.tiles[i]
            path = ""
            if isinstance(info, dict):
                path = info.get("path", "")

            self._current_paths[i] = path

            if not path or not os.path.isfile(path):
                tile.set_placeholder(f"Image {number}\n" + tr("画像なし"))
                tile.clear_image()
                continue

            pixmap = self.loader.request(path, width, height)
            if pixmap is not None:
                tile.set_pixmap(pixmap)
            else:
                tile.set_placeholder(tr("読み込み中..."))
                tile.clear_image()
                self._pending.setdefault(path, []).append(tile)

        # 別ウィンドウを開いている場合も、主画面の選択と常に同じSampleにする。
        if self._multi_viewer is not None:
            self._multi_viewer.set_images(self._current_paths, self._base_header_texts)

    def prefetch_samples(self, samples) -> None:
        """次に見るSampleの画像を裏で読んでおく。"""
        width, height = self._tile_size()
        paths = []
        for sample in samples:
            for info in (sample.get("images", {}) or {}).values():
                if isinstance(info, dict) and info.get("path"):
                    paths.append(info["path"])
        if paths:
            self.loader.prefetch(paths, width, height)

    # -- 内部 ---------------------------------------------------------------
    def _tile_size(self) -> tuple[int, int]:
        tile = self.tiles[0]
        # まだレイアウトが確定していないときのために下限を持たせる
        return max(tile.width(), 420), max(tile.height(), 260)

    def _set_header_style(self, index: int, is_ng: bool) -> None:
        bg = HEADER_NG_BG if is_ng else HEADER_OK_BG
        fg = HEADER_NG_FG if is_ng else HEADER_OK_FG
        self.headers[index].setStyleSheet(
            f"QLabel {{ background: {bg}; color: {fg};"
            f" border: 1px solid #c8c8c8; padding: 4px 6px; font-weight: bold; }}"
        )

    # -- AI预测性建议 -----------------------------------------------------
    def clear_ai_suggestion(self) -> None:
        """前のSampleのAI強調表示と文字を消去します。CSVの参照色は変更しません。"""
        for i in range(min(4, len(getattr(self, "cells", [])))):
            self.cells[i].setStyleSheet("")
            if i < len(getattr(self, "tiles", [])):
                self.tiles[i].clear_defect_annotation()
            if i < len(getattr(self, "headers", [])):
                self.headers[i].setStyleSheet("")
            if i < len(getattr(self, "_base_header_texts", [])):
                self.headers[i].setText(self._base_header_texts[i])

    def set_ai_suggestion(
        self,
        relative: list[float],
        highlighted: list[int],
        overall_score: float,
        threshold: float,
        view_scores: list[float] | None = None,
        view_labels: list[str] | None = None,
        suspect_index: int | None = None,
        localizations: list[dict] | None = None,
    ) -> None:
        """AIの疑い箇所を表示します。

        强调规则：
        - AIがNGと判定したView：全体を太い赤枠と薄い赤色で表示します。
        - 最も疑わしいView：タイトルに「⚠ 最も疑わしい箇所」を表示します。
        - GRAY：オレンジ色の枠
        - OK：通常表示

        relative 仍只是4张图之间的相对贡献；
        真正是否标红优先依据 view_labels / view_scores。
        """
        view_scores = list(view_scores or [])
        view_labels = list(view_labels or [])
        highlighted_set = set(highlighted or [])
        localizations = list(localizations or [])
        localization_by_view = {
            int(item.get("view_index", -1)): item
            for item in localizations
            if isinstance(item, dict)
        }

        # 即使上游 highlighted 漏了，也根据实际 View 判定补回来。
        for i in range(4):
            label = (
                str(view_labels[i]).upper()
                if i < len(view_labels)
                else ""
            )
            if label == "NG":
                highlighted_set.add(i)

        if suspect_index is None:
            if view_scores:
                suspect_index = max(
                    range(min(4, len(view_scores))),
                    key=lambda i: float(view_scores[i]),
                )
            elif relative:
                suspect_index = max(
                    range(min(4, len(relative))),
                    key=lambda i: float(relative[i]),
                )
            else:
                suspect_index = 0

        for i in range(4):
            rel = float(relative[i]) if i < len(relative) else 0.0
            score = float(view_scores[i]) if i < len(view_scores) else 0.0
            label = (
                str(view_labels[i]).upper()
                if i < len(view_labels)
                else ("NG" if i in highlighted_set else "OK")
            )

            base = (
                self._base_header_texts[i]
                if i < len(self._base_header_texts)
                else f"画像{i+1}"
            )

            if view_scores:
                detail = f"AI:{label}  NGスコア:{score:.3f}  寄与度:{rel*100:.0f}%"
            else:
                detail = f"AIの寄与度:{rel*100:.0f}%"

            loc = localization_by_view.get(i)
            if loc:
                source = str(loc.get("source", ""))
                if source:
                    detail += f"   疑い箇所：{source}"

            if i == suspect_index:
                detail += "   ⚠ 最も疑わしい箇所"

            self.headers[i].setText(base + "    " + detail)

            if loc and i < len(self.tiles):
                rect = loc.get("rect_norm")
                pct = max(0.0, min(1.0, score)) * 100.0
                self.tiles[i].set_defect_annotation(
                    rect,
                    f"AI疑似 {pct:.0f}%",
                    primary=(i == suspect_index),
                )

            if i in highlighted_set or label == "NG":
                # NG 一定明显标红：框、背景、标题三重提示。
                thickness = 8 if i == suspect_index else 6
                self.cells[i].setStyleSheet(
                    "QWidget {"
                    f" border: {thickness}px solid #D40000;"
                    " background: #FFE4E4;"
                    "}"
                )
                self.headers[i].setStyleSheet(
                    "QLabel {"
                    " background:#D40000;"
                    " color:white;"
                    " font-weight:bold;"
                    " padding:3px 6px;"
                    " border:2px solid #A00000;"
                    "}"
                )
            elif label == "GRAY":
                self.cells[i].setStyleSheet(
                    "QWidget {"
                    " border: 5px solid #F0A000;"
                    " background: #FFF4D6;"
                    "}"
                )
                self.headers[i].setStyleSheet(
                    "QLabel {"
                    " background:#FFD966;"
                    " color:#7F6000;"
                    " font-weight:bold;"
                    " padding:3px 6px;"
                    "}"
                )
            else:
                self.cells[i].setStyleSheet("")
                self.headers[i].setStyleSheet("")


    def _on_image_ready(self, path: str, pixmap, _w: int, _h: int) -> None:
        for tile in self._pending.pop(path, []):
            try:
                tile.set_pixmap(pixmap)
            except RuntimeError:
                pass

    def _open_viewer(self, slot: int) -> None:
        paths = [p for p in self._current_paths if p and os.path.isfile(p)]
        if not paths:
            return
        current = self._current_paths[slot]
        start = paths.index(current) if current in paths else 0
        ImageViewerDialog(paths, start, self).exec()

    def open_four_image_viewer(self) -> None:
        """同一Sampleの4枚を同時に大きく表示する非モーダルビューアを開く。"""
        if self._multi_viewer is None:
            self._multi_viewer = FourImageViewerDialog(self)
            self._multi_viewer.finished.connect(self._on_multi_viewer_closed)
        self._multi_viewer.set_images(self._current_paths, self._base_header_texts)
        self._multi_viewer.show()
        self._multi_viewer.raise_()
        self._multi_viewer.activateWindow()

    def _on_multi_viewer_closed(self, _result: int) -> None:
        # 閉じたウィンドウは次回必要になった時に作り直す。
        self._multi_viewer = None


class ImageViewerDialog(QDialog):
    """原寸画像を拡大して見るビューア。

    ・ホイールで拡大縮小
    ・ドラッグで移動
    ・← → で同じSampleの他の画像へ
    ・F で全体表示に戻す、1 で等倍
    """

    def __init__(self, paths: list[str], index: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.paths = paths
        self.index = max(0, min(index, len(paths) - 1))

        self.setWindowTitle(tr("画像を拡大"))
        self.resize(1100, 800)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)

        self.scene = QGraphicsScene(self)
        self.item = QGraphicsPixmapItem()
        self.scene.addItem(self.item)

        self.view = QGraphicsView(self.scene)
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        self.view.setRenderHints(self.view.renderHints())
        self.view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.view.wheelEvent = self._wheel_event  # type: ignore[method-assign]
        layout.addWidget(self.view, 1)

        bar = QHBoxLayout()
        self.caption = QLabel("")
        bar.addWidget(self.caption, 1)

        for label, slot in (
            ("← " + tr("前の画像"), lambda: self._step(-1)),
            (tr("次の画像") + " →", lambda: self._step(1)),
            (tr("全体表示") + " (F)", self._fit),
            (tr("等倍") + " (1)", self._actual_size),
            (tr("閉じる"), self.accept),
        ):
            button = QPushButton(label)
            button.clicked.connect(slot)
            bar.addWidget(button)
        layout.addLayout(bar)

        QShortcut(QKeySequence(Qt.Key_Left), self, activated=lambda: self._step(-1))
        QShortcut(QKeySequence(Qt.Key_Right), self, activated=lambda: self._step(1))
        QShortcut(QKeySequence("F"), self, activated=self._fit)
        QShortcut(QKeySequence("1"), self, activated=self._actual_size)

        self._load()

    def _load(self) -> None:
        path = self.paths[self.index]
        pixmap = QPixmap(path)
        self.item.setPixmap(pixmap)
        self.scene.setSceneRect(self.item.boundingRect())
        self.caption.setText(
            f"{self.index + 1} / {len(self.paths)}    {os.path.basename(path)}"
            f"    {pixmap.width()}×{pixmap.height()}"
        )
        self._fit()

    def _step(self, offset: int) -> None:
        new_index = self.index + offset
        if 0 <= new_index < len(self.paths):
            self.index = new_index
            self._load()

    def _fit(self) -> None:
        if not self.item.pixmap().isNull():
            self.view.fitInView(self.item, Qt.KeepAspectRatio)

    def _actual_size(self) -> None:
        self.view.resetTransform()

    def _wheel_event(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.view.scale(factor, factor)


class _ZoomImageView(QGraphicsView):
    """4分割ビューア用のView。

    初期状態は画像全体が現在の表示領域いっぱいに入る ``fit`` モード。
    ウィンドウサイズが変わった場合も、アスペクト比を維持したまま自動で
    再フィットする。ホイール操作を始めた時だけ手動ズームへ切り替える。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self._pixmap_item: QGraphicsPixmapItem | None = None
        self._auto_fit = True

    def set_pixmap_item(self, item: QGraphicsPixmapItem) -> None:
        self._pixmap_item = item

    def fit_to_image(self, enable_auto_fit: bool = True) -> None:
        """Fit the current image to the *actual* viewport size.

        ``QGraphicsView.fitInView`` was previously called before the dialog had
        finished laying itself out.  The transform therefore reflected the 500x330
        minimum size and stayed too small after the 4-up window expanded.  Computing
        the scale from ``viewport().size()`` here makes the fit deterministic and
        lets resize events keep the image matched to its tile.
        """
        if enable_auto_fit:
            self._auto_fit = True
        item = self._pixmap_item
        if item is None or item.pixmap().isNull():
            return
        rect = item.boundingRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        vp = self.viewport().size()
        # Leave a tiny safety margin so scroll bars do not appear because of rounding.
        avail_w = max(1.0, float(vp.width() - 6))
        avail_h = max(1.0, float(vp.height() - 6))
        factor = min(avail_w / rect.width(), avail_h / rect.height())
        self.resetTransform()
        self.scale(factor, factor)
        self.centerOn(item)

    def actual_size(self) -> None:
        self._auto_fit = False
        self.resetTransform()
        if self._pixmap_item is not None:
            self.centerOn(self._pixmap_item)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._auto_fit:
            self.fit_to_image(enable_auto_fit=False)

    def wheelEvent(self, event):  # noqa: N802
        self._auto_fit = False
        factor = 1.18 if event.angleDelta().y() > 0 else 1 / 1.18
        self.scale(factor, factor)


class FourImageViewerDialog(QDialog):
    """同じSampleの最大4枚を、主画面と連動して大きく表示するウィンドウ。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("4枚同時拡大"))
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        width = min(1700, int(available.width() * .92)) if available else 1400
        height = min(1000, int(available.height() * .88)) if available else 850
        self.resize(max(1, width), max(1, height))
        self.setModal(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        note = QLabel(tr("主画面のSample選択と同期します。各画像はホイールで拡大縮小、ドラッグで移動できます。"))
        note.setStyleSheet("color: #555;")
        layout.addWidget(note)

        grid = QGridLayout()
        grid.setSpacing(8)
        self.captions: list[QLabel] = []
        self.scenes: list[QGraphicsScene] = []
        self.items: list[QGraphicsPixmapItem] = []
        self.views: list[_ZoomImageView] = []

        for index in range(4):
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(3)

            caption = QLabel(f"{tr('画像')}{index + 1}")
            caption.setWordWrap(True)
            caption.setStyleSheet("background:#f0f0f0; border:1px solid #c8c8c8; padding:4px; font-weight:bold;")
            cell_layout.addWidget(caption)
            self.captions.append(caption)

            scene = QGraphicsScene(cell)
            item = QGraphicsPixmapItem()
            scene.addItem(item)
            view = _ZoomImageView(cell)
            view.setScene(scene)
            view.set_pixmap_item(item)
            view.setMinimumSize(260, 180)
            view.setStyleSheet("background:#202020; border:1px solid #777;")
            cell_layout.addWidget(view, 1)
            self.scenes.append(scene)
            self.items.append(item)
            self.views.append(view)
            grid.addWidget(cell, index // 2, index % 2)

        for i in range(2):
            grid.setRowStretch(i, 1)
            grid.setColumnStretch(i, 1)
        layout.addLayout(grid, 1)

        bar = QHBoxLayout()
        self.sample_label = QLabel("")
        bar.addWidget(self.sample_label, 1)
        fit_button = QPushButton(tr("全体表示"))
        fit_button.clicked.connect(self.fit_all)
        bar.addWidget(fit_button)
        actual_button = QPushButton(tr("全て等倍"))
        actual_button.clicked.connect(self.actual_size_all)
        bar.addWidget(actual_button)
        close_button = QPushButton(tr("閉じる"))
        close_button.clicked.connect(self.close)
        bar.addWidget(close_button)
        layout.addLayout(bar)

    def clear_images(self) -> None:
        self.sample_label.setText(tr("Sampleを選択してください"))
        for index, item in enumerate(self.items):
            item.setPixmap(QPixmap())
            self.scenes[index].setSceneRect(0, 0, 1, 1)
            self.captions[index].setText(f"{tr('画像')}{index + 1}")

    def set_images(self, paths: list[str], captions: list[str]) -> None:
        available = 0
        for index in range(4):
            path = paths[index] if index < len(paths) else ""
            caption = captions[index] if index < len(captions) else f"{tr('画像')}{index + 1}"
            self.captions[index].setText(caption)
            pixmap = QPixmap(path) if path and os.path.isfile(path) else QPixmap()
            self.items[index].setPixmap(pixmap)
            self.scenes[index].setSceneRect(self.items[index].boundingRect())
            if pixmap.isNull():
                self.captions[index].setText(caption + "\n" + tr("画像なし"))
            else:
                available += 1
        self.sample_label.setText(f"{tr('表示中の画像')}：{available} / 4")
        self.fit_all()

    def fit_all(self) -> None:
        # Fit against each tile's current viewport size, and keep following later
        # window/layout resizes until the user starts manual wheel zooming.
        for view, item in zip(self.views, self.items):
            if not item.pixmap().isNull():
                view.fit_to_image(enable_auto_fit=True)

    def actual_size_all(self) -> None:
        for view in self.views:
            view.actual_size()
