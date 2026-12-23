# -*- coding: utf-8 -*-
"""CSV結合（原版【模块13】の移植）。

2〜5個のCSVを、一覧の順番どおりに先頭から末尾へ連結する。
元のファイルには一切手を触れない。結合結果は原版と同じ。

Qt版で良くなったところ
----------------------
* ドラッグ＆ドロップでファイルを追加できる
* 一覧の中で行をドラッグして順番を入れ替えられる（原版は上へ/下へボタンのみ。
  ボタンも残してある）
* 読み込みと結合はバックグラウンドで走る。原版の queue + after(100) ポーリングは不要になった
"""

from __future__ import annotations

import csv
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QButtonGroup,
    QVBoxLayout,
    QSplitter, QWidget,
)

from core.csv_utils import detect_dialect, detect_encoding
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import (
    DropFileList,
    LogPanel,
    PathRow,
    SectionBox,
    error,
    hint_label,
    info,
    warn,
)
from core.worker import BackgroundTask

MAX_FILES = 5
MIN_FILES = 2


@dataclass
class CsvInfo:
    path: str
    encoding: str
    rows: list
    max_columns: int


def read_csv_info(path: str) -> CsvInfo:
    """互換用の全行読み取り。V4.3では巨大なtext複製を作らない。"""
    encoding = detect_encoding(path)
    with open(path, "r", encoding=encoding, newline="") as f:
        sample = f.read(65536)
        dialect = detect_dialect(sample)
        f.seek(0)
        rows = list(csv.reader(f, dialect))
    max_columns = max((len(row) for row in rows), default=0)
    return CsvInfo(path=path, encoding=encoding, rows=rows, max_columns=max_columns)


def merge_rows(infos: list[CsvInfo], header_mode: str) -> list[list[str]]:
    """原版 _merge_rows と同一。見出し行の扱いだけが3通りある。"""
    merged: list[list[str]] = []
    for index, info_item in enumerate(infos):
        rows = info_item.rows
        if header_mode == "raw":
            selected = rows
        elif header_mode == "first_header":
            selected = rows if index == 0 else rows[1:]
        elif header_mode == "no_header":
            selected = rows[1:]
        else:
            raise ValueError("未知の見出し処理方式")
        merged.extend(selected)
    return merged


