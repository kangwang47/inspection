# -*- coding: utf-8 -*-
"""表（QTableView）用の汎用モデル。

原版は ttk.Treeview に1行ずつ insert していたため、行が増えると
再描画が重く、並べ替えも自前実装が必要だった。
Qt の model/view にすると、表示は見えている範囲だけ描かれ（仮想化）、
並べ替えと絞り込みは QSortFilterProxyModel が引き受けてくれる。

新しいツールで表を出したくなったら、基本はこれを使えばよい::

    model = SimpleTableModel(["ファイル", "行数"])
    model.set_rows([["a.csv", 120], ["b.csv", 98]])

    view = QTableView()
    proxy = NumericSortProxyModel()
    proxy.setSourceModel(model)
    view.setModel(proxy)
    view.setSortingEnabled(True)
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor

__all__ = ["SimpleTableModel", "NumericSortProxyModel"]


class SimpleTableModel(QAbstractTableModel):
    """2次元リストをそのまま表示するモデル。

    row_color: 行番号と行データを受け取り、背景色（文字列 or None）を返す関数。
               原版の Treeview タグ色分けに相当する。
    """

    def __init__(
        self,
        headers: Sequence[str] | None = None,
        rows: Sequence[Sequence[Any]] | None = None,
        row_color: Callable[[int, Sequence[Any]], str | None] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._headers: list[str] = list(headers or [])
        self._rows: list[list[Any]] = [list(r) for r in (rows or [])]
        self._row_color = row_color
        self._left_align_columns: set[int] = set()

    # -- 中身の入れ替え -----------------------------------------------------
    def set_rows(self, rows: Sequence[Sequence[Any]]) -> None:
        self.beginResetModel()
        self._rows = [list(r) for r in rows]
        self.endResetModel()

    def append_rows(self, rows: Sequence[Sequence[Any]]) -> int:
        """追加分だけ通知し、大量表での全体リセットを避ける。"""
        chunk = [list(r) for r in rows]
        if not chunk:
            return 0
        first = len(self._rows)
        last = first + len(chunk) - 1
        self.beginInsertRows(QModelIndex(), first, last)
        self._rows.extend(chunk)
        self.endInsertRows()
        return len(chunk)
    def clear_rows(self) -> None:
        self.set_rows([])
    def set_headers(self, headers: Sequence[str]) -> None:
        self.beginResetModel()
        self._headers = list(headers)
        self.endResetModel()

    def set_left_align_columns(self, columns: Sequence[int]) -> None:
        """既定は中央寄せ。ファイル名や工具名など長い列だけ左寄せにする。"""
        self._left_align_columns = set(columns)

    def update_row(self, row: int, values: Sequence[Any]) -> bool:
        """1行だけ差し替える。

        set_rows() は全体リセットになるため、選択・スクロール位置・
        並べ替え状態が飛んでしまう。1行だけ書き換えたいときは必ずこちら
        （人工分類のように「判定してすぐ次へ」を繰り返す画面では必須）。
        """
        if not 0 <= row < len(self._rows):
            return False
        self._rows[row] = list(values)
        left = self.index(row, 0)
        right = self.index(row, max(0, len(self._headers) - 1))
        self.dataChanged.emit(left, right, [Qt.DisplayRole, Qt.BackgroundRole, Qt.UserRole])
        return True

    def find_row(self, predicate: Callable[[Sequence[Any]], bool]) -> int:
        """条件に合う行番号を返す。見つからなければ -1。"""
        for i, row in enumerate(self._rows):
            if predicate(row):
                return i
        return -1

    def row_at(self, row: int) -> list[Any]:
        return self._rows[row]

    def rows(self) -> list[list[Any]]:
        return self._rows

    # -- QAbstractTableModel の実装 ----------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._headers)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if row >= len(self._rows) or col >= len(self._headers):
            return None

        if role in (Qt.DisplayRole, Qt.EditRole):
            value = self._rows[row][col] if col < len(self._rows[row]) else ""
            return "" if value is None else str(value)

        if role == Qt.UserRole:
            # 並べ替え用に、加工前の生の値を渡す
            return self._rows[row][col] if col < len(self._rows[row]) else None

        if role == Qt.TextAlignmentRole:
            if col in self._left_align_columns:
                return int(Qt.AlignLeft | Qt.AlignVCenter)
            return int(Qt.AlignCenter)

        if role == Qt.BackgroundRole and self._row_color is not None:
            color = self._row_color(row, self._rows[row])
            if color:
                return QColor(color)

        return None

    def headerData(self, section: int, orientation, role: int = Qt.DisplayRole):  # noqa: N802
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return self._headers[section] if section < len(self._headers) else ""
        return section + 1


class NumericSortProxyModel(QSortFilterProxyModel):
    """数字の列を文字列順ではなく数値順で並べ替えるプロキシ。

    「10 が 9 より前に来る」のを防ぐ。絞り込みは
    setFilterFixedString() / setFilterKeyColumn() をそのまま使える。
    """

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:  # noqa: N802
        lv = left.data(Qt.UserRole)
        rv = right.data(Qt.UserRole)
        if lv is None:
            lv = left.data(Qt.DisplayRole)
        if rv is None:
            rv = right.data(Qt.DisplayRole)

        ln, rn = _as_number(lv), _as_number(rv)
        if ln is not None and rn is not None:
            return ln < rn
        return str(lv) < str(rv)


def _as_number(value) -> float | None:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").rstrip("%")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None
