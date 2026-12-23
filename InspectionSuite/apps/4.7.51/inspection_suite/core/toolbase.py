# -*- coding: utf-8 -*-
"""すべてのツールが継承する基底クラス。

新しいツールを足すときは、このクラスを継承した QWidget を1ファイル作り、
tools/__init__.py の TOOL_SPECS に1行足すだけでよい。
メインウィンドウ側は何も書き換えなくて済む。

最小の例::

    from core.toolbase import ToolTab

    class MyTool(ToolTab):
        TITLE = "私のツール"

        def build(self):
            layout = QVBoxLayout(self)
            button = QPushButton()
            self.bind(button.setText, "実行")
            layout.addWidget(button)

単体で動かして確認したいときは、ファイル末尾に::

    if __name__ == "__main__":
        from core.toolbase import run_standalone
        run_standalone(MyTool)
"""

from __future__ import annotations

import sys
from typing import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from .i18n import Retranslator, tr

__all__ = ["ToolTab", "run_standalone"]


class ToolTab(QWidget):
    """タブ1つ分のツール。

    クラス変数
    ----------
    TITLE       タブに表示される名前（日本語）
    DESCRIPTION 画面上部に出す一言説明。空なら出さない。

    使えるもの
    ----------
    self.bind(setter, "日本語")  … 言語切り替えに追従するテキスト設定
    self.set_status("...")        … メインウィンドウ下部のステータスバーに出す
    """

    TITLE: str = "ツール"
    DESCRIPTION: str = ""

    status_changed = Signal(str)
    file_workspace_ready = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.tr_ = Retranslator()
        self._closing = False
        self._file_workspace_ready = False
        self.build()
        # Apply the same no-step splitter policy to every tool, not only the
        # tools with a separate file-settings sidebar.
        from .flexible_splitters import configure_tool_splitters
        configure_tool_splitters(self)

    # -- サブクラスが実装する ----------------------------------------------
    def build(self) -> None:
        """ここで画面を組み立てる。__init__ から自動的に呼ばれる。"""
        raise NotImplementedError

    # -- 便利メソッド -------------------------------------------------------
    def bind(self, setter: Callable[[str], None], ja_text: str) -> None:
        """今すぐ翻訳して適用し、言語が変わったら自動で付け替える。"""
        self.tr_.bind(setter, ja_text)

    def bind_hook(self, callback: Callable[[], None]) -> None:
        """表のヘッダー作り直しなど、まとまった再翻訳処理を登録する。"""
        self.tr_.hook(callback)

    def tr(self, ja_text: str) -> str:  # noqa: A003 - Qtの慣習に寄せる
        return tr(ja_text)

    def set_status(self, text: str) -> None:
        if not self._closing:
            self.status_changed.emit(text)

    def mark_file_workspace_ready(self) -> None:
        """Tell the shell that input files are loaded and the file tree can collapse."""
        self._file_workspace_ready = True
        self.file_workspace_ready.emit()

    # -- メインウィンドウから呼ばれる ---------------------------------------
    def on_close(self) -> bool:
        """アプリ終了時に呼ばれる。False を返すと終了を止められる。

        処理中に閉じられたくないツールはここで確認する。
        """
        return True


def run_standalone(tool_class: type[ToolTab], width: int = 1280, height: int = 860) -> int:
    """ツール1つだけを単独ウィンドウで起動する（デバッグ用）。

    各ツールのファイル末尾に置いてあるので、
    ``python -m tools.csv_merger`` のように単体で動かせる。
    メインを丸ごと起動しなくて済むので、修正→確認が速い。
    """
    from PySide6.QtWidgets import QApplication, QMainWindow, QStatusBar

    app = QApplication.instance() or QApplication(sys.argv)

    window = QMainWindow()
    tool = tool_class()
    window.setCentralWidget(tool)
    window.setWindowTitle(tr(tool_class.TITLE))
    window.resize(width, height)

    bar = QStatusBar()
    window.setStatusBar(bar)
    tool.status_changed.connect(bar.showMessage)

    window.show()
    return app.exec()
