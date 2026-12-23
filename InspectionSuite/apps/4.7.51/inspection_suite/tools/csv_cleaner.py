# -*- coding: utf-8 -*-
"""検査CSV整形（原版【模块12】の移植）。

判定ロジック（どの行を検査行とみなすか）は原版のまま。
出力されるCSVは原版と1バイトも変わらない。

Qt版で良くなったところ
----------------------
* CSVをウィンドウにドラッグ＆ドロップで追加できる
* 解析はバックグラウンドで走るので、大きいCSVでも画面が固まらない
* プレビュー表は列見出しをクリックすると並べ替えできる
"""

from __future__ import annotations

import csv
import math
import os
import statistics
from collections import Counter, defaultdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QRadioButton,
    QTableView,
    QVBoxLayout,
    QSplitter, QWidget,
)

from core.csv_utils import read_csv_rows
from core.settings import JsonStore
from core.tablemodel import NumericSortProxyModel, SimpleTableModel
from core.toolbase import ToolTab, run_standalone
from core.widgets import (
    DropFileList,
    PathRow,
    SectionBox,
    busy_cursor,
    hint_label,
    info,
    warn,
)
from core.worker import BackgroundTask

import re

CLEANER_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}:\d{3}$")


# ---------------------------------------------------------------------------
# 解析ロジック（原版からそのまま移植。数値の出方は変わらない）
# ---------------------------------------------------------------------------
def cleaner_read_csv(path: str):
    """原版 cleaner_read_csv と同じ挙動。共通実装に寄せてある。"""
    return read_csv_rows(path)


def cleaner_get_task_ids(row) -> list[str]:
    result = []
    for i, value in enumerate(row[:-1]):
        if str(value).strip().upper() == "TSK":
            task = str(row[i + 1]).strip()
            if task:
                result.append(task)
    return result


def cleaner_row_features(row) -> dict:
    cells = [str(x).strip() for x in row]
    r_count = sum(1 for x in cells if x.upper() == "R")
    dates = [x for x in cells if CLEANER_DATE_RE.fullmatch(x)]
    tool_names = []
    for i, x in enumerate(cells):
        if x.upper() == "R" and i + 4 < len(cells) and cells[i + 4]:
            tool_names.append(cells[i + 4])
    inspection_words = ("検査", "判定", "計測", "傷", "異物", "寸法", "測定", "SuperDF")
    inspection_hits = sum(
        any(word.lower() in name.lower() for word in inspection_words) for name in tool_names
    )
    return {
        "columns": len(row),
        "r_count": r_count,
        "date_count": len(dates),
        "task_ids": cleaner_get_task_ids(row),
        "inspection_hits": inspection_hits,
    }


def cleaner_largest_gap_threshold(values) -> float:
    """低複雑度グループと高複雑度グループの境目を探す。"""
    uniq = sorted(set(values))
    if len(uniq) < 2:
        return uniq[0] if uniq else 1
    best_i = 0
    best_gap = -1.0
    for i in range(len(uniq) - 1):
        # 対数差にすることで、極端に長い行が支配的になるのを防ぐ
        gap = math.log1p(uniq[i + 1]) - math.log1p(uniq[i])
        if gap > best_gap:
            best_gap = gap
            best_i = i
    return (uniq[best_i] + uniq[best_i + 1]) / 2.0


def cleaner_analyze_rows(rows):
    features = [cleaner_row_features(row) for row in rows]
    by_task = defaultdict(list)
    for index, feat in enumerate(features):
        for task in feat["task_ids"]:
            by_task[task].append(index)

    task_stats = {}
    for task, indices in by_task.items():
        task_stats[task] = {
            "rows": len(indices),
            "median_columns": statistics.median(features[i]["columns"] for i in indices),
            "median_r": statistics.median(features[i]["r_count"] for i in indices),
            "inspection_hits": sum(features[i]["inspection_hits"] for i in indices),
        }

    auto_task = None
    if task_stats:
        # 本物の検査Taskは、Rブロックが最も多く、検査/判定系の名前を含み、行も長い
        auto_task = max(
            task_stats,
            key=lambda t: (
                task_stats[t]["median_r"],
                task_stats[t]["inspection_hits"],
                task_stats[t]["median_columns"],
            ),
        )

    r_values = [f["r_count"] for f in features]
    r_threshold = cleaner_largest_gap_threshold(r_values)
    return features, task_stats, auto_task, r_threshold


