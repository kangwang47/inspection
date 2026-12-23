# -*- coding: utf-8 -*-
"""精度UP（原版・CSV必須）— 原版【模块08】AccuracyUpTabApp の移植。

画像仕分けが済んだ画像フォルダとCSVを突き合わせ、見逃し・過検出を洗い出す。
CSVも画像フォルダも必須。

原版は _retitle_accuracy_ui でラベル文字列を走査して差し替えていたが、
ここではクラス変数で最初から正しい見出しを与える。
"""

from __future__ import annotations

from core.toolbase import run_standalone
from core.widgets import warn

from .base import VisionReviewTool

__all__ = ["AccuracyUpTool"]


class AccuracyUpTool(VisionReviewTool):
    TITLE = "精度UP"

    # ---- 原版 _retitle_accuracy_ui に相当する差分 ------------------------
    INPUT_BOX_TITLE = "精度UPの入力（CSV + 画像仕分け済み画像）"
    CSV_BUTTON_TEXT = "精度確認用CSVを選択"
    CSV_SELECT_LABEL = "精度確認の対象CSV："
    CSV_COMPARE_TEXT = "全CSV精度比較"
    IMAGE_BOX_TITLE = "精度確認の画像（日付とCSVエラーツールは画像の上に表示）"

    SHOW_CSV_SECTION = True
    SHOW_ORDER_CHECK = True
    SHOW_STATS_PANEL = True
    SHOW_TOOL_STATS = True
    SHOW_NG_REASON = True
    SHOW_WORK_METRICS = False
    SHOW_ANALYSIS_DASH = True   # 一致率・見逃し・過検出のサマリと絞り込みボタン
    SHOW_IMAGE_REPORT = True    # NG / GRAY画像つきExcelレポート
    REQUIRE_CSV = True

    TABLE_COLUMNS = ("no", "csv_result", "manual_result", "miss", "false_alarm", "gray", "ng_tools", "img_ts", "csv_ts")
    SPLIT_SIZES = (330, 1100)

    SETTINGS_FILE = "accuracy_up_settings.json"

    def build(self) -> None:
        super().build()    # 精度UP默认不自动跳
        self.auto_advance.setChecked(False)
        self.set_status(self.tr("精度UP：CSVと画像仕分け済みの画像フォルダを選んでください"))

    def load_data(self) -> None:
        if not self.csv_paths:
            warn(self, "精度UP",
                 self.tr("先にCSVを1つ以上選んでください。")
                 + "\n" + self.tr("精度UPはCSVと画像仕分け済み画像の両方が必要です。"))
            return
        super().load_data()


    def _on_row_selected(self) -> None:
        super()._on_row_selected()
        idx = self._current_sample_index()
        if 0 <= idx < len(self.samples) and not self.samples[idx].get("csv_result"):
            self.info_label.setText(
                self.info_label.text()
                + "\n" + self.tr("精度UP警告：この行には有効なCSV判定がありません")
            )


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    raise SystemExit(run_standalone(AccuracyUpTool))
