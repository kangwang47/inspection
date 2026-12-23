# -*- coding: utf-8 -*-
"""設定ファイル（JSON）の読み書き。

原版は各ツールが自前で open()/json.dump() していた。ここに集約して、
保存先の決定・書き込み失敗時の扱い・壊れたJSONの扱いを統一する。

保存先はアプリのルート直下。原版と同じファイル名を使うので、
既存の repeatability2run_settings.json をそのまま引き継げる。
"""

from __future__ import annotations

import json
import os
from typing import Any

from .paths import data_path as app_path

__all__ = ["load_json", "save_json", "JsonStore"]


def load_json(filename: str, default: Any = None) -> Any:
    """壊れていても例外を投げず、default を返す。設定は落ちない方が良い。"""
    path = app_path(filename)
    if not os.path.isfile(path):
        return {} if default is None else default
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {} if default is None else default


def save_json(filename: str, payload: Any) -> str | None:
    """一時ファイル経由で原子的に書く。失敗したらエラー文字列を返す。"""
    path = app_path(filename)
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return None
    except Exception as exc:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return str(exc)


class JsonStore:
    """1つのJSONファイルを扱う薄いラッパー。

    ツール側では ``self.store = JsonStore("mytool_settings.json")`` として
    ``self.store.get("last_folder", "")`` のように使う。
    """

    def __init__(self, filename: str):
        self.filename = filename
        self._data: dict = load_json(filename, {}) or {}
        if not isinstance(self._data, dict):
            self._data = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value

    def update(self, values: dict) -> None:
        self._data.update(values)

    def all(self) -> dict:
        return self._data

    def replace(self, values: dict) -> None:
        self._data = dict(values)

    def save(self) -> str | None:
        return save_json(self.filename, self._data)

    def path(self) -> str:
        return app_path(self.filename)
