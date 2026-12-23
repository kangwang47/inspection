# -*- coding: utf-8 -*-
"""検査画像の直接尋址（ディレクトリ全走査をしない）。

検査機の画像名は通常 ``<15桁タイムスタンプ>_1.jpg`` ～ ``_4.jpg``。
CSV/基本情報から15桁キーが既に分かっている場合、画像フォルダを ``os.walk``
で全走査する必要はない。このモジュールは既知キーから候補パスを直接生成し、
必要な画像だけを確認する。

主用途:
- 繰返し精度評価: CSVの image_key -> 4画像
- Vision Review / 精度UP: CSVの image_key -> 4画像 + OK/NG/GRAY分類

画像だけを入力する旧ワークフローではキーそのものが無いため、呼び出し側で従来の
走査ロジックをフォールバックとして使う。
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Sequence

__all__ = [
    "ResolvedImageSet",
    "ImagePathResolver",
    "DEFAULT_CATEGORY_DIRS",
    "DEFAULT_IMAGE_EXTENSIONS",
]

DEFAULT_CATEGORY_DIRS = ("OK", "NG", "GRAY")
# 現場の標準出力は jpg。最頻拡張子を先頭に置き、余計な stat を避ける。
DEFAULT_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif")

# 現行の判定優先順位（core.image_utils.resolve_group_judge と同じ）
_CATEGORY_PRIORITY = {"NG": 3, "GRAY": 2, "OK": 1, "": 0}


@dataclass(frozen=True)
class ResolvedImageSet:
    """1 Sample（通常4画像）の直接解決結果。"""

    key: str
    # 番号位置を固定するため、欠損画像は ""。常に requested numbers と同じ長さ。
    paths: tuple[str, ...]
    categories: tuple[str, ...]

    @property
    def found_count(self) -> int:
        return sum(1 for path in self.paths if path)

    @property
    def category(self) -> str:
        labels = [c for c in self.categories if c]
        if not labels:
            return ""
        counts = Counter(labels)
        # 多数決。同数なら従来の安全側優先 NG > GRAY > OK。
        return max(counts, key=lambda c: (counts[c], _CATEGORY_PRIORITY.get(c, 0)))

    def as_vision_group(self) -> dict:
        images = {}
        for number, (path, category) in enumerate(zip(self.paths, self.categories), start=1):
            if not path:
                continue
            images[number] = {
                "path": path,
                "filename": os.path.basename(path),
                "category": category,
                "number": number,
            }
        return {
            "timestamp": self.key,
            "images": images,
            "category": self.category,
        }


class ImagePathResolver:
    """既知の15桁キーから画像パスを直接解決する。

    ``os.walk`` / ``glob`` は一切使わない。キーごとの結果はキャッシュされるので、
    同じ Sample を別UIやレポート処理から参照してもファイルシステム確認を繰り返さない。
    """

    def __init__(
        self,
        root: str,
        *,
        extensions: Sequence[str] = DEFAULT_IMAGE_EXTENSIONS,
        categories: Sequence[str] = DEFAULT_CATEGORY_DIRS,
        include_root: bool = True,
        separators: Sequence[str] = ("_", "-"),
    ) -> None:
        self.root = os.path.abspath(str(root).strip()) if str(root).strip() else ""
        self.extensions = tuple(self._normalize_ext(x) for x in extensions if str(x).strip())
        self.categories = tuple(str(x).strip() for x in categories if str(x).strip())
        self.include_root = bool(include_root)
        self.separators = tuple(str(x) for x in separators if str(x)) or ("_",)
        self._cache: dict[tuple[str, tuple[int, ...]], ResolvedImageSet] = {}

    @staticmethod
    def _normalize_ext(ext: str) -> str:
        value = str(ext).strip().lower()
        return value if value.startswith(".") else "." + value

    def clear(self) -> None:
        self._cache.clear()

    def _locations(self) -> Iterable[tuple[str, str]]:
        # root直下は「未分類」。分類済み画像は既知の3サブフォルダだけを直接見る。
        if self.include_root:
            yield self.root, ""
        for category in self.categories:
            yield os.path.join(self.root, category), category.upper()

    def _find_one(self, key: str, number: int) -> tuple[str, str]:
        if not self.root or not key:
            return "", ""

        # 同名が複数カテゴリに残っている場合は、従来の resolve_group_judge と同様に
        # NG > GRAY > OK > 未分類 を優先する。ただし最頻ケースのjpgを先に確認する。
        found: list[tuple[int, str, str]] = []
        for folder, category in self._locations():
            if not folder:
                continue
            for sep in self.separators:
                stem = f"{key}{sep}{number}"
                for ext in self.extensions:
                    path = os.path.join(folder, stem + ext)
                    if os.path.isfile(path):
                        found.append((_CATEGORY_PRIORITY.get(category, 0), path, category))
                        # 同一folder内では標準拡張子の最初の一致だけで十分。
                        break
                if found and os.path.dirname(found[-1][1]) == folder:
                    break

        if not found:
            return "", ""
        _priority, path, category = max(found, key=lambda item: item[0])
        return path, category

    def resolve(self, key: str, numbers: Sequence[int] = (1, 2, 3, 4)) -> ResolvedImageSet:
        normalized_key = str(key or "").strip()
        nums = tuple(int(x) for x in numbers)
        cache_key = (normalized_key, nums)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        paths: list[str] = []
        categories: list[str] = []
        for number in nums:
            path, category = self._find_one(normalized_key, number)
            paths.append(path)
            categories.append(category)

        result = ResolvedImageSet(normalized_key, tuple(paths), tuple(categories))
        self._cache[cache_key] = result
        return result

    def resolve_many(self, keys: Iterable[str], numbers: Sequence[int] = (1, 2, 3, 4)) -> dict[str, ResolvedImageSet]:
        out: dict[str, ResolvedImageSet] = {}
        for raw in keys:
            key = str(raw or "").strip()
            if key and key not in out:
                out[key] = self.resolve(key, numbers)
        return out
