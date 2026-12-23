# -*- coding: utf-8 -*-
"""新しいツールのひな形。

使い方
------
1. このファイルをコピーして tools/my_tool.py などにする
2. クラス名と TITLE を書き換える
3. tools/__init__.py の TOOL_SPECS に1行足す::

       ToolSpec(title="私のツール", module="tools.my_tool", class_name="MyTool"),

4. 単体で確認したいときは::

       python tools/my_tool.py

main.py は書き換えなくてよい。タブは自動で増える。

覚えておくと楽なもの
--------------------
    self.bind(widget.setText, "日本語")   言語切り替えに追従するテキスト
    self.tr("日本語")                     その場限りの翻訳
    self.set_status("...")                ウィンドウ下のステータスバーに表示
    SectionBox / PathRow / LogPanel       よく使う部品（core/widgets.py）
    SimpleTableModel + QTableView         表（core/tablemodel.py）
    BackgroundTask                        重い処理（core/worker.py）
    ImageLoader / ImageTile               画像表示（core/imageloader.py）
    lazy.ensure_pillow() など             重いライブラリの遅延読み込み
    JsonStore("my_tool_settings.json")    設定の保存
"""

from __future__ import annotations

import os

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout

from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import LogPanel, PathRow, SectionBox, hint_label, info, warn
from core.worker import BackgroundTask


class TemplateTool(ToolTab):
    # タブに出る名前は日本語で記述する。
    TITLE = "ひな形ツール"
    DESCRIPTION = "ここに一言説明を書く。"

    SETTINGS_FILE = "template_tool_settings.json"

    def build(self) -> None:
        """__init__ から呼ばれる。ここで画面を組み立てる。"""
        self.store = JsonStore(self.SETTINGS_FILE)
        self._task = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)

        description = hint_label("")
        self.bind(description.setText, self.DESCRIPTION)
        layout.addWidget(description)

        # --- 入力 ---------------------------------------------------------
        box = SectionBox("1. 入力")
        self.bind(box.setTitle, "1. 入力")

        self.input_path = PathRow("フォルダ", mode="folder", caption="処理するフォルダを選択")
        self.input_path.set_value(self.store.get("last_folder", ""))
        box.add(self.input_path)
        layout.addWidget(box)

        # --- 実行 ---------------------------------------------------------
        row = QHBoxLayout()
        self.btn_run = QPushButton()
        self.bind(self.btn_run.setText, "実行")
        self.btn_run.clicked.connect(self._run)
        row.addWidget(self.btn_run)
        row.addStretch(1)
        layout.addLayout(row)

        # --- ログ ---------------------------------------------------------
        log_box = SectionBox("ログ")
        self.bind(log_box.setTitle, "ログ")
        self.log = LogPanel()
        log_box.add(self.log)
        layout.addWidget(log_box, 1)

    # -- 実行 ---------------------------------------------------------------
    def _run(self) -> None:
        folder = self.input_path.value()
        if not folder or not os.path.isdir(folder):
            warn(self, "確認", self.tr("フォルダを選んでください。"))
            return

        self.btn_run.setEnabled(False)
        self.log.clear()
        self.set_status(self.tr("処理中..."))

        # 重い処理はバックグラウンドへ。UIスレッドで回すと画面が固まる。
        self._task = BackgroundTask(_work, folder, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_done)
        self._task.failed.connect(self._on_failed)
        self._task.start()

    def _on_done(self, result) -> None:
        self.btn_run.setEnabled(True)
        self.log.append_line(str(result))
        self.set_status(self.tr("完了"))
        info(self, "完了", str(result))

    def _on_failed(self, message: str, detail: str) -> None:
        self.btn_run.setEnabled(True)
        self.log.append_line(f"{message}\n{detail}")
        self.set_status(self.tr("失敗しました。"))
        warn(self, "エラー", message)

    # -- 終了時 -------------------------------------------------------------
    def on_close(self) -> bool:
        self.store.set("last_folder", self.input_path.value())
        self.store.save()
        return True


def _work(report, folder: str):
    """バックグラウンドで走る本体。UI（self.xxx）には絶対に触らないこと。

    第1引数の report(text) で進捗を報告できる。
    """
    names = sorted(os.listdir(folder))
    for i, _name in enumerate(names, start=1):
        if i % 50 == 0:
            report(f"{i}/{len(names)}")
    return f"{len(names)} 件を確認しました。"


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(TemplateTool))
