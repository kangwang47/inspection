"""Folder-based original-pixel gallery integrated into InspectionSuite."""
from pathlib import Path
import html
import os
import tempfile
import time
from collections import OrderedDict

from PySide6.QtCore import Qt, QThreadPool, QTimer, QMimeData, QUrl, QSize, QByteArray
from PySide6.QtGui import QIcon, QPixmap, QImage, QDrag
from PySide6.QtWidgets import (QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QSplitter, QTreeWidget, QTreeWidgetItem, QListWidget, QListWidgetItem,
    QAbstractItemView, QFileDialog, QDoubleSpinBox, QMessageBox, QCheckBox)
from core.toolbase import ToolTab
from core.paths import data_path
from core.settings import JsonStore
from .core import make_composite_drag_png, make_original_drag_png
from .database import LibraryDB
from .workers import ImportWorker, ThumbnailWorker


class GalleryList(QListWidget):
    def startDrag(self, _actions):
        self.owner.drag_images(self.selectedItems())


class ImageGalleryTool(ToolTab):
    TITLE = '画像一覧・Office貼り付け'
    def build(self):
        self.store = JsonStore('gallery_settings.json')
        self.db = LibraryDB(data_path('gallery', 'library.sqlite3'))
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.import_pool = QThreadPool(self)
        self.import_pool.setMaxThreadCount(1)
        self.temp = Path(tempfile.mkdtemp(prefix='InspectionSuite_Gallery_'))
        self.cache = OrderedDict()
        self.pending = set()
        self.generation = 0
        self.import_jobs = 0
        self.items_by_path = {}
        self.composite_paths = []
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        for text, callback in [('画像を追加', self.add_images), ('フォルダーを追加', self.add_folder)]:
            button = QPushButton(text); button.clicked.connect(callback); bar.addWidget(button)
        remove = QPushButton('登録を解除'); remove.setToolTip('選択した登録のみ解除します。原画像は削除しません。'); remove.clicked.connect(self.remove_selected); bar.addWidget(remove)
        layout.addLayout(bar)
        bar = QHBoxLayout()
        self.search = QLineEdit(); self.search.setPlaceholderText('ファイル名・パスを検索'); bar.addWidget(self.search, 1)
        self.zoom = QDoubleSpinBox(); self.zoom.setRange(80, 360); self.zoom.setValue(160); self.zoom.setSuffix(' px')
        bar.addWidget(QLabel('表示サイズ')); bar.addWidget(self.zoom)
        layout.addLayout(bar)
        self.split = QSplitter()
        self.folders = QTreeWidget(); self.folders.setHeaderLabel('フォルダー'); self.folders.setMinimumWidth(0)
        self.images = GalleryList(); self.images.owner = self
        self.images.setViewMode(QListWidget.IconMode); self.images.setResizeMode(QListWidget.Adjust)
        self.images.setMovement(QListWidget.Static); self.images.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.images.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.images.setDragEnabled(True); self.images.setSpacing(10)
        self.split.addWidget(self.folders); self.split.addWidget(self.images); self.split.setStretchFactor(1, 1); self.split.setSizes([240, 800])
        layout.addWidget(self.split, 1)
        output = QHBoxLayout()
        self.width_cm = QDoubleSpinBox(); self.height_cm = QDoubleSpinBox()
        for widget, key in [(self.width_cm, 'width'), (self.height_cm, 'height')]:
            widget.setRange(0.5, 100); widget.setDecimals(1); widget.setSuffix(' cm'); widget.setValue(float(self.store.get(key, 5)))
        output.addWidget(QLabel('貼り付け枠：幅')); output.addWidget(self.width_cm)
        output.addWidget(QLabel('高さ')); output.addWidget(self.height_cm)
        self.combine_four = QCheckBox('4枚を合成')
        self.combine_four.setToolTip('撮影日に関係なく、画像を4枚チェックします。チェック順に左上、右上、左下、右下へ配置します。')
        output.addWidget(self.combine_four)
        self.composite_count = QLabel()
        output.addWidget(self.composite_count)
        self.clear_composite = QPushButton('チェックを解除')
        self.clear_composite.clicked.connect(self.clear_composite_checks)
        output.addWidget(self.clear_composite)
        self.update_composite_controls()
        output.addStretch(1)
        layout.addLayout(output)
        hint = QLabel('元の画素数を保持・縦横比を維持・PPI自動計算（貼り付け先の表示サイズは環境により異なります）'); hint.setWordWrap(True); layout.addWidget(hint)
        self.status = QLabel('画像またはフォルダーを追加してください。Ctrl / Shiftで複数選択してExcel／Word／PowerPointへドラッグできます。')
        self.status.setWordWrap(True); layout.addWidget(self.status)
        self.search_timer = QTimer(self); self.search_timer.setSingleShot(True); self.search_timer.setInterval(250)
        self.search_timer.timeout.connect(self.refresh_images)
        self.search.textChanged.connect(lambda _: self.search_timer.start())
        self.folders.currentItemChanged.connect(lambda *_: self.refresh_images())
        self.zoom.valueChanged.connect(self.apply_zoom)
        self.combine_four.toggled.connect(self.refresh_images)
        self.images.model().dataChanged.connect(self.composite_check_changed)
        self.images.itemSelectionChanged.connect(self.update_drag_status)
        self.images.itemDoubleClicked.connect(lambda item: __import__('PySide6.QtGui', fromlist=['QDesktopServices']).QDesktopServices.openUrl(QUrl.fromLocalFile(item.data(Qt.UserRole))))
        self.apply_zoom(); self.refresh_folders()
        self.preview_failures = set()
        self.preview_timer = QTimer(self); self.preview_timer.setInterval(100); self.preview_timer.timeout.connect(self.load_visible_previews); self.preview_timer.start()
        self.setAcceptDrops(True)

    def apply_zoom(self, *_):
        size = int(self.zoom.value()); self.images.setIconSize(QSize(size, size)); self.images.setGridSize(QSize(size + 35, size + 55))

    def remove_selected(self):
        paths = [item.data(Qt.UserRole) for item in self.images.selectedItems()]
        self.db.remove_paths(paths)
        self.composite_paths = [path for path in self.composite_paths if path not in paths]
        self.refresh_folders()

    def add_images(self):
        files, _ = QFileDialog.getOpenFileNames(self, '画像を追加', '', '画像 (*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp *.mpo)')
        if files: self.import_paths(files)

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, 'フォルダーを追加')
        if folder: self.import_paths([folder])

    def import_paths(self, paths):
        self.status.setText('画像を登録しています… 原画像はコピー・移動しません。')
        self.import_jobs += 1
        worker = ImportWorker(paths, excluded_roots=[str(self.temp)])
        worker.signals.finished.connect(self.import_finished)
        worker.signals.failed.connect(self.import_failed)
        worker.signals.progress.connect(lambda current, total, path: self.status.setText(f'登録中 {current}/{total} · {Path(path).name}'))
        self.import_pool.start(worker)

    def import_failed(self, error):
        self.import_jobs -= 1; self.status.setText("登録失敗：" + error)

    def import_finished(self, records):
        self.import_jobs -= 1
        self.db.upsert_many(records); self.refresh_folders()
        self.status.setText(f'{len(records)}件を登録しました。原画像はそのまま保持しています。')

    def refresh_folders(self):
        previous = self.folders.currentItem()
        selected = previous.data(0, Qt.UserRole) if previous else ''
        self.folders.blockSignals(True); self.folders.clear()
        all_item = QTreeWidgetItem(['すべての画像']); all_item.setData(0, Qt.UserRole, ''); self.folders.addTopLevelItem(all_item)
        nodes = {}; wanted = all_item
        directories = [Path(row[0]) for row in self.db.conn.execute('SELECT DISTINCT source_dir FROM images ORDER BY source_dir')]
        try:
            common = Path(os.path.commonpath([str(path) for path in directories])) if directories else None
        except ValueError:
            common = None
        for path in directories:
            chain = list(reversed([path, *path.parents]))
            if common is not None:
                chain = chain[chain.index(common):]
            parent = None
            for directory in chain:
                key = str(directory)
                if key not in nodes:
                    node = QTreeWidgetItem([directory.name or directory.anchor]); node.setData(0, Qt.UserRole, key); node.setToolTip(0, key)
                    if parent: parent.addChild(node)
                    else: self.folders.addTopLevelItem(node)
                    nodes[key] = node
                parent = nodes[key]
            if selected in nodes: wanted = nodes[selected]
        self.folders.expandToDepth(1)
        self.folders.setCurrentItem(wanted); self.folders.blockSignals(False); self.refresh_images()

    def refresh_images(self):
        self.generation += 1; self.images.clear(); self.items_by_path.clear()
        node = self.folders.currentItem(); folder = node.data(0, Qt.UserRole) if node else ''
        search = self.search.text().strip().casefold()
        for row in self.db.conn.execute('SELECT path, filename FROM images ORDER BY source_dir, filename'):
            path, name = row
            if folder and not Path(path).is_relative_to(Path(folder)): continue
            if search and search not in path.casefold(): continue
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            if self.combine_four.isChecked():
                item.setCheckState(Qt.Checked if path in self.composite_paths else Qt.Unchecked)
            self.images.addItem(item)
            self.items_by_path[path] = item
        self.update_drag_status()

    def update_composite_controls(self):
        enabled = self.combine_four.isChecked()
        self.composite_count.setVisible(enabled)
        self.composite_count.setText(f'チェック済み {len(self.composite_paths)}/4枚')
        self.clear_composite.setVisible(enabled)
        self.clear_composite.setEnabled(bool(self.composite_paths))

    def clear_composite_checks(self):
        paths = self.composite_paths.copy()
        self.composite_paths.clear()
        for path in paths:
            item = self.items_by_path.get(path)
            if item is not None and self.combine_four.isChecked():
                item.setCheckState(Qt.Unchecked)
        self.update_drag_status()

    def composite_check_changed(self, first, last, roles):
        if not self.combine_four.isChecked() or Qt.CheckStateRole not in roles:
            return
        for row in range(first.row(), last.row() + 1):
            item = self.images.item(row)
            path = item.data(Qt.UserRole)
            if item.checkState() == Qt.Checked and path not in self.composite_paths:
                if len(self.composite_paths) == 4:
                    item.setCheckState(Qt.Unchecked)
                    self.status.setText('最大4枚です。入れ替えるには、先にチェックを1枚外してください。')
                    return
                self.composite_paths.append(path)
            elif item.checkState() == Qt.Unchecked and path in self.composite_paths:
                self.composite_paths.remove(path)
        self.update_drag_status()

    def update_drag_status(self, *_):
        self.update_composite_controls()
        if self.combine_four.isChecked():
            self.status.setText(
                '合成する画像を4枚チェックし、そのうち1枚をOfficeへドラッグしてください。'
                'フォルダーや検索を切り替えてもチェックは保持されます。')
        else:
            self.status.setText(
                f'{self.images.count()}件 · 選択してExcel／Word／PowerPointへドラッグ。表示枠内に縦横比を保って収めます。')

    def load_visible_previews(self):
        if not self.isVisible(): return
        viewport = self.images.viewport().rect()
        grid = self.images.gridSize()
        columns = max(1, viewport.width() // max(1, grid.width()))
        first = (self.images.verticalScrollBar().value() // max(1, grid.height())) * columns
        count = columns * (viewport.height() // max(1, grid.height()) + 3)
        for row in range(first, min(self.images.count(), first + count)):
            item = self.images.item(row); path = item.data(Qt.UserRole)
            if not self.images.visualItemRect(item).intersects(viewport): continue
            cached = self.cache.get(path)
            if cached:
                item.setIcon(cached); continue
            if path in self.pending or path in self.preview_failures or len(self.pending) >= 8: continue
            self.pending.add(path); worker = ThumbnailWorker(path, 360)
            worker.signals.finished.connect(self.preview_ready)
            worker.signals.failed.connect(self.preview_failed)
            self.pool.start(worker)

    def preview_ready(self, path, size, data):
        self.pending.discard(path)
        pix = QPixmap(); pix.loadFromData(data); icon = QIcon(pix)
        self.cache[path] = icon; self.cache.move_to_end(path)
        while len(self.cache) > 256: self.cache.popitem(last=False)
        item = self.items_by_path.get(path)
        if item is not None: item.setIcon(icon)

    def preview_failed(self, path, size, error):
        self.pending.discard(path); self.preview_failures.add(path)
        item = self.items_by_path.get(path)
        if item: item.setToolTip(path + '\nプレビュー失敗：' + error)

    def drag_images(self, items):
        if not items: return
        try:
            items = sorted(items, key=self.images.row)
            urls = []
            if self.combine_four.isChecked():
                paths = self.composite_paths.copy()
                if len(paths) != 4:
                    QMessageBox.information(self, '合成する画像を選択', '画像を4枚チェックしてからドラッグしてください。')
                    return
                if not any(item.data(Qt.UserRole) in paths for item in items):
                    QMessageBox.information(self, '合成する画像を選択', 'チェック済みの画像をドラッグしてください。')
                    return
                target = Path(str(self.temp)) / f'composite_{time.time_ns()}.png'
                width, height, ppi = make_composite_drag_png(
                    paths, target, self.width_cm.value(), self.height_cm.value())
                urls.append(QUrl.fromLocalFile(str(target)))
                for path in paths:
                    self.db.mark_dragged(path, time.time())
                drag_summary = f'4枚を原画素のまま2×2合成（{width}×{height}px、{ppi:.0f} PPI）してOfficeへドラッグしました。'
            else:
                for number, item in enumerate(items):
                    target = Path(str(self.temp)) / f'image_{time.time_ns()}_{number}.png'
                    make_original_drag_png(item.data(Qt.UserRole), target, self.width_cm.value(), self.height_cm.value())
                    urls.append(QUrl.fromLocalFile(str(target)))
                    self.db.mark_dragged(item.data(Qt.UserRole), time.time())
                drag_summary = f'{len(urls)}件の原画素PNGを作成し、Officeへドラッグします。貼り付け後の表示サイズ・圧縮設定をご確認ください。'
            # Office applications accept different native OLE formats depending on
            # the target. Keep the file-drop URLs used by Excel/Explorer, and also
            # expose PNG bytes, a native image (CF_DIB via Qt), and HTML image markup
            # for Word/PowerPoint. This lets each target request the format it knows.
            mime = QMimeData()
            mime.setUrls(urls)
            image_sources = []
            for url in urls:
                local_path = Path(url.toLocalFile())
                image_sources.append((url, local_path))
            html_images = []
            for url, local_path in image_sources:
                src = html.escape(url.toString(QUrl.FullyEncoded), quote=True)
                alt = html.escape(local_path.name, quote=True)
                html_images.append(f'<img src="{src}" alt="{alt}" style="max-width:100%;height:auto">')
            mime.setHtml('<html><body>' + ''.join(f'<p>{item}</p>' for item in html_images) + '</body></html>')
            if len(image_sources) == 1:
                image_bytes = image_sources[0][1].read_bytes()
                image = QImage(image_sources[0][0].toLocalFile())
                if not image.isNull():
                    mime.setImageData(image)  # Qt provides CF_DIB to Windows OLE clients.
                    mime.setData('image/png', QByteArray(image_bytes))
                    # PNG is a commonly negotiated Windows clipboard format in Office.
                    mime.setData('application/x-qt-windows-mime;value="PNG"', QByteArray(image_bytes))
            drag = QDrag(self.images); drag.setMimeData(mime); drag.exec(Qt.CopyAction)
            self.status.setText(drag_summary)
        except Exception as exc:
            QMessageBox.warning(self, 'ドラッグ出力失敗', str(exc))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths: self.import_paths(paths); event.acceptProposedAction()

    def on_close(self):
        if self.pending or self.import_jobs or self.pool.activeThreadCount() or self.import_pool.activeThreadCount():
            self.status.setText('画像処理が完了してから閉じてください。'); return False
        self.preview_timer.stop(); self.search_timer.stop()
        self.store.update({'width': self.width_cm.value(), 'height': self.height_cm.value()}); self.store.save()
        self.db.close()
        # Retain drag outputs until OS temporary-file maintenance; Excel may read them late.
        pass
        return True
