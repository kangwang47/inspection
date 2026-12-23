# -*- coding: utf-8 -*-
"""画像の高速読み込み（縮小デコード + バックグラウンド先読み + キャッシュ）。

原版の問題点
------------
原版は、行を切り替えるたびに UIスレッド上で 4〜20枚の JPEG を
「原寸で完全にデコード → コピー → 縮小」していた。
2000x1500 の検査画像だと 1回の切り替えで数百ミリ秒固まる。
人工分類のように何百回も連続で送る作業では、これが体感の「重さ」になる。

ここでの対策は3つ
-----------------
1. **縮小デコード**  QImageReader.setScaledSize() を使うと、JPEGを
   原寸に展開せず、必要なサイズで直接デコードできる（libjpeg のスケール
   デコード）。大きい画像ほど効き、数倍〜10倍速くなる。
2. **先読み**  次に見るであろう画像を、QThreadPool のワーカーで
   あらかじめデコードしておく。ユーザーが送った瞬間には出来上がっている。
3. **LRUキャッシュ**  直近に使ったものは保持する。行き来しても再デコード
   しない。

使い方::

    loader = ImageLoader(self)
    loader.ready.connect(self._on_image_ready)

    pix = loader.request(path, 260, 150)   # あればその場で返る
    if pix is None:
        ...                                 # 後から ready シグナルで届く
    loader.prefetch(next_paths, 260, 150)   # 先読み
"""

from __future__ import annotations

import os
from collections import OrderedDict, deque

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtWidgets import QLabel

from .load_governor import get_load_governor

__all__ = ["ImageLoader", "ImageTile"]

# キャッシュキーには更新時刻も含める。画像を振り分けで移動・差し替えしても
# 古い絵が残らないようにするため。
_CacheKey = tuple


def _cache_key(path: str, width: int, height: int) -> _CacheKey:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    return (os.path.abspath(path), round(mtime, 3), width, height)


