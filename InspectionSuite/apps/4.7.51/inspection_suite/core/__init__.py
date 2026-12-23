# -*- coding: utf-8 -*-
"""検査ツール集の共通層。

ここには「どのツールからも使うもの」だけを置く。
特定のツールにしか関係しないコードは tools/ 側へ。

  paths        アプリのルートと設定ファイルの置き場所
  constants    正規表現・色・既定値
  lazy         重いライブラリ（Pillow / numpy / matplotlib / openpyxl / torch）の遅延読み込み
  i18n         日本語の画面表示
  csv_utils    検査機CSVの解析と汎用CSV読み取り
  image_utils  画像ファイル名からのキー抽出とフォルダ索引
  imageloader  縮小デコード・先読み・キャッシュ付きの画像ローダー
  tablemodel   QTableView 用の汎用モデル
  widgets      使い回す小さな部品
  worker       バックグラウンド処理
  settings     JSON設定の読み書き
  toolbase     全ツールの基底クラス
"""

__version__ = "4.7.51"
