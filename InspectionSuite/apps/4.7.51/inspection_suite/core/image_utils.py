# -*- coding: utf-8 -*-
"""画像ファイル名からのキー抽出とフォルダ索引作成。原版【模块00】から移植。"""

from __future__ import annotations

import os

from .constants import ANGLE_SUFFIX_RE, IMAGE_EXTS, IMAGE_KEY_RE, VARIANT_SUFFIX_RE

__all__ = [
    "image_group_key", "image_family_key", "resolve_group_judge",
    "image_angle_sort_key", "build_image_index", "judge_from_image_paths",
    "image_timestamp_text",
]


def image_group_key(stem: str) -> str:
    m = ANGLE_SUFFIX_RE.match(stem)
    if m:
        return m.group(1)
    m = VARIANT_SUFFIX_RE.search(stem)
    if m:
        return stem[:m.start()]
    return stem


def image_family_key(stem: str) -> str:
    group = image_group_key(stem)
    m = IMAGE_KEY_RE.search(group)
    if m:
        return m.group(1)
    return group


def resolve_group_judge(labels) -> str:
    if "NG" in labels:
        return "NG"
    if "GRAY" in labels:
        return "GRAY"
    if "OK" in labels:
        return "OK"
    return ""


def image_angle_sort_key(path: str):
    stem = os.path.splitext(os.path.basename(path))[0]
    m = ANGLE_SUFFIX_RE.match(stem)
    if m and m.group(2):
        return (0, int(m.group(2)), path)
    return (1, 99, path)


def build_image_index(image_root: str) -> dict[str, list[str]]:
    """フォルダを再帰的に走査し、15桁キー → 画像パス一覧 の索引を作る。"""
    index: dict[str, list[str]] = {}
    if not image_root or not os.path.isdir(image_root):
        return index

    for root_dir, _dirs, names in os.walk(image_root):
        for name in names:
            ext = os.path.splitext(name)[1].lower()
            if ext not in IMAGE_EXTS:
                continue
            stem = os.path.splitext(name)[0]
            key = image_family_key(stem)
            if not key:
                continue
            index.setdefault(key, []).append(os.path.join(root_dir, name))

    for k in index.keys():
        index[k] = sorted(index[k], key=image_angle_sort_key)

    return index


def judge_from_image_paths(paths) -> str:
    """画像が OK / NG / GRAY のどのフォルダに置かれているかで判定を決める。"""
    labels = set()
    for p in paths:
        upper = p.upper()
        if "\\NG\\" in upper or "/NG/" in upper:
            labels.add("NG")
        elif "\\GRAY\\" in upper or "/GRAY/" in upper:
            labels.add("GRAY")
        elif "\\OK\\" in upper or "/OK/" in upper:
            labels.add("OK")
    return resolve_group_judge(labels)


def image_timestamp_text(paths) -> str:
    """実際の画像ファイル名から、読みやすい日時テキストを取り出す。"""
    for path in paths or []:
        stem = os.path.splitext(os.path.basename(path))[0]
        match = IMAGE_KEY_RE.search(stem)
        if not match:
            continue
        raw = match.group(1)
        try:
            return (f"20{raw[0:2]}/{raw[2:4]}/{raw[4:6]} "
                    f"{raw[6:8]}:{raw[8:10]}:{raw[10:12]}:{raw[12:15]}")
        except Exception:
            return raw
    return ""