def _decode_scaled(path: str, width: int, height: int) -> QImage | None:
    """box(width x height) に収まるサイズで、縮小しながらデコードする。"""
    reader = QImageReader(path)
    reader.setAutoTransform(True)  # EXIFの回転を反映
    size = reader.size()

    if size.isValid() and size.width() > 0 and size.height() > 0:
        scale = min(width / size.width(), height / size.height(), 1.0)
        target = QSize(max(1, int(size.width() * scale)), max(1, int(size.height() * scale)))
        reader.setScaledSize(target)

    image = reader.read()
    if image.isNull():
        return None
    if not size.isValid():
        # サイズが事前に取れない形式は、読んでから縮める
        image = image.scaled(width, height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return image


class _DecodeTask(QRunnable):
    """ワーカースレッドで1枚デコードする。QPixmapはUIスレッド専用なので
    ここでは QImage までしか作らない。"""

    def __init__(self, emitter: "_Emitter", generation: int, kind: str, key: _CacheKey, path: str, width: int, height: int):
        super().__init__()
        self.setAutoDelete(True)
        self._emitter = emitter
        self._generation = generation
        self._kind = kind
        self._key = key
        self._path = path
        self._width = width
        self._height = height

    def run(self) -> None:  # pragma: no cover - スレッド実行
        governor = get_load_governor()
        # idle先読みは、ユーザー操作中/大型I/O中ならその1枚すら読まない。
        # 次のidle timerで必要なら再度要求される。
        if self._kind == "bg" and not governor.allow_idle_io():
            try:
                self._emitter.decoded.emit(self._generation, self._kind, self._key, self._path, None)
            except RuntimeError:
                pass
            return
        if self._kind == "bg":
            governor.cooperate("idle")
        try:
            image = _decode_scaled(self._path, self._width, self._height)
        except Exception:
            image = None
        try:
            self._emitter.decoded.emit(self._generation, self._kind, self._key, self._path, image)
        except RuntimeError:
            # 読み込み中にツールが閉じられた場合
            pass


class _Emitter(QObject):
    decoded = Signal(int, str, object, str, object)


class ImageLoader(QObject):
    """縮小デコード + foreground優先 + 有限background先読み + LRU cache."""

    ready = Signal(str, QPixmap, int, int)

    def __init__(self, parent: QObject | None = None, cache_size: int = 512, max_threads: int = 2,
                 max_cache_mb: int = 192, prefetch_threads: int = 1, max_prefetch_pending: int = 768,
                 prefetch_queue_depth: int = 4):
        super().__init__(parent)
        self._cache: "OrderedDict[_CacheKey, QPixmap]" = OrderedDict()
        self._cache_size = max(8, cache_size)
        self._max_cache_bytes = max(32, max_cache_mb) * 1024 * 1024
        self._cache_bytes = 0
        self._pending_fg: set[_CacheKey] = set()
        self._pending_bg: set[_CacheKey] = set()
        self._pending_bg_desc: set[tuple[str, int, int]] = set()
        self._prefetch_backlog = deque()
        self._prefetch_backlog_set: set[tuple[str, int, int]] = set()
        self._prefetch_queue_depth = max(1, min(int(prefetch_queue_depth), 8))
        self._fg_generation = 0
        self._bg_generation = 0
        self._closed = False
        self._max_prefetch_pending = max(8, max_prefetch_pending)

        self._pool = QThreadPool(self)
        # 現在表示用でも無制限に並列decodeしない。GUI/OSに少なくとも余地を残す。
        cpu_cap = max(1, (os.cpu_count() or 2) - 2)
        self._pool.setMaxThreadCount(max(1, min(max_threads, 2, cpu_cap)))
        self._prefetch_pool = QThreadPool(self)
        self._prefetch_pool.setMaxThreadCount(1)  # idle prefetch must never compete with foreground throughput

        self._emitter = _Emitter(self)
        self._emitter.decoded.connect(self._on_decoded)
        self._governor = get_load_governor()
        self._governor.heavy_state_changed.connect(self._on_heavy_state_changed)

    def _on_heavy_state_changed(self, active: bool) -> None:
        if active and not self._closed:
            # ZIP/CSV/Excel等のheavy I/Oが始まった瞬間、未開始の画像先読みは破棄。
            self.cancel_prefetch()

    def request(self, path: str, width: int, height: int) -> QPixmap | None:
        # ユーザーが今見たい画像。idle workerより優先させるため操作として記録する。
        get_load_governor().mark_user_activity()
        if not path or not os.path.isfile(path):
            return None
        key = _cache_key(path, width, height)
        pix = self._cache.get(key)
        if pix is not None:
            self._cache.move_to_end(key)
            return pix
        if key not in self._pending_fg:
            self._pending_fg.add(key)
            self._pool.start(_DecodeTask(self._emitter, self._fg_generation, "fg", key, path, width, height))
        return None

    def prefetch(self, paths, width: int, height: int) -> int:
        """Bounded idle warming. Returns number of accepted images.

        Important: a 3× viewport may represent hundreds of image paths.  Do not
        stat every file and enqueue hundreds of QRunnables on the GUI thread.
        We only store lightweight path descriptors here and keep at most a few
        decode tasks actually submitted to the single background worker.
        """
        governor = get_load_governor()
        if not governor.allow_idle_io():
            return 0

        accepted = 0
        total_queued = len(self._prefetch_backlog) + len(self._pending_bg)
        budget = max(0, self._max_prefetch_pending - total_queued)
        if budget <= 0:
            return 0

        w, h = int(width), int(height)
        for path in paths or []:
            if budget <= 0:
                break
            if not path:
                continue
            # abspath is CPU-only and cheap; file existence/mtime checks are
            # deferred until a descriptor reaches the tiny active queue.
            desc = (os.path.abspath(path), w, h)
            if desc in self._prefetch_backlog_set or desc in self._pending_bg_desc:
                continue
            self._prefetch_backlog.append(desc)
            self._prefetch_backlog_set.add(desc)
            accepted += 1
            budget -= 1

        self._pump_prefetch()
        return accepted

    def _pump_prefetch(self) -> None:
        """Feed only a tiny queue in front of the single idle decode worker."""
        if self._closed or not get_load_governor().allow_idle_io():
            return
        while self._prefetch_backlog and len(self._pending_bg) < self._prefetch_queue_depth:
            path, width, height = self._prefetch_backlog.popleft()
            desc = (path, width, height)
            self._prefetch_backlog_set.discard(desc)
            if not os.path.isfile(path):
                continue
            key = _cache_key(path, width, height)
            if key in self._cache or key in self._pending_bg or key in self._pending_fg:
                continue
            self._pending_bg.add(key)
            self._pending_bg_desc.add(desc)
            self._prefetch_pool.start(
                _DecodeTask(self._emitter, self._bg_generation, "bg", key, path, width, height)
            )

    def cancel_prefetch(self) -> None:
        self._bg_generation += 1
        self._prefetch_pool.clear()
        self._pending_bg.clear()
        self._pending_bg_desc.clear()
        self._prefetch_backlog.clear()
        self._prefetch_backlog_set.clear()

    def cancel_pending(self) -> None:
        self._fg_generation += 1
        self._pool.clear()
        self._pending_fg.clear()
        self.cancel_prefetch()

    def clear(self) -> None:
        self.cancel_pending()
        self._cache.clear()
        self._cache_bytes = 0

    def close(self) -> None:
        self._closed = True
        self.clear()

    def _on_decoded(self, generation: int, kind: str, key, path: str, image) -> None:
        if self._closed:
            return
        pending = self._pending_fg if kind == "fg" else self._pending_bg
        current_generation = self._fg_generation if kind == "fg" else self._bg_generation
        if generation != current_generation:
            return
        pending.discard(key)
        if kind == "bg":
            self._pending_bg_desc.discard((os.path.abspath(path), key[2], key[3]))
        if generation != current_generation:
            return
        if image is None or image.isNull():
            if kind == "bg":
                self._pump_prefetch()
            return
        pix = QPixmap.fromImage(image)
        old = self._cache.pop(key, None)
        if old is not None:
            self._cache_bytes -= old.width() * old.height() * 4
        self._cache[key] = pix
        self._cache_bytes += pix.width() * pix.height() * 4
        self._cache.move_to_end(key)
        while self._cache and (len(self._cache) > self._cache_size or self._cache_bytes > self._max_cache_bytes):
            _old_key, old_pix = self._cache.popitem(last=False)
            self._cache_bytes -= old_pix.width() * old_pix.height() * 4
        self.ready.emit(path, pix, key[2], key[3])
        if kind == "bg":
            self._pump_prefetch()

    def wait_for_done(self, msec: int = 3000) -> bool:
        a = self._pool.waitForDone(msec)
        b = self._prefetch_pool.waitForDone(msec)
        return bool(a and b)


class ImageTile(QLabel):
    """1枚分の表示枠。

    ・アスペクト比を保って中央に表示する
    ・リサイズしても再デコードせず、持っている絵を拡縮するだけ
    ・画像が無いときは説明テキストを出す
    """

    def __init__(self, placeholder: str = "画像なし", parent=None):
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self._placeholder = placeholder
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(40, 30)
        self.setStyleSheet("QLabel { border: 1px solid #c8c8c8; background: #ffffff; color: #222222; }")
        self.setText(placeholder)

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        if self._pixmap is None:
            self.setText(text)

    def set_background(self, color: str) -> None:
        self.setStyleSheet(
            f"QLabel {{ border: 1px solid #c8c8c8; background: {color}; color: #222222; }}"
        )

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        if pixmap is None:
            self.setText(self._placeholder)
        else:
            self.setText("")
            self._apply()

    def clear_image(self) -> None:
        self.set_pixmap(None)

    def _apply(self) -> None:
        if self._pixmap is None:
            return
        scaled = self._pixmap.scaled(
            self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        super().setPixmap(scaled)

    def resizeEvent(self, event):  # noqa: N802 - Qtの命名規則
        super().resizeEvent(event)
        self._apply()
