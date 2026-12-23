# -*- coding: utf-8 -*-
"""InspectionSuite tool registry.

The registry is the single source of truth for both the runtime shell and the
Windows builder.  Tools are imported only when the user opens them from Home.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    """Metadata for one lazily loaded tool."""

    title: str
    module: str
    class_name: str
    ready: bool = True
    note: str = ""
    category: str = "その他"
    description: str = ""

    def load(self):
        module = importlib.import_module(self.module)
        return getattr(module, self.class_name)


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        title="画像明度測定",
        module="tools.image_measurement",
        class_name="ImageMeasurementTool",
        category="画像・変換",
        description="RGB / HSV / Labチャンネルを変換し、固定測点・直線走査・熱図・一括統計を実行",
    ),
    ToolSpec(
        title="画像チャンネル差分",
        module="tools.channel_difference",
        class_name="ImageChannelDifferenceTool",
        category="画像・変換",
        description="1枚または2枚の画像をRGB / HSVの全チャンネルまたは単チャンネルで比較",
    ),
    ToolSpec(title="画像一覧・Office貼り付け", module="tools.image_gallery", class_name="ImageGalleryTool",
             category="画像・変換", description="Excel／Word／PowerPointへの画像ドラッグと、同日の4枚の原寸2×2合成に対応"),
    ToolSpec(
        title="繰返し性評価",
        module="tools.repeatability",
        class_name="RepeatabilityTool",
        category="検査・評価",
        description="2〜5回の検査結果を比較して再現性を確認",
    ),
    ToolSpec(
        title="検査CSV整形",
        module="tools.csv_cleaner",
        class_name="CsvCleanerTool",
        category="データ処理",
        description="検査CSVを整理して必要な行だけを抽出",
    ),
    ToolSpec(
        title="CSV編集",
        module="tools.csv_editor",
        class_name="CsvEditorTool",
        category="データ処理",
        description="CSVの行を選択・削除・元に戻す・別名保存",
    ),
    ToolSpec(
        title="CSV結合",
        module="tools.csv_merger",
        class_name="CsvMergerTool",
        category="データ処理",
        description="複数CSVをまとめて一つのデータに統合",
    ),
    ToolSpec(
        title="画像仕分け",
        module="tools.vision_review.manual",
        class_name="PureManualTool",
        category="検査・評価",
        description="画像を優先して目視判定を効率よく入力",
    ),
    ToolSpec(
        title="精度UP",
        module="tools.vision_review.accuracy_up",
        class_name="AccuracyUpTool",
        category="検査・評価",
        description="検査精度・見逃し・過検出・NG原因を評価",
    ),
    ToolSpec(
        title="画像一括トリミング",
        module="tools.image_crop",
        class_name="ImageCropTool",
        category="画像・変換",
        description="共通範囲で一括切り取りし、必要な画像は個別調整",
    ),
    ToolSpec(
        title="画像変換・リネーム",
        module="tools.jpeg_rename",
        class_name="JpegRenameTool",
        category="画像・変換",
        description="形式変換・リネームと同一撮影番号の4画像合成をプレビューして一括実行",
    ),
    ToolSpec(
        title="検査ツール別解析",
        module="tools.tool_metric",
        class_name="ToolMetricTool",
        category="データ処理",
        description="検査Toolごとの時間・判定傾向を集計",
    ),
    ToolSpec(
        title="Pallet補充位置記録",
        module="tools.pallet_replacement",
        class_name="PalletReplacementTool",
        category="エンジニアリング",
        description="撮影中に補充した位置を輪ごとに記録し、自動保存",
    ),
    ToolSpec(
        title="プローブ追跡データ補正",
        module="tools.pallet_tracker",
        class_name="PalletTrackerTool",
        category="エンジニアリング",
        description="Palletの探針追跡結果を2〜5回分比較・修正",
    ),
    ToolSpec(
        title="機差評価",
        module="tools.vision_studio_bridge",
        class_name="VisionStudioTool",
        category="エンジニアリング",
        description="PLA / PLBの装置間機差評価・レビュー・レポート",
    ),
]


def find_spec(title: str) -> ToolSpec | None:
    for spec in TOOL_SPECS:
        if spec.title == title:
            return spec
    return None
