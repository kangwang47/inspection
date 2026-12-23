# -*- coding: utf-8 -*-
"""画像フォルダの読み取りと分類フォルダへの移動（原版【模块10】のSample管理）。

画面には依存しない。ファイル名の決まりも移動の仕方も原版のまま。

  <15桁のタイムスタンプ>_1.jpg 〜 _4.jpg を1組（Sample）として扱う
  OK / NG / GRAY という名前のサブフォルダに入っていれば、それが分類結果
"""

from __future__ import annotations

import os
import re
import shutil
from collections import Counter

__all__ = ["IMAGE_EXTS", "CATEGORIES", "group_info", "scan_samples",
           "move_sample", "sample_counts"]

# 视觉分类は JPG/JPEG のみ読む（原版と同じ。他の拡張子は無視する）
IMAGE_EXTS = {".jpg", ".jpeg"}

CATEGORIES = ("未分類", "OK", "NG", "GRAY")

_GROUP_KEY_RE = re.compile(r"(\d{15})")
_ANGLE_RE = re.compile(r"[_-]([1-4])$")


def group_info(name: str):
    """ファイル名から (15桁キー, 画像番号1〜4) を取り出す。合わなければ None。"""
    stem = os.path.splitext(name)[0]
    m1 = _GROUP_KEY_RE.search(stem)
    m2 = _ANGLE_RE.search(stem)
    return (m1.group(1), int(m2.group(1))) if m1 and m2 else None


def scan_samples(root_dir: str, report=None) -> list[dict]:
    """フォルダをたどって Sample のリストを作る。

    Sample は {"ts", "images": {1..4: パス}, "cat", "ai"} の形。
    分類は、その組の画像が入っているフォルダ名の多数決で決める（原版と同じ）。
    """
    if not root_dir or not os.path.isdir(root_dir):
        return []

    groups: dict[str, dict] = {}
    scanned = 0
    for root, _dirs, names in os.walk(root_dir):
        if report is not None and getattr(report, "cancelled", False):
            break
        cat = os.path.basename(root).upper()
        cat = cat if cat in ("OK", "NG", "GRAY") else "未分類"
        for name in names:
            if os.path.splitext(name)[1].lower() not in IMAGE_EXTS:
                continue
            info = group_info(name)
            if not info:
                continue
            ts, no = info
            g = groups.setdefault(ts, {"images": {}, "cats": []})
            g["images"][no] = os.path.join(root, name)
            g["cats"].append(cat)
            scanned += 1
            if report is not None and scanned % 200 == 0:
                report(f"読み込み中... {scanned}枚")
                cooperate = getattr(report, "cooperate", None)
                if cooperate is not None:
                    cooperate()

    samples = []
    for ts in sorted(groups):
        g = groups[ts]
        cats = [x for x in g["cats"] if x != "未分類"]
        cat = Counter(cats).most_common(1)[0][0] if cats else "未分類"
        samples.append({"ts": ts, "images": g["images"], "cat": cat, "ai": ""})
    return samples


def move_sample(sample: dict, target: str, root_dir: str) -> str:
    """Sampleの画像を分類フォルダへ移す。戻り値は元の分類。

    「未分類」へ戻すときは root_dir 直下へ置く（原版と同じ）。
    """
    for no, path in list(sample["images"].items()):
        if not path or not os.path.isfile(path):
            continue
        dest = (os.path.join(root_dir, os.path.basename(path)) if target == "未分類"
                else os.path.join(root_dir, target, os.path.basename(path)))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.abspath(path) != os.path.abspath(dest):
            if os.path.exists(dest):
                os.remove(dest)
            shutil.move(path, dest)
            sample["images"][no] = dest
    old = sample.get("cat", "未分類")
    sample["cat"] = target
    return old


def sample_counts(samples) -> Counter:
    return Counter(x["cat"] for x in samples)
