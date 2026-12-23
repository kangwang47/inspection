# -*- coding: utf-8 -*-
"""繰返し精度評価で使うダイアログ。

原版の tk.Toplevel をそれぞれ QDialog に置き換えたもの。
中身の項目と既定値は原版のまま。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QButtonGroup,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.responsive_layout import FlowLayout, constrain_combo
from core.file_workspace import AdaptivePathRows, file_path_line
from core.paths import data_path as app_path
from core.widgets import SectionBox, hint_label, info, warn

from .analysis import AnalysisConfig, RunConfig

__all__ = ["SettingsDialog", "ZipDialog", "ImageSortDialog", "BackupRestoreDialog"]


class SettingsDialog(QDialog):
    """入力設定（各回のCSVと画像フォルダ）。

    原版は Canvas + Scrollbar を手組みしていたが、QScrollArea に置き換えた。
    5回分並べても崩れない。
    """

    def __init__(self, config: AnalysisConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle(tr("入力設定"))
        self.resize(1150, 680)

        self._rows: list[dict] = []

        layout = QVBoxLayout(self)
        n = config.normalized_run_count()

        note = hint_label(
            tr("現在の回数設定") + f": {n}" + tr("回（回数はメイン画面のツールバーで変更できます）") + "\n"
            + tr("各回のCSVと、それぞれに対応する画像フォルダ（OK/NG/GRAYの親）を設定します。")
            + tr("各CSVごとに「20行単位で反転」の適用有無を選べます。")
        )
        layout.addWidget(note)

        layout.addWidget(self._build_meta_box())
        layout.addWidget(self._build_runs_area(n), 1)
        layout.addWidget(self._build_common_box())

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText(tr("保存して閉じる"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("キャンセル"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # -- レポート基本情報 ---------------------------------------------------
    def _build_meta_box(self) -> SectionBox:
        box = SectionBox(tr("レポート基本情報"))
        fields = FlowLayout()
        self.target_edit = QLineEdit(self.config.target_accuracy)
        self.target_edit.setMaximumWidth(90)
        fields.add_field(QLabel(tr("目標一致率（%）")), self.target_edit)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        constrain_combo(self.model_combo, 12)
        self.model_combo.addItems(self.config.machine_models)
        self.model_combo.setCurrentText(self.config.machine_model)
        fields.add_field(QLabel(tr("機種")), self.model_combo)
        btn_register = QPushButton(tr("機種登録"))
        btn_register.clicked.connect(self._register_model)
        fields.addWidget(btn_register)
        btn_delete = QPushButton(tr("選択機種を削除"))
        btn_delete.clicked.connect(self._delete_model)
        fields.addWidget(btn_delete)
        self.side_combo = QComboBox()
        self.side_combo.addItems(["A端", "B端"])
        self.side_combo.setCurrentText(self.config.inspection_side)
        fields.add_field(QLabel(tr("検査端")), self.side_combo)
        box.add(fields)
        return box

    def _register_model(self) -> None:
        name = self.model_combo.currentText().strip()
        if not name:
            warn(self, "機種登録", tr("登録する機種名を入力してください。"))
            return
        if name not in self.config.machine_models:
            self.config.machine_models.append(name)
            self.config.machine_models.sort()
            self.model_combo.clear()
            self.model_combo.addItems(self.config.machine_models)
            self.model_combo.setCurrentText(name)
        info(self, "機種登録", tr("機種を登録しました。") + f"\n{name}")

    def _delete_model(self) -> None:
        name = self.model_combo.currentText().strip()
        if name in self.config.machine_models:
            self.config.machine_models.remove(name)
            self.model_combo.clear()
            self.model_combo.addItems(self.config.machine_models)
            self.model_combo.setCurrentText("")

    # -- 各回の設定 ---------------------------------------------------------
    def _build_runs_area(self, n: int) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)

        holder = QWidget()
        holder_layout = QVBoxLayout(holder)

        for i in range(n):
            run = self.config.runs[i]
            box = SectionBox(f"{i + 1}" + tr("回目"))

            paths = AdaptivePathRows(controls=False, label_width=120)
            csv_edit = file_path_line(run.csv)
            btn_csv = QPushButton(tr("参照"))
            btn_csv.clicked.connect(lambda _c, e=csv_edit: self._pick_csv(e))
            paths.add_row(QLabel(tr("CSV")), csv_edit, btn_csv)
            img_edit = file_path_line(run.image_dir)
            btn_img = QPushButton(tr("参照"))
            btn_img.clicked.connect(lambda _c, e=img_edit: self._pick_folder(e, "画像フォルダを選択"))
            paths.add_row(QLabel(tr("画像フォルダ")), img_edit, btn_img)
            box.add(paths)
            reverse_check = QCheckBox(tr("20行単位で反転する"))
            reverse_check.setChecked(bool(run.reverse))
            box.add(reverse_check)
            self._rows.append({
                "csv": csv_edit,
                "reverse": reverse_check,
                "image_dir": img_edit,
            })
            holder_layout.addWidget(box)

        holder_layout.addStretch(1)
        area.setWidget(holder)
        return area

    @staticmethod
    def _fixed_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setMinimumWidth(120)
        return label

    def _pick_csv(self, edit: QLineEdit) -> None:
        start = edit.text().strip() or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("CSVを選択"), start, "CSV (*.csv);;すべてのファイル (*.*)"
        )
        if path:
            edit.setText(path)

    def _pick_folder(self, edit: QLineEdit, caption: str) -> None:
        start = edit.text().strip() or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(self, tr(caption), start)
        if path:
            edit.setText(path)

    # -- 共通設定 -----------------------------------------------------------
    def _build_common_box(self) -> SectionBox:
        box = SectionBox(tr("共通設定"))

        row = QHBoxLayout()
        all_button = QPushButton(tr("5回分を同一フォルダから設定"))
        all_button.setToolTip(tr("現在の全回の画像フォルダへ同じパスを入力します（CSVは変更しません）"))
        all_button.clicked.connect(lambda: self._apply_all("image_dir"))
        row.addWidget(all_button)
        row.addWidget(hint_label(tr("画像はプレビューとレポートで共通です。")))
        row.addStretch(1)
        box.add(row)

        block_row = QHBoxLayout()
        block_row.addWidget(QLabel(tr("反転ブロック行数")))
        self.block_edit = QLineEdit(self.config.block_size)
        self.block_edit.setMaximumWidth(80)
        block_row.addWidget(self.block_edit)
        block_row.addWidget(QLabel(tr("反転対象の先頭行数")))
        self.max_rows_edit = QLineEdit(self.config.max_rows)
        self.max_rows_edit.setMaximumWidth(80)
        block_row.addWidget(self.max_rows_edit)
        block_row.addStretch(1)
        box.add(block_row)
        return box

    def _apply_all(self, field_name: str = "image_dir") -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("全回に同じ画像フォルダを設定"))
        if folder:
            for row in self._rows:
                row["image_dir"].setText(folder)

    # -- 確定 ---------------------------------------------------------------
    def _on_accept(self) -> None:
        try:
            value = float(self.target_edit.text().strip())
            if not 0 <= value <= 100:
                raise ValueError
        except Exception:
            warn(self, "入力エラー", tr("目標一致率は0〜100の数値で入力してください。"))
            return

        for i, row in enumerate(self._rows):
            self.config.runs[i] = RunConfig(
                csv=row["csv"].text().strip(),
                reverse=row["reverse"].isChecked(),
                image_dir=row["image_dir"].text().strip(),
                report_image_dir=row["image_dir"].text().strip(),
            )
        self.config.same_image_folder = True
        self.config.target_accuracy = self.target_edit.text().strip()
        self.config.machine_model = self.model_combo.currentText().strip()
        self.config.inspection_side = self.side_combo.currentText()
        self.config.block_size = self.block_edit.text().strip()
        self.config.max_rows = self.max_rows_edit.text().strip()
        self.config.sync_report_folders()
        self.accept()


class ZipDialog(QDialog):
    """CSV・対応画像ZIP作成。"""

    def __init__(self, config: AnalysisConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle(tr("CSV・対応画像ZIP作成"))
        self.resize(760, 520)

        layout = QVBoxLayout(self)
        layout.addWidget(hint_label(
            tr("選択した各回について、CSV 1個とCSV内タイムスタンプに一致する画像だけを、"
               "回ごとに別々のZIPへ保存します。")
        ))

        run_box = SectionBox(tr("出力対象"))
        self.run_checks: list[QCheckBox] = []
        n = config.normalized_run_count()
        for i in range(n):
            csv_path = config.runs[i].csv.strip()
            label = f"第{i + 1}回  " + (os.path.basename(csv_path) if csv_path else tr("CSV未設定"))
            check = QCheckBox(label)
            check.setChecked(bool(csv_path and os.path.isfile(csv_path)))
            self.run_checks.append(check)
            run_box.add(check)

        select_row = QHBoxLayout()
        btn_all = QPushButton(tr("全選択"))
        btn_all.clicked.connect(lambda: [c.setChecked(True) for c in self.run_checks])
        select_row.addWidget(btn_all)
        btn_none = QPushButton(tr("全解除"))
        btn_none.clicked.connect(lambda: [c.setChecked(False) for c in self.run_checks])
        select_row.addWidget(btn_none)
        select_row.addStretch(1)
        run_box.add(select_row)
        layout.addWidget(run_box)

        # V4.7: source selection removed; preview and report use one folder.
        out_box = SectionBox(tr("ZIP保存先"))
        out_row = QHBoxLayout()
        self.out_edit = file_path_line(app_path("Repeatability_ZIP_Output"))
        out_row.addWidget(self.out_edit, 1)
        btn_browse = QPushButton(tr("参照"))
        btn_browse.clicked.connect(self._pick_output)
        out_row.addWidget(btn_browse)
        out_box.add(out_row)
        layout.addWidget(out_box)

        self.manifest_check = QCheckBox(tr("照合結果一覧（manifest.csv）をZIP内に追加"))
        self.manifest_check.setChecked(True)
        layout.addWidget(self.manifest_check)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("選択した回のZIPを作成"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("閉じる"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _pick_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("ZIP保存先を選択"), self.out_edit.text().strip() or os.path.expanduser("~")
        )
        if folder:
            self.out_edit.setText(folder)

    def _on_accept(self) -> None:
        if not self.selected_runs():
            warn(self, "ZIP作成", tr("少なくとも1回を選択してください。"))
            return
        out_dir = self.out_edit.text().strip()
        if not out_dir:
            warn(self, "ZIP作成", tr("ZIP保存先を指定してください。"))
            return
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception as exc:
            warn(self, "ZIP作成", tr("保存先を作成できません。") + f"\n{exc}")
            return
        self.accept()

    # -- 結果の取り出し -----------------------------------------------------
    def selected_runs(self) -> list[int]:
        return [i for i, c in enumerate(self.run_checks) if c.isChecked()]

    def source_kind(self) -> str:
        return "report"

    def output_dir(self) -> str:
        return self.out_edit.text().strip()

    def include_manifest(self) -> bool:
        return self.manifest_check.isChecked()


class ImageSortDialog(QDialog):
    """画像振り分け（OK / NG / GRAY）。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("画像振り分け（OK / NG / GRAY）"))
        self.resize(620, 300)

        layout = QVBoxLayout(self)
        layout.addWidget(hint_label(
            tr("GRAYは人が判断するものとして扱われ、GRAYフォルダに入っている画像はCSVの自動判定（OK/NG）"
               "の対象外になります。") + "\n"
            + tr("GRAYに設定されている行は、その行の全ての回の画像がGRAYフォルダに入ります。") + "\n"
            + tr("GRAYが設定されていない行は、各回のCSV判定（OK/NG）に従って OK / NG フォルダへ仕分けられます。") + "\n"
            + tr("GRAY設定は明細表で切り替えられます（Gray列をダブルクリック、またはGキー）。")
        ))

        self.move_check = QCheckBox(tr("コピーではなく移動する（元の場所には残りません）"))
        layout.addWidget(self.move_check)
        layout.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("実行"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("キャンセル"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def move_files(self) -> bool:
        return self.move_check.isChecked()


class BackupRestoreDialog(QDialog):
    """バックアップフォルダの一覧から選んで復元する。

    原版はフォルダ選択ダイアログを2回出す作りだったが、
    一覧から選ぶ方が分かりやすいので変えてある。
    """

    def __init__(self, backups, parent: QWidget | None = None, backup_root: str = ""):
        super().__init__(parent)
        self.setWindowTitle(tr("保存した作業状態から復元"))
        self.resize(720, 460)
        self._backups = backups

        layout = QVBoxLayout(self)
        if backup_root:
            location = QLabel(tr("バックアップ保存先：") + backup_root)
            location.setWordWrap(True)
            location.setToolTip(backup_root)
            layout.addWidget(location)
        layout.addWidget(hint_label(
            tr("復元すると、CSV・画像フォルダの選択パスと、"
               "反転設定・機種・検査端・目標一致率・GRAY判定状態が置き換わります。")
        ))

        self.list = QListWidget()
        import time as _time

        for mtime, name, folder, _config in backups:
            when = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(mtime)) if mtime else "-"
            item = QListWidgetItem(f"{name}\n    {when}")
            item.setData(Qt.UserRole, folder)
            item.setToolTip(folder)
            self.list.addItem(item)
        if backups:
            self.list.setCurrentRow(0)
        layout.addWidget(self.list, 1)

        if not backups:
            layout.addWidget(hint_label(tr("保存した作業状態がまだありません。")))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("選択した作業状態を復元"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("キャンセル"))
        buttons.button(QDialogButtonBox.Ok).setEnabled(bool(backups))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_folder(self) -> str:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else ""
