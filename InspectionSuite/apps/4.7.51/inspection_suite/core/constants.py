# -*- coding: utf-8 -*-
"""原版【模块00】の定数・正規表現をそのまま移植したもの。

値は一切変更していない。新しいツールからも `from core.constants import ...`
で参照できる。
"""

from __future__ import annotations

import re

__all__ = [
    "DATE_TEXT_RE", "ANGLE_SUFFIX_RE", "VARIANT_SUFFIX_RE", "IMAGE_KEY_RE",
    "IMAGE_EXTS", "MAX_RUN_COUNT", "DEFAULT_RUN_COUNT",
    "PREVIEW_W", "PREVIEW_H", "PREVIEW_GAP",
    "SETTINGS_FILE", "MANUAL_STATE_FILE", "BACKUP_ROOT_FOLDER",
    "COLOR_DEFAULT", "COLOR_GRAY", "COLOR_EX2", "COLOR_MISMATCH", "COLOR_MANUAL_MATCH",
    "DEFAULT_BLOCK_SIZE", "DEFAULT_MAX_ROWS",
    "CSV_ENCODING_CANDIDATES",
]

# ---- 正規表現 -------------------------------------------------------------
DATE_TEXT_RE = re.compile(r"\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}:\d{3}")
ANGLE_SUFFIX_RE = re.compile(r"^(.*?)(?:_([1-4]))?$")
VARIANT_SUFFIX_RE = re.compile(r"(?:[_\-\s]?\((\d+)\)|[_\-\s]?_([1-4]))$", re.IGNORECASE)
IMAGE_KEY_RE = re.compile(r"(\d{15})")

# ---- 画像 -----------------------------------------------------------------
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"}

# ---- 繰返し精度評価 -------------------------------------------------------
MAX_RUN_COUNT = 5
DEFAULT_RUN_COUNT = 2
PREVIEW_W = 590
PREVIEW_H = 205
PREVIEW_GAP = 4

SETTINGS_FILE = "repeatability2run_settings.json"
MANUAL_STATE_FILE = "repeatability_manual_state.json"
BACKUP_ROOT_FOLDER = "backup"

DEFAULT_BLOCK_SIZE = 20
DEFAULT_MAX_ROWS = 100

# ---- 明細表の行色 ---------------------------------------------------------
COLOR_DEFAULT = "#ffffff"
COLOR_GRAY = "#eeeeee"
COLOR_EX2 = "#fff7cc"
COLOR_MISMATCH = "#ffd9d9"
COLOR_MANUAL_MATCH = "#d9ead3"

# ---- CSV ------------------------------------------------------------------
# 検査機のCSVはcp932が多いが、他ツールが吐いたものはutf-8のこともある。
CSV_ENCODING_CANDIDATES = ("cp932", "utf-8-sig", "utf-8", "shift_jis", "gb18030")
