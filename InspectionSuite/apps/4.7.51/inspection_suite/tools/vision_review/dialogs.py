# -*- coding: utf-8 -*-
"""画像仕分け・精度UPで使うダイアログ。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.tablemodel import NumericSortProxyModel, SimpleTableModel

__all__ = ["CsvComparisonDialog"]


class CsvComparisonDialog(QDialog):
    """同じ画像に対して、複数CSVの精度を並べて比べる（原版 show_csv_accuracy_comparison）。

    原版は一覧を出すだけだったが、こちらは列見出しで並べ替えできる。
    CSVが5本6本になると「一致率順に並べたい」が普通に要るため。
    """

    def __init__(self, rows: list[list], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("同一画像に対するCSV精度比較"))
        self.resize(980, 560)

        layout = QVBoxLayout(self)

        # rows の末尾に素の一致率（float）が入っている。表示には出さず、最良判定に使う。
        display_rows = [r[:-1] for r in rows]

        model = SimpleTableModel(
            headers=[
                tr("CSV"), tr("有効Sample"), tr("一致"), tr("一致率"),
                tr("見逃し"), tr("過検出"), "CSV NG",
            ],
            rows=display_rows,
        )
        model.set_left_align_columns([0])

        proxy = NumericSortProxyModel()
        proxy.setSourceModel(model)

        table = QTableView()
        table.setModel(proxy)
        table.setSortingEnabled(True)
        table.sortByColumn(3, Qt.DescendingOrder)  # 一致率の高い順
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setColumnWidth(0, 380)
        for i in range(1, 7):
            table.setColumnWidth(i, 90)
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table, 1)

        if rows:
            best = max(range(len(rows)), key=lambda i: rows[i][-1])
            best_label = QLabel(
                f"{tr('最高一致率')}：{rows[best][0]}    {rows[best][-1]:.2%}"
            )
            best_label.setStyleSheet("color: #548235; font-size: 13px; font-weight: bold;")
            layout.addWidget(best_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText(tr("閉じる"))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
