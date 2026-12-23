# -*- coding: utf-8 -*-
"""人工レビュー: exclusively human classification (no model initialization/feedback)."""
from core.toolbase import run_standalone
from .base import VisionReviewTool

__all__ = ['PureManualTool']


class PureManualTool(VisionReviewTool):
    TITLE = '画像仕分け'
    INPUT_BOX_TITLE = '画像分類ワークスペース'
    IMAGE_BOX_TITLE = '現在のSampleの画像（ダブルクリックで拡大）'
    CSV_BUTTON_TEXT = '補助CSVを選択（任意）'
    CSV_SELECT_LABEL = '参考CSV：'
    CSV_COMPARE_TEXT = '補助CSVの精度比較'
    SHOW_CSV_SECTION = True
    SHOW_ORDER_CHECK = True
    SHOW_STATS_PANEL = False
    SHOW_TOOL_STATS = False
    SHOW_NG_REASON = False
    SHOW_WORK_METRICS = True
    REQUIRE_CSV = False
    PREPARE_MANUAL_FOLDERS = True
    TABLE_COLUMNS = ('no', 'manual_result', 'img_ts', 'csv_result')
    SPLIT_SIZES = (330, 1250)
    LEFT_MAX_WIDTH = 380
    SETTINGS_FILE = 'pure_manual_settings.json'

    def build(self):
        super().build()
        self.set_status('画像優先：4枚を目視判定。OK / NG / GRAYを選択してください。')


if __name__ == '__main__':
    raise SystemExit(run_standalone(PureManualTool))
