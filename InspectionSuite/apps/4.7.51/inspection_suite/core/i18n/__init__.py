# -*- coding: utf-8 -*-
"""InspectionSuiteの日本語ユーザーインターフェース。

原版との違い
------------
原版はウィジェットツリーを再帰的に走査して、表示中の文字列を辞書で
置き換えていた。これは既存コードを触らずに済む代わりに、
「訳語と同じ文字列がたまたま入っていると誤爆する」「動的に作った
ウィジェットには効かない」という弱点があった。

こちらでは *ウィジェットを作るときに* 翻訳し、同時に「言語が変わったら
もう一度呼ぶ関数」を登録しておく方式にする。誤爆せず、後から作った
ウィジェットにもきちんと効く。

使い方::

    from core.i18n import tr, Retranslator

    self.tr_ = Retranslator()
    label = QLabel()
    self.tr_.bind(label.setText, "集計実行")     # 今すぐ翻訳して表示し、
                                                  # 言語変更時にも自動で更新される
    msg = tr("先に集計実行してください。")        # その場限りの翻訳
"""

from __future__ import annotations

import json
import os
import weakref
from typing import Callable, Iterable

from .dictionaries import JA_TO_ZH, JA_TO_EN

__all__ = [
    "LANGUAGES", "language", "set_language", "tr", "Retranslator",
    "register_language_listener", "load_custom_dictionaries", "custom_dictionary_dir",
]

# 現行リリースの画面言語を1つに固定する。
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("ja", "日本語"),
)

_current = "ja"

# ユーザーが後から足した訳語。組み込み辞書より優先される。
_custom: dict[str, dict[str, str]] = {"ja": {}, "zh": {}, "en": {}}

_BUILTIN = {"zh": JA_TO_ZH, "en": JA_TO_EN}

_listeners: list[Callable[[], None]] = []
_retranslators: "list[weakref.ref[Retranslator]]" = []


# ---------------------------------------------------------------------------
# 言語の取得・設定
# ---------------------------------------------------------------------------
def language() -> str:
    return _current


def set_language(lang: str) -> None:
    """言語を切り替え、登録済みのウィジェットをすべて更新する。"""
    global _current
    if lang not in {code for code, _ in LANGUAGES} or lang == _current:
        return
    _current = lang

    alive: "list[weakref.ref[Retranslator]]" = []
    for ref in _retranslators:
        obj = ref()
        if obj is None:
            continue
        alive.append(ref)
        try:
            obj.retranslate()
        except RuntimeError:
            # 対象のQtウィジェットが既に破棄されている場合は無視してよい
            pass
    _retranslators[:] = alive

    for callback in list(_listeners):
        try:
            callback()
        except Exception:
            pass


def register_language_listener(callback: Callable[[], None]) -> None:
    """言語が変わったときに呼ばれる処理を登録する（タブ名の更新など）。"""
    _listeners.append(callback)


# ---------------------------------------------------------------------------
# 翻訳本体
# ---------------------------------------------------------------------------
def tr(ja_text: str) -> str:
    """日本語の原文を、現在の言語に翻訳して返す。

    訳が無い場合は原文をそのまま返すため、辞書が未整備でも表示は壊れない。
    """
    if not ja_text or _current == "ja":
        return ja_text
    custom = _custom.get(_current, {})
    if ja_text in custom:
        return custom[ja_text]
    return _BUILTIN.get(_current, {}).get(ja_text, ja_text)


class Retranslator:
    """「言語が変わったら呼び直す」処理をまとめて持つ入れ物。

    ツール1つにつき1個持たせる。ツール（QWidget）が破棄されると
    弱参照経由で自動的に登録解除されるので、後片付けは不要。
    """

    def __init__(self) -> None:
        self._entries: list[tuple[Callable[[str], None], str]] = []
        self._hooks: list[Callable[[], None]] = []
        _retranslators.append(weakref.ref(self))

    # -- 1つの文字列を1つのセッターに結びつける ----------------------------
    def bind(self, setter: Callable[[str], None], ja_text: str) -> None:
        """今すぐ翻訳して適用し、言語変更時にも再適用する。"""
        self._entries.append((setter, ja_text))
        setter(tr(ja_text))

    # -- 複数まとめて（コンボボックスの選択肢など） ------------------------
    def bind_items(self, setter: Callable[[list[str]], None], ja_items: Iterable[str]) -> None:
        items = list(ja_items)

        def apply() -> None:
            setter([tr(x) for x in items])

        self._hooks.append(apply)
        apply()

    # -- 任意の処理（表のヘッダー再構築など） ------------------------------
    def hook(self, callback: Callable[[], None]) -> None:
        self._hooks.append(callback)
        callback()

    def retranslate(self) -> None:
        for setter, ja_text in self._entries:
            setter(tr(ja_text))
        for callback in self._hooks:
            callback()


# ---------------------------------------------------------------------------
# 追加辞書（コードを触らずに訳語を足せるようにする）
# ---------------------------------------------------------------------------
def custom_dictionary_dir() -> str:
    from core.paths import data_path as app_path

    return app_path("i18n_dictionaries")


def load_custom_dictionaries() -> dict[str, int]:
    """i18n_dictionaries フォルダの JSON を読み込む。

    ファイル名の末尾で言語を判定する（例: ``mytool_zh.json`` / ``extra_en.json``）。
    中身は ``{"日本語の原文": "訳語", ...}`` という単純な辞書でよい。
    戻り値は言語ごとの読み込み件数。
    """
    folder = custom_dictionary_dir()
    counts = {"zh": 0, "en": 0}
    if not os.path.isdir(folder):
        return counts

    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".json"):
            continue
        stem = os.path.splitext(name)[0].lower()
        lang = None
        for code in ("zh", "en"):
            if stem.endswith("_" + code) or stem == code:
                lang = code
                break
        if lang is None:
            continue
        try:
            with open(os.path.join(folder, name), "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for key, value in data.items():
            if isinstance(key, str) and isinstance(value, str) and key and value:
                _custom[lang][key] = value
                counts[lang] += 1
    return counts
