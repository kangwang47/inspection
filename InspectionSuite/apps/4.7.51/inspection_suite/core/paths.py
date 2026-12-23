# -*- coding: utf-8 -*-
"""アプリ全体で共有するパス解決。

原版は各所で os.path.dirname(os.path.abspath(__file__)) を使っていたが、
ファイルを分割するとモジュールごとに __file__ が変わってしまう。
そのため「アプリのルート」を1か所で決め、設定ファイルは必ずここを基準にする。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = ["APP_DIR", "app_path", "ensure_dir", "open_in_file_manager"]


def _resolve_app_dir() -> Path:
    """PyInstaller で1つのexeに固めた場合も、実行ファイルの隣を基準にする。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # core/paths.py → core/ → プロジェクトルート
    return Path(__file__).resolve().parent.parent


APP_DIR: Path = _resolve_app_dir()


def app_path(*parts: str) -> str:
    """アプリルートからの絶対パスを返す。"""
    return str(APP_DIR.joinpath(*parts))


def data_path(*parts: str) -> str:
    root = Path(os.environ.get("INSPECTION_SUITE_DATA_DIR") or APP_DIR)
    return str(root.joinpath(*parts))


def ensure_dir(path: str | os.PathLike) -> str:
    os.makedirs(path, exist_ok=True)
    return str(path)


def open_in_file_manager(path: str) -> None:
    """OS標準のファイルマネージャで開く（Windows / macOS / Linux）。"""
    import subprocess

    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