def cleaner_choose_keep_mask(rows, mode: str = "auto", selected_task: str = ""):
    features, task_stats, auto_task, r_threshold = cleaner_analyze_rows(rows)
    if mode == "task":
        keep = [selected_task in f["task_ids"] for f in features]
        reason = f"保留 TSK {selected_task}"
    elif mode == "complexity":
        keep = [f["r_count"] >= r_threshold for f in features]
        reason = f"検査ツールブロックから自動判定（R数のしきい値 {r_threshold:.1f}）"
    else:
        if auto_task:
            keep = [auto_task in f["task_ids"] for f in features]
            reason = f"検査Taskを自動判定：TSK {auto_task}"
        else:
            keep = [f["r_count"] >= r_threshold for f in features]
            reason = f"TSKの印がないため、検査ツールブロックから自動判定（R数のしきい値 {r_threshold:.1f}）"
    return keep, reason, features, task_stats, auto_task, r_threshold


# ---------------------------------------------------------------------------
# 画面
# ---------------------------------------------------------------------------
class CsvCleanerTool(ToolTab):
    TITLE = "検査CSV整形"
    DESCRIPTION = "検査行だけを残し、それ以外の行を削除します。残す行の中身は一切変更しません。"

    SETTINGS_FILE = "csv_cleaner_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)
        self.files: list[str] = []
        self.analysis: dict[str, tuple] = {}
        self._task = None
        self._pending_analysis = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        self.description = hint_label("")
        self.bind(self.description.setText, self.DESCRIPTION)
        layout.addWidget(self.description)

        sections = QSplitter(Qt.Vertical)
        options = QWidget()
        options_layout = QVBoxLayout(options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.addWidget(self._build_file_box())
        options_layout.addWidget(self._build_rule_box())
        sections.addWidget(options)
        sections.addWidget(self._build_preview_box())
        sections.setSizes([300, 650])
        layout.addWidget(sections, 1)
        layout.addWidget(self._build_output_box())
        layout.addLayout(self._build_action_row())

        self._restore_settings()

    # -- 1. ファイル選択 ----------------------------------------------------
    def _build_file_box(self) -> SectionBox:
        box = SectionBox("1. CSVを選ぶ")
        self.bind(box.setTitle, "1. CSVを選ぶ")

        self.file_list = DropFileList((".csv",))
        self.file_list.setMaximumHeight(110)
        self.file_list.files_dropped.connect(self._add_files)
        box.add(self.file_list)

        row = QHBoxLayout()
        self.btn_add = QPushButton()
        self.bind(self.btn_add.setText, "CSVを追加")
        self.btn_add.clicked.connect(self._choose_files)
        row.addWidget(self.btn_add)

        self.btn_remove = QPushButton()
        self.bind(self.btn_remove.setText, "選択を削除")
        self.btn_remove.clicked.connect(self._remove_selected)
        row.addWidget(self.btn_remove)

        self.btn_clear = QPushButton()
        self.bind(self.btn_clear.setText, "クリア")
        self.btn_clear.clicked.connect(self._clear_files)
        row.addWidget(self.btn_clear)

        row.addStretch(1)
        self.file_count = QLabel("0")
        row.addWidget(self.file_count)
        box.add(row)

        self.drop_hint = hint_label("")
        self.bind(self.drop_hint.setText, "エクスプローラから直接ドラッグ＆ドロップでも追加できます。")
        box.add(self.drop_hint)
        return box

    # -- 2. 保持ルール ------------------------------------------------------
    def _build_rule_box(self) -> SectionBox:
        box = SectionBox("2. 残す行のルール")
        self.bind(box.setTitle, "2. 残す行のルール")

        self.mode_group = QButtonGroup(self)

        self.radio_auto = QRadioButton()
        self.bind(self.radio_auto.setText, "検査Taskを自動判別（推奨）")
        self.radio_auto.setChecked(True)
        self.mode_group.addButton(self.radio_auto, 0)
        box.add(self.radio_auto)

        task_row = QHBoxLayout()
        self.radio_task = QRadioButton()
        self.bind(self.radio_task.setText, "TSK番号を指定")
        self.mode_group.addButton(self.radio_task, 1)
        task_row.addWidget(self.radio_task)

        self.task_combo = QComboBox()
        self.task_combo.setMinimumWidth(120)
        self.task_combo.currentIndexChanged.connect(lambda _i: self._refresh_preview())
        task_row.addWidget(self.task_combo)
        task_row.addStretch(1)
        box.add(task_row)

        self.radio_complexity = QRadioButton()
        self.bind(self.radio_complexity.setText, "行内の検査工具数で判別（TSK番号が無いCSV向け）")
        self.mode_group.addButton(self.radio_complexity, 2)
        box.add(self.radio_complexity)

        self.mode_group.idToggled.connect(lambda _id, checked: checked and self._refresh_preview())

        self.rule_hint = hint_label("")
        self.bind(
            self.rule_hint.setText,
            "行の削除だけを行い、残した行の列・順序・内容は一切変更しません。",
        )
        box.add(self.rule_hint)
        return box

    # -- 3. プレビュー ------------------------------------------------------
    def _build_preview_box(self) -> SectionBox:
        box = SectionBox("判別プレビュー")
        self.bind(box.setTitle, "判別プレビュー")

        self.model = SimpleTableModel()
        self.model.set_left_align_columns([0, 4, 5])
        self.proxy = NumericSortProxyModel()
        self.proxy.setSourceModel(self.model)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        box.add(self.table)

        self.bind_hook(self._retranslate_headers)
        return box

    def _retranslate_headers(self) -> None:
        headers = ["ファイル", "元の行数", "残す検査行", "削除する行", "判別ルール", "検出したTSK"]
        self.model.set_headers([self.tr(h) for h in headers])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 190)
        for col in (1, 2, 3):
            self.table.setColumnWidth(col, 110)
        self.table.setColumnWidth(4, 280)

    # -- 4. 出力 ------------------------------------------------------------
    def _build_output_box(self) -> SectionBox:
        box = SectionBox("3. 出力先")
        self.bind(box.setTitle, "3. 出力先")

        self.out_group = QButtonGroup(self)
        self.radio_subfolder = QRadioButton()
        self.bind(self.radio_subfolder.setText, "元CSVの隣に Cleaned フォルダを作る")
        self.radio_subfolder.setChecked(True)
        self.out_group.addButton(self.radio_subfolder, 0)
        box.add(self.radio_subfolder)

        fixed_row = QHBoxLayout()
        self.radio_fixed = QRadioButton()
        self.bind(self.radio_fixed.setText, "指定フォルダに出力")
        self.out_group.addButton(self.radio_fixed, 1)
        fixed_row.addWidget(self.radio_fixed)

        self.out_path = PathRow("", mode="folder", caption="出力フォルダを選択", label_width=0)
        self.out_path.edit.textChanged.connect(lambda _t: self.radio_fixed.setChecked(True))
        fixed_row.addWidget(self.out_path, 1)
        box.add(fixed_row)
        return box

    def _build_action_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.status_label = QLabel()
        self.bind(self.status_label.setText, "CSVの選択を待っています")
        row.addWidget(self.status_label)
        row.addStretch(1)

        self.btn_run = QPushButton()
        self.bind(self.btn_run.setText, "クリーニング実行")
        self.btn_run.clicked.connect(self._run_clean)
        row.addWidget(self.btn_run)
        return row

    # -- ファイル操作 -------------------------------------------------------
    def _choose_files(self) -> None:
        start = self.store.get("last_dir", os.path.expanduser("~"))
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("CSVを選択"), start, "CSV (*.csv);;すべてのファイル (*.*)"
        )
        if paths:
            self.store.set("last_dir", os.path.dirname(paths[0]))
            self.store.save()
            self._add_files(paths)

    def _add_files(self, paths) -> None:
        existing = {os.path.normcase(os.path.abspath(p)) for p in self.files}
        for path in paths:
            key = os.path.normcase(os.path.abspath(path))
            if key not in existing:
                self.files.append(path)
                existing.add(key)
        self._refresh_file_list()
        self._analyze_files()

    def _remove_selected(self) -> None:
        for item in self.file_list.selectedItems():
            path = item.data(Qt.UserRole)
            if path in self.files:
                self.files.remove(path)
                self.analysis.pop(path, None)
        self._refresh_file_list()
        self._rebuild_task_choices()
        self._refresh_preview()

    def _clear_files(self) -> None:
        self.files = []
        self.analysis = {}
        self._refresh_file_list()
        self.task_combo.clear()
        self._refresh_preview()

    def _refresh_file_list(self) -> None:
        self.file_list.clear()
        for path in self.files:
            self.file_list.addItem(os.path.basename(path))
            item = self.file_list.item(self.file_list.count() - 1)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
        self.file_count.setText(str(len(self.files)))

    # -- 解析 ---------------------------------------------------------------
    def _analyze_files(self) -> None:
        # Never replace a live task reference: doing so loses its completion
        # callback and can leave the Run button permanently blocked.
        if self._task is not None and self._task.is_running:
            self._pending_analysis = True
            return
        if not self.files:
            self._refresh_preview()
            return

        targets = [p for p in self.files if p not in self.analysis]
        if not targets:
            self._rebuild_task_choices()
            self._refresh_preview()
            return

        self.btn_run.setEnabled(False)
        self.set_status(self.tr("解析中..."))

        def work(report, paths):
            result = {}
            errors = []
            for i, path in enumerate(paths, start=1):
                report(f"{i}/{len(paths)}  {os.path.basename(path)}")
                try:
                    rows, enc = cleaner_read_csv(path)
                    features, task_stats, auto_task, threshold = cleaner_analyze_rows(rows)
                    result[path] = (rows, enc, features, task_stats, auto_task, threshold)
                except Exception as exc:
                    errors.append(f"{os.path.basename(path)}: {exc}")
            return result, errors

        self._task = BackgroundTask(work, targets, parent=self)
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_analyzed)
        self._task.failed.connect(self._on_failed)
        self._task.start()

    def _on_analyzed(self, payload) -> None:
        # The preview is complete. Release its task reference BEFORE enabling
        # cleaning; previously _run_clean() always saw a non-None _task.
        self._task = None
        result, errors = payload
        selected = set(self.files)
        self.analysis.update({path: data for path, data in result.items() if path in selected})
        self._rebuild_task_choices()
        self._refresh_preview()
        if errors:
            warn(self, "一部のファイルを読めませんでした", "\n".join(errors[:20]))
        if self._pending_analysis:
            self._pending_analysis = False
            self._analyze_files()  # Pick up CSVs added while the worker was busy.
        else:
            self.btn_run.setEnabled(bool(self.analysis))

    def _on_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_run.setEnabled(bool(self.analysis))
        warn(self, "解析に失敗しました", message)
        if self._pending_analysis:
            self._pending_analysis = False
            self._analyze_files()

    def _rebuild_task_choices(self) -> None:
        all_tasks: set[str] = set()
        autos = []
        for value in self.analysis.values():
            all_tasks.update(value[3].keys())
            if value[4]:
                autos.append(value[4])
        tasks = sorted(all_tasks, key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else x))

        current = self.task_combo.currentText()
        self.task_combo.blockSignals(True)
        self.task_combo.clear()
        self.task_combo.addItems(tasks)
        if current in tasks:
            self.task_combo.setCurrentText(current)
        elif autos:
            self.task_combo.setCurrentText(Counter(autos).most_common(1)[0][0])
        self.task_combo.blockSignals(False)

    def _mode(self) -> str:
        return {0: "auto", 1: "task", 2: "complexity"}.get(self.mode_group.checkedId(), "auto")

    def _refresh_preview(self) -> None:
        rows_out = []
        total_keep = total_remove = 0
        for path in self.files:
            data = self.analysis.get(path)
            if not data:
                continue
            rows = data[0]
            try:
                keep, reason, _f, task_stats, _a, _t = cleaner_choose_keep_mask(
                    rows, self._mode(), self.task_combo.currentText()
                )
                kept = sum(keep)
                removed = len(rows) - kept
                tasks_text = ", ".join(
                    f"{t}:{s['rows']}" for t, s in sorted(task_stats.items())
                ) or self.tr("TSK標記なし")
                rows_out.append([os.path.basename(path), len(rows), kept, removed, reason, tasks_text])
                total_keep += kept
                total_remove += removed
            except Exception as exc:
                rows_out.append([os.path.basename(path), len(rows), 0, len(rows), str(exc), ""])

        self.model.set_rows(rows_out)
        if self.analysis:
            text = self.tr("残す予定") + f" {total_keep} / " + self.tr("削除予定") + f" {total_remove}"
        else:
            text = self.tr("CSVの選択を待っています")
        self.status_label.setText(text)
        self.set_status(text)

    # -- 実行 ---------------------------------------------------------------
    def _run_clean(self) -> None:
        if not self.analysis:
            warn(self, "確認", self.tr("先にCSVを選んでください。"))
            return
        if self._task is not None and self._task.is_running:
            warn(self, "処理中", self.tr("別の処理が実行中です。"))
            return
        if self._mode() == "task" and not self.task_combo.currentText():
            warn(self, "確認", self.tr("残すTSK番号を選んでください。"))
            return

        base_output = ""
        if self.out_group.checkedId() == 1:
            base_output = self.out_path.value()
            if not base_output:
                warn(self, "確認", self.tr("出力フォルダを選んでください。"))
                return
            os.makedirs(base_output, exist_ok=True)

        # UI threadではファイル出力も大きな行走査もしない。
        mode = self._mode()
        task_id = self.task_combo.currentText()
        files = list(self.files)
        analysis = self.analysis
        self.btn_run.setEnabled(False)
        self.set_status(self.tr("クリーニング中..."))

        def work(report, paths, analyzed, output_root, selected_mode, selected_task):
            results = []
            for idx, path in enumerate(paths, start=1):
                if report.cancelled:
                    break
                data = analyzed.get(path)
                if not data:
                    continue
                rows, enc = data[0], data[1]
                report(f"{idx}/{len(paths)}  {os.path.basename(path)}")
                keep, _reason, *_rest = cleaner_choose_keep_mask(
                    rows, selected_mode, selected_task)
                kept_count = sum(1 for flag in keep if flag)
                if kept_count <= 0:
                    results.append(f"{os.path.basename(path)}: 0行のため出力しません")
                    continue

                out_dir = output_root or os.path.join(os.path.dirname(path), "Cleaned")
                os.makedirs(out_dir, exist_ok=True)
                stem, _ = os.path.splitext(os.path.basename(path))
                out_path = os.path.join(out_dir, stem + "_inspection_rows.csv")
                with open(out_path, "w", encoding=enc, newline="") as f:
                    writer = csv.writer(f, lineterminator="\n")
                    for row_index, (row, flag) in enumerate(zip(rows, keep), start=1):
                        if flag:
                            writer.writerow(row)
                        if row_index % 5000 == 0:
                            report.cooperate()
                results.append(
                    f"{os.path.basename(path)}: {len(rows)} → {kept_count}"
                    f"（-{len(rows) - kept_count}）\n{out_path}"
                )
            return results

        self._task = BackgroundTask(
            work, files, analysis, base_output, mode, task_id,
            parent=self, workload="heavy_io")
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_clean_done)
        self._task.failed.connect(self._on_clean_failed)
        self._task.start()

    def _on_clean_done(self, results) -> None:
        self._task = None
        self.btn_run.setEnabled(True)
        self.set_status(self.tr("クリーニング完了"))
        info(self, "完了", "\n\n".join(results))
        if self._pending_analysis:
            self._pending_analysis = False
            self._analyze_files()

    def _on_clean_failed(self, message: str, _detail: str) -> None:
        self._task = None
        self.btn_run.setEnabled(True)
        self.set_status(self.tr("クリーニング失敗"))
        warn(self, "エラー", message)
        if self._pending_analysis:
            self._pending_analysis = False
            self._analyze_files()

    # -- 設定の保存・復元 ---------------------------------------------------
    def _restore_settings(self) -> None:
        mode = self.store.get("mode", "auto")
        {"auto": self.radio_auto, "task": self.radio_task, "complexity": self.radio_complexity}.get(
            mode, self.radio_auto
        ).setChecked(True)
        self.out_path.set_value(self.store.get("output_dir", ""))
        if self.store.get("output_mode") == "fixed" and self.out_path.value():
            self.radio_fixed.setChecked(True)

    def on_close(self) -> bool:
        if self._task is not None:
            self._task.cancel()
        self.store.update({
            "mode": self._mode(),
            "output_mode": "fixed" if self.out_group.checkedId() == 1 else "subfolder",
            "output_dir": self.out_path.value(),
        })
        self.store.save()
        return True


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(CsvCleanerTool))