class CsvMergerTool(ToolTab):
    TITLE = "CSV結合"
    DESCRIPTION = "2〜5個のCSVを一覧の順番どおりに連結します。元のファイルは変更しません。"

    SETTINGS_FILE = "csv_merger_settings.json"

    def build(self) -> None:
        self.store = JsonStore(self.SETTINGS_FILE)
        self.file_paths: list[str] = []
        self.busy = False
        self._task = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        self.description = hint_label("")
        self.bind(self.description.setText, self.DESCRIPTION)
        layout.addWidget(self.description)

        sections = QSplitter(Qt.Vertical)
        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.addWidget(self._build_file_box(), 1)
        top_layout.addWidget(self._build_option_box())
        top_layout.addWidget(self._build_output_box())
        top_layout.addLayout(self._build_action_row())
        sections.addWidget(top)
        sections.addWidget(self._build_log_box())
        sections.setSizes([650, 300])
        layout.addWidget(sections, 1)

        self.status_label = QLabel()
        self.bind(self.status_label.setText, "2〜5個のCSVを選んでください。")
        layout.addWidget(self.status_label)

        self._restore_settings()

    # -- 1. 入力ファイル ----------------------------------------------------
    def _build_file_box(self) -> SectionBox:
        box = SectionBox("1. 入力ファイルと連結順")
        self.bind(box.setTitle, "1. 入力ファイルと連結順")

        self.file_list = DropFileList((".csv",))
        self.file_list.files_dropped.connect(self._add_paths)
        # 行をドラッグして並べ替えられるようにする（原版には無かった）
        self.file_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.file_list.setDefaultDropAction(Qt.MoveAction)
        self.file_list.setSelectionMode(QListWidget.SingleSelection)
        self.file_list.model().rowsMoved.connect(lambda *_: self._sync_order_from_list())
        box.add(self.file_list)

        row = QHBoxLayout()
        self.btn_add = QPushButton()
        self.bind(self.btn_add.setText, "CSVを追加")
        self.btn_add.clicked.connect(self._choose_files)
        row.addWidget(self.btn_add)

        self.btn_remove = QPushButton()
        self.bind(self.btn_remove.setText, "削除")
        self.btn_remove.clicked.connect(self._remove_selected)
        row.addWidget(self.btn_remove)

        self.btn_up = QPushButton()
        self.bind(self.btn_up.setText, "上へ")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        row.addWidget(self.btn_up)

        self.btn_down = QPushButton()
        self.bind(self.btn_down.setText, "下へ")
        self.btn_down.clicked.connect(lambda: self._move_selected(1))
        row.addWidget(self.btn_down)

        self.btn_clear = QPushButton()
        self.bind(self.btn_clear.setText, "クリア")
        self.btn_clear.clicked.connect(self._clear_files)
        row.addWidget(self.btn_clear)

        row.addStretch(1)
        self.count_label = QLabel(f"0 / {MAX_FILES}")
        row.addWidget(self.count_label)
        box.add(row)

        self.drop_hint = hint_label("")
        self.bind(
            self.drop_hint.setText,
            "ドラッグ＆ドロップで追加できます。一覧の行はドラッグで並べ替えられます。",
        )
        box.add(self.drop_hint)
        return box

    # -- 2. 結合設定 --------------------------------------------------------
    def _build_option_box(self) -> SectionBox:
        box = SectionBox("2. 結合設定")
        self.bind(box.setTitle, "2. 結合設定")

        self.header_group = QButtonGroup(self)
        self.radio_raw = QRadioButton()
        self.bind(self.radio_raw.setText, "すべてそのまま連結（見出しなし検査CSV向け・推奨）")
        self.radio_raw.setChecked(True)
        self.header_group.addButton(self.radio_raw, 0)
        box.add(self.radio_raw)

        self.radio_first = QRadioButton()
        self.bind(self.radio_first.setText, "最初のCSVの1行目だけ残す")
        self.header_group.addButton(self.radio_first, 1)
        box.add(self.radio_first)

        self.radio_none = QRadioButton()
        self.bind(self.radio_none.setText, "すべてのCSVの1行目を削除")
        self.header_group.addButton(self.radio_none, 2)
        box.add(self.radio_none)

        enc_row = QHBoxLayout()
        self.enc_label = QLabel()
        self.bind(self.enc_label.setText, "出力文字コード")
        enc_row.addWidget(self.enc_label)

        self.enc_combo = QComboBox()
        self.enc_combo.addItems(["same", "utf-8-sig", "cp932"])
        enc_row.addWidget(self.enc_combo)

        self.enc_hint = hint_label("", wrap=False)
        self.bind(self.enc_hint.setText, "same = 最初のCSVと同じ文字コードを使う")
        enc_row.addWidget(self.enc_hint)
        enc_row.addStretch(1)
        box.add(enc_row)
        return box

    # -- 3. 出力先 ----------------------------------------------------------
    def _build_output_box(self) -> SectionBox:
        box = SectionBox("3. 出力ファイル")
        self.bind(box.setTitle, "3. 出力ファイル")
        self.out_path = PathRow(
            "", mode="save", caption="結合CSVの保存先", file_filter="CSV (*.csv)", label_width=0
        )
        box.add(self.out_path)
        return box

    def _build_action_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.btn_check = QPushButton()
        self.bind(self.btn_check.setText, "ファイルを確認")
        self.btn_check.clicked.connect(lambda: self._start("check"))
        row.addWidget(self.btn_check)

        self.btn_merge = QPushButton()
        self.bind(self.btn_merge.setText, "結合を実行")
        self.btn_merge.setDefault(True)
        self.btn_merge.clicked.connect(lambda: self._start("merge"))
        row.addWidget(self.btn_merge)

        self.btn_split = QPushButton()
        self.bind(self.btn_split.setText, "CSV分割")
        self.btn_split.clicked.connect(self._start_split)
        row.addWidget(self.btn_split)

        row.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(220)
        self.progress.hide()
        row.addWidget(self.progress)
        return row

    def _build_log_box(self) -> SectionBox:
        box = SectionBox("確認結果とログ")
        self.bind(box.setTitle, "確認結果とログ")
        self.log = LogPanel()
        box.add(self.log)
        return box

    # -- ファイル操作 -------------------------------------------------------
    def _choose_files(self) -> None:
        if self.busy:
            return
        if len(self.file_paths) >= MAX_FILES:
            info(self, "CSV結合", self.tr("追加できるCSVは5個までです。"))
            return
        start = self.store.get("last_dir", os.path.expanduser("~"))
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("CSVファイルを選択"), start, "CSV (*.csv);;すべてのファイル (*.*)"
        )
        if paths:
            self.store.set("last_dir", os.path.dirname(paths[0]))
            self.store.save()
            self._add_paths(paths)

    def _add_paths(self, paths) -> None:
        if self.busy:
            return
        existing = {os.path.normcase(os.path.abspath(p)) for p in self.file_paths}
        for path in paths:
            key = os.path.normcase(os.path.abspath(path))
            if key in existing or len(self.file_paths) >= MAX_FILES:
                continue
            self.file_paths.append(path)
            existing.add(key)
        self._refresh_list()
        self._suggest_output_path()

    def _remove_selected(self) -> None:
        if self.busy:
            return
        row = self.file_list.currentRow()
        if 0 <= row < len(self.file_paths):
            del self.file_paths[row]
            self._refresh_list()

    def _move_selected(self, offset: int) -> None:
        if self.busy:
            return
        row = self.file_list.currentRow()
        new_row = row + offset
        if row < 0 or not 0 <= new_row < len(self.file_paths):
            return
        self.file_paths[row], self.file_paths[new_row] = self.file_paths[new_row], self.file_paths[row]
        self._refresh_list(select=new_row)

    def _clear_files(self) -> None:
        if self.busy:
            return
        self.file_paths.clear()
        self.out_path.set_value("")
        self._refresh_list()
        self.log.clear()

    def _sync_order_from_list(self) -> None:
        """行をドラッグで並べ替えたあと、内部のリストも同じ順にそろえる。"""
        order = []
        for i in range(self.file_list.count()):
            path = self.file_list.item(i).data(Qt.UserRole)
            if path:
                order.append(path)
        if len(order) == len(self.file_paths):
            self.file_paths = order
        self._refresh_list()

    def _refresh_list(self, select: int | None = None) -> None:
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for index, path in enumerate(self.file_paths, start=1):
            p = Path(path)
            self.file_list.addItem(f"{index}.  {p.name}      ［{p.parent}］")
            item = self.file_list.item(self.file_list.count() - 1)
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
        self.file_list.blockSignals(False)
        if select is not None and 0 <= select < self.file_list.count():
            self.file_list.setCurrentRow(select)
        self.count_label.setText(f"{len(self.file_paths)} / {MAX_FILES}")
        self.status_label.setText(
            self.tr("選択済み") + f" {len(self.file_paths)} " + self.tr("個のCSV")
        )

    def _suggest_output_path(self) -> None:
        if not self.file_paths or self.out_path.value():
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.out_path.set_value(str(Path(self.file_paths[0]).parent / f"merged_{stamp}.csv"))

    # -- 実行 ---------------------------------------------------------------
    def _validate(self, require_output: bool) -> bool:
        if len(self.file_paths) < MIN_FILES:
            warn(self, "CSV結合", self.tr("CSVを2個以上選んでください。"))
            return False
        if len(self.file_paths) > MAX_FILES:
            warn(self, "CSV結合", self.tr("CSVは5個までです。"))
            return False
        missing = [p for p in self.file_paths if not Path(p).is_file()]
        if missing:
            error(self, "CSV結合", self.tr("次のファイルが見つかりません：") + "\n" + "\n".join(missing))
            return False
        if require_output:
            output = self.out_path.value()
            if not output:
                warn(self, "CSV結合", self.tr("出力先を選んでください。"))
                return False
            output_abs = os.path.normcase(os.path.abspath(output))
            inputs = {os.path.normcase(os.path.abspath(p)) for p in self.file_paths}
            if output_abs in inputs:
                error(self, "CSV結合", self.tr("出力先は入力ファイルと同じにできません。"))
                return False
        return True

    def _header_mode(self) -> str:
        return {0: "raw", 1: "first_header", 2: "no_header"}.get(
            self.header_group.checkedId(), "raw"
        )

    def _start_split(self) -> None:
        if self.busy:
            return
        selected = self.file_list.currentItem()
        start = selected.data(Qt.UserRole) if selected else self.store.get("last_dir", str(Path.home()))
        source, _ = QFileDialog.getOpenFileName(self, "分割するCSVを選択", start, "CSV (*.csv)")
        if not source:
            return
        count, accepted = QInputDialog.getInt(self, "CSV分割", "分割するファイル数", 2, 2, 999)
        if not accepted:
            return
        modes = ["見出しなし（検査CSV向け）", "1行目を各ファイルの見出しにする"]
        mode, accepted = QInputDialog.getItem(self, "CSV分割", "先頭行の扱い", modes, 0, False)
        if not accepted:
            return
        destination = QFileDialog.getExistingDirectory(self, "分割CSVの保存先", str(Path(source).parent))
        if not destination:
            return

        self._begin_task()
        self._task = BackgroundTask(
            _split_worker, source, destination, count, mode == modes[1], parent=self,
        )
        self._connect_task()

    def _begin_task(self) -> None:
        self.busy = True
        self.btn_check.setEnabled(False)
        self.btn_merge.setEnabled(False)
        self.btn_split.setEnabled(False)
        self.progress.show()
        self.log.clear()
        self.set_status(self.tr("CSVを読み込んでいます..."))

    def _connect_task(self) -> None:
        self._task.progress.connect(self.set_status)
        self._task.finished_ok.connect(self._on_done)
        self._task.failed.connect(self._on_failed)
        self._task.start()

    def _start(self, action: str) -> None:
        if self.busy or not self._validate(require_output=(action == "merge")):
            return

        self._begin_task()
        self._task = BackgroundTask(
            _merge_worker,
            action,
            list(self.file_paths),
            self._header_mode(),
            self.enc_combo.currentText(),
            self.out_path.value(),
            parent=self,
        )
        self._connect_task()

    def _on_done(self, payload) -> None:
        action, log_text, output_file = payload
        self.log.append_text(log_text)
        if action == "split":
            self._finish(self.tr("分割完了"))
            info(self, "CSV分割", output_file)
            return
        self._finish(self.tr("確認完了") if action == "check" else self.tr("結合完了"))
        if action == "merge":
            info(self, "CSV結合", self.tr("CSVの結合が完了しました。") + f"\n\n{output_file}")

    def _on_failed(self, message: str, detail: str) -> None:
        self.log.append_text(f"{message}\n\n{detail}\n")
        self._finish(self.tr("処理に失敗しました。"))
        error(self, "CSV結合", message)

    def _finish(self, status: str) -> None:
        self.busy = False
        self.progress.hide()
        self.btn_check.setEnabled(True)
        self.btn_merge.setEnabled(True)
        self.btn_split.setEnabled(True)
        self.status_label.setText(status)
        self.set_status(status)

    # -- 設定 ---------------------------------------------------------------
    def _restore_settings(self) -> None:
        mode = self.store.get("header_mode", "raw")
        {"raw": self.radio_raw, "first_header": self.radio_first, "no_header": self.radio_none}.get(
            mode, self.radio_raw
        ).setChecked(True)
        enc = self.store.get("output_encoding", "same")
        if self.enc_combo.findText(enc) >= 0:
            self.enc_combo.setCurrentText(enc)

    def on_close(self) -> bool:
        if self.busy:
            from core.widgets import ask_yes_no

            if not ask_yes_no(self, "CSV結合", self.tr("処理中です。終了してもよろしいですか？")):
                return False
        self.store.update({
            "header_mode": self._header_mode(),
            "output_encoding": self.enc_combo.currentText(),
        })
        self.store.save()
        return True


