# -*- coding: utf-8 -*-
"""重いライブラリの遅延読み込み。

原版【模块00】と同じ考え方。起動時に torch や matplotlib を import すると
数秒〜十数秒待たされるため、実際に必要になったタイミングで初めて読み込む。

使い方::

    from core import lazy

    if not lazy.ensure_pillow():
        ...  # Pillow が無いときの処理
    Image = lazy.Image
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ensure_pillow", "ensure_numpy", "ensure_matplotlib", "ensure_openpyxl", "ensure_ai",
    "ensure_scipy", "ensure_joblib",
    "Image", "ImageOps", "ImageDraw", "ImageFilter", "np",
    "Figure", "FigureCanvas", "NavigationToolbar",
    "last_error",
]

# ---- 公開される遅延ロード対象 --------------------------------------------
Image: Any = None
ImageOps: Any = None
ImageDraw: Any = None
ImageFilter: Any = None
np: Any = None
Figure: Any = None
FigureCanvas: Any = None
NavigationToolbar: Any = None

torch: Any = None
nn: Any = None
F: Any = None
models: Any = None
ndimage: Any = None
joblib: Any = None

_attempted: dict[str, bool] = {}
_errors: dict[str, BaseException] = {}


def last_error(name: str) -> BaseException | None:
    """直近の読み込み失敗理由。エラーダイアログに出したいときに使う。"""
    return _errors.get(name)


def _once(name: str):
    """同じライブラリを何度も import 試行しないためのデコレータ。"""

    def deco(func):
        def wrapper() -> bool:
            if name in _attempted:
                return _attempted[name]
            try:
                ok = bool(func())
            except Exception as exc:  # pragma: no cover - 環境依存
                _errors[name] = exc
                ok = False
            _attempted[name] = ok
            return ok

        wrapper.__name__ = func.__name__
        wrapper.__doc__ = func.__doc__
        return wrapper

    return deco


@_once("pillow")
def ensure_pillow() -> bool:
    """画像の読み書きに使う Pillow。"""
    global Image, ImageOps, ImageDraw, ImageFilter
    from PIL import Image as _Image, ImageOps as _ImageOps, ImageDraw as _ImageDraw, ImageFilter as _ImageFilter

    Image, ImageOps, ImageDraw, ImageFilter = _Image, _ImageOps, _ImageDraw, _ImageFilter
    return True


@_once("numpy")
def ensure_numpy() -> bool:
    global np
    import numpy as _np

    np = _np
    return True


@_once("matplotlib")
def ensure_matplotlib() -> bool:
    """グラフ描画。Qt版なので backend は QtAgg を使う（原版は TkAgg）。"""
    global Figure, FigureCanvas, NavigationToolbar
    import matplotlib

    matplotlib.use("QtAgg")
    from matplotlib.figure import Figure as _Figure
    from matplotlib.backends.backend_qtagg import (
        FigureCanvasQTAgg as _FigureCanvas,
        NavigationToolbar2QT as _NavigationToolbar,
    )
    import matplotlib.font_manager as fm

    # 日本語・中国語が豆腐にならないよう、入っているフォントを順に探す。
    candidates = (
        "Meiryo", "Yu Gothic", "MS Gothic", "Microsoft YaHei",
        "Noto Sans CJK JP", "Noto Sans JP", "IPAexGothic", "TakaoGothic", "Hiragino Sans",
    )
    available = {f.name for f in fm.fontManager.ttflist}
    for name in candidates:
        if name in available:
            matplotlib.rcParams["font.family"] = name
            break
    matplotlib.rcParams["axes.unicode_minus"] = False

    Figure, FigureCanvas, NavigationToolbar = _Figure, _FigureCanvas, _NavigationToolbar
    return True


@_once("openpyxl")
def ensure_openpyxl() -> bool:
    """Excelレポート出力に使う。"""
    import openpyxl  # noqa: F401

    return True


@_once("ai")
def ensure_ai() -> bool:
    """PyTorch まわり。画像分類タブで学習・判定を始めたときだけ読み込む。

    重いので、タブを開いただけでは呼ばない（タブの構築は import 無しで済ませる）。
    """
    global torch, nn, F, models
    import torch as _torch
    import torch.nn as _nn
    import torch.nn.functional as _F
    from torchvision import models as _models

    torch, nn, F, models = _torch, _nn, _F, _models
    return True


@_once("scipy")
def ensure_scipy() -> bool:
    """探針の連結成分ラベリング（segment_probe）に使う。"""
    global ndimage
    from scipy import ndimage as _ndimage

    ndimage = _ndimage
    return True


@_once("joblib")
def ensure_joblib() -> bool:
    """学習済みモデルの保存・読み込みに使う。"""
    global joblib
    import joblib as _joblib

    joblib = _joblib
    return True
