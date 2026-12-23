# -*- coding: utf-8 -*-
"""画像仕分け・精度UP（原版【模块06 + 07 + 08】）。

原版では VisionReviewTabApp を PureManualImageFirstTabApp と
AccuracyUpTabApp が継承していた。その関係はそのまま保ちつつ、
中身を4つに分けてある。

  core.py        判定・Sample構築・統計・画像移動・入出力（画面に依存しない）
  imagepanel.py  4枚同時表示と拡大ビューア（先読み・キャッシュを使う）
  base.py        共通画面 VisionReviewTool
  manual.py      画像仕分け   PureManualTool
  accuracy_up.py 精度UP       AccuracyUpTool
  dialogs.py     CSV精度比較ダイアログ

2つのタブの違いは manual.py / accuracy_up.py の先頭のクラス変数だけを
見れば分かるようにしてある（原版はウィジェットを走査して隠す方式だった）。

単体で動かして確認するとき::

    python -m tools.vision_review.manual
    python -m tools.vision_review.accuracy_up
"""

from .accuracy_up import AccuracyUpTool
from .base import VisionReviewTool
from .manual import PureManualTool

__all__ = ["VisionReviewTool", "PureManualTool", "AccuracyUpTool"]