def _open_csv_reader(path: str):
    """encoding/dialectを判定してストリームreaderを返すための情報を作る。"""
    encoding = detect_encoding(path)
    with open(path, "r", encoding=encoding, newline="") as f:
        sample = f.read(65536)
    return encoding, detect_dialect(sample)


def _scan_csv_stream(report, path: str):
    encoding, dialect = _open_csv_reader(path)
    rows = 0
    max_columns = 0
    with open(path, "r", encoding=encoding, newline="") as f:
        reader = csv.reader(f, dialect)
        for row in reader:
            rows += 1
            if len(row) > max_columns:
                max_columns = len(row)
            if rows % 5000 == 0:
                report.cooperate()
    return encoding, rows, max_columns


def _split_worker(report, source: str, destination: str, count: int, has_header: bool):
    encoding, total, _ = _scan_csv_stream(report, source)
    data_rows = total - int(has_header)
    if count > data_rows:
        raise ValueError(f"分割数（{count}）はデータ行数（{max(0, data_rows)}）以下にしてください。")

    _, dialect = _open_csv_reader(source)
    base, extra = divmod(data_rows, count)
    folder = Path(tempfile.mkdtemp(prefix=f"{Path(source).stem[:60]}_split_", dir=destination))
    files = []
    try:
        with open(source, encoding=encoding, newline="") as stream:
            reader = csv.reader(stream, dialect)
            header = next(reader) if has_header else None
            for part in range(1, count + 1):
                report.cooperate()
                report(f"分割中 {part}/{count}")
                path = folder / f"part_{part:03d}.csv"
                with path.open("x", encoding=encoding, newline="") as output:
                    files.append(path)
                    writer = csv.writer(output, dialect)
                    if header is not None:
                        writer.writerow(header)
                    for row_index in range(base + (part <= extra)):
                        if row_index % 5000 == 0:
                            report.cooperate()
                        writer.writerow(next(reader))
            if next(reader, None) is not None:
                raise ValueError("処理中に元のCSVが変更されました。")
    except BaseException:
        for path in files:
            path.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return "split", f"{data_rows} 行を {count} ファイルに分割しました。\n{folder}", str(folder)


def _merge_worker(report, action: str, paths: list[str], header_mode: str,
                  output_encoding: str, output_path: str):
    """V4.3 streaming CSV worker。

    旧版は各CSVを ``list(csv.reader(...))`` で全部RAMへ載せ、さらに結合listを
    作っていた。ここでは確認は行数だけ数え、結合は入力→一時出力へ1行ずつ流す。
    """
    if action == "check":
        scans = []
        total_after_merge = 0
        for index, path in enumerate(paths, start=1):
            report(f"読み込み中 {index}/{len(paths)}：{Path(path).name}")
            enc, row_count, max_cols = _scan_csv_stream(report, path)
            scans.append((path, enc, row_count, max_cols))
            skip = 0
            if header_mode == "no_header":
                skip = 1
            elif header_mode == "first_header" and index > 1:
                skip = 1
            total_after_merge += max(0, row_count - skip)

        lines = ["読み取り結果：\n"]
        for index, (path, enc, row_count, max_cols) in enumerate(scans, start=1):
            lines.append(
                f"{index}. {Path(path).name}\n"
                f"   文字コード：{enc} | 行数：{row_count} | 最大列数：{max_cols}\n"
            )
        column_counts = {item[3] for item in scans}
        if len(column_counts) == 1:
            lines.append("\n列数チェック：一致\n")
        else:
            lines.append("\n警告：各CSVの最大列数が一致しませんが、行単位でそのまま連結できます。\n")
        lines.append(f"結合後の予想行数：{total_after_merge}\n")
        return action, "".join(lines), ""

    # merge: 全行をRAMに保持せず安全な一時ファイルへ書く。
    first_encoding, _ = _open_csv_reader(paths[0])
    encoding_out = first_encoding if output_encoding == "same" else output_encoding
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = output_file.with_name(output_file.name + ".part")
    scans = []
    total_written = 0
    try:
        with open(tmp_file, "w", encoding=encoding_out, newline="") as out:
            writer = csv.writer(out, lineterminator="\n")
            for file_index, path in enumerate(paths):
                report(f"結合中 {file_index + 1}/{len(paths)}：{Path(path).name}")
                enc, dialect = _open_csv_reader(path)
                row_count = 0
                max_cols = 0
                with open(path, "r", encoding=enc, newline="") as src:
                    reader = csv.reader(src, dialect)
                    for row_index, row in enumerate(reader):
                        if report.cancelled:
                            raise RuntimeError("処理を停止しました。")
                        row_count += 1
                        max_cols = max(max_cols, len(row))
                        skip = (header_mode == "no_header" and row_index == 0) or (
                            header_mode == "first_header" and file_index > 0 and row_index == 0)
                        if not skip:
                            writer.writerow(row)
                            total_written += 1
                        if row_count % 5000 == 0:
                            report.cooperate()
                scans.append((path, enc, row_count, max_cols))
        os.replace(tmp_file, output_file)
    except Exception:
        try:
            if tmp_file.exists():
                tmp_file.unlink()
        except OSError:
            pass
        raise

    lines = ["読み取り結果：\n"]
    for index, (path, enc, row_count, max_cols) in enumerate(scans, start=1):
        lines.append(
            f"{index}. {Path(path).name}\n"
            f"   文字コード：{enc} | 行数：{row_count} | 最大列数：{max_cols}\n"
        )
    column_counts = {item[3] for item in scans}
    lines.append("\n列数チェック：一致\n" if len(column_counts) == 1 else
                 "\n警告：各CSVの最大列数が一致しませんが、行単位でそのまま連結できます。\n")
    lines.append(f"結合後の行数：{total_written}\n")
    lines.append(f"出力文字コード：{encoding_out}\n")
    lines.append(f"保存先：{output_file}\n")
    return action, "".join(lines), str(output_file)


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(CsvMergerTool))

