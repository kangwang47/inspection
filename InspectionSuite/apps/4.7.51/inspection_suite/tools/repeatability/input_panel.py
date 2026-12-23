# -*- coding: utf-8 -*-
"""Docked, non-modal input editor for repeatability (2-5 rounds)."""
import os
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)
from core.responsive_layout import constrain_combo
from core.file_workspace import FilePathRow
from core.widgets import warn
from . import analysis as A


class RepeatabilityInputPanel(QWidget):
    def __init__(self, tool):
        super().__init__(tool)
        self.tool = tool
        self.rows = []
        self.simulation_edits = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 8, 10)
        layout.setSpacing(12)
        title = QLabel('繰返し精度評価｜入力設定')
        title.setWordWrap(True)
        layout.addWidget(title)
        self.run_count = QLabel('')
        layout.addWidget(self.run_count)
        for i in range(5):
            section = QWidget()
            col = QVBoxLayout(section)
            col.setContentsMargins(2, 10, 2, 14)
            col.setSpacing(8)
            col.addWidget(QLabel(f'{i+1}回目'))
            csv = FilePathRow('元CSV', self.config.runs[i].csv,
                pick=lambda idx=i: self.pick_csv(idx),
                changed=lambda value, idx=i: self._set_run(idx, 'csv', value))
            img = FilePathRow('画像フォルダ', self.config.runs[i].image_dir,
                pick=lambda idx=i: self.pick_image(idx),
                changed=lambda value, idx=i: self._set_run(idx, 'image_dir', value))
            simulation = FilePathRow('再シミュレーションCSV', self.config.runs[i].simulation_csv,
                pick=lambda idx=i: self.pick_csv(idx, simulation=True),
                changed=lambda value, idx=i: self._set_run(idx, 'simulation_csv', value))
            self.simulation_edits.append(simulation.edit)
            col.addWidget(csv)
            col.addWidget(simulation)
            col.addWidget(img)
            reversed_check = QCheckBox('20行単位で反転する')
            reversed_check.setChecked(self.config.runs[i].reverse)
            reversed_check.toggled.connect(lambda value, idx=i: self._set_run(idx, 'reverse', value))
            col.addWidget(reversed_check)
            layout.addWidget(section)
            self.rows.append((section, csv.edit, img.edit, reversed_check))
        all_folder = QPushButton('5回分を同一フォルダから設定')
        all_folder.clicked.connect(self.apply_same_image_dir)
        layout.addWidget(all_folder)
        layout.addWidget(QLabel('レポート基本情報'))
        self.machine = QComboBox()
        constrain_combo(self.machine, 14)
        self.machine.setEditable(True)
        self.machine.addItems(self.config.machine_models)
        self.machine.setCurrentText(self.config.machine_model)
        self.machine.currentTextChanged.connect(lambda s: setattr(self.config,'machine_model',s.strip()))
        layout.addWidget(QLabel('機種'))
        layout.addWidget(self.machine)
        self.side = QComboBox()
        self.side.addItems(['A端', 'B端'])
        self.side.setCurrentText(self.config.inspection_side)
        self.side.currentTextChanged.connect(lambda s: setattr(self.config,'inspection_side',s))
        layout.addWidget(QLabel('検査端'))
        layout.addWidget(self.side)
        self.target = self._text_setting(layout,'目標一致率（%）','target_accuracy')
        self.block = self._text_setting(layout,'反転ブロック行数','block_size')
        self.max_rows = self._text_setting(layout,'反転対象の先頭行数','max_rows')
        save = QPushButton('入力設定を保存')
        save.clicked.connect(self.save)
        layout.addWidget(save)
        layout.addStretch(1)
        self.refresh_from_tool()

    @property
    def config(self):
        return self.tool.config

    def _text_setting(self, layout, label, field):
        layout.addWidget(QLabel(label))
        edit = QLineEdit(getattr(self.config,field))
        edit.textChanged.connect(lambda s, name=field: setattr(self.config,name,s.strip()))
        layout.addWidget(edit)
        return edit

    def _set_run(self, idx, key, value):
        setattr(self.config.runs[idx], key, value.strip() if isinstance(value,str) else value)
        if key == 'image_dir':
            self.config.runs[idx].report_image_dir = value.strip()
        self.tool._update_settings_status()

    def pick_csv(self, idx, simulation=False):
        edit = self.simulation_edits[idx] if simulation else self.rows[idx][1]
        path, _ = QFileDialog.getOpenFileName(self,'CSVを選択',edit.text() or os.path.expanduser('~'),'CSV (*.csv);;すべてのファイル (*)')
        if path: edit.setText(path)

    def pick_image(self, idx):
        edit = self.rows[idx][2]
        path = QFileDialog.getExistingDirectory(self,'画像フォルダを選択',edit.text() or os.path.expanduser('~'))
        if path: edit.setText(path)

    def apply_same_image_dir(self):
        path = QFileDialog.getExistingDirectory(self,'全回に同じ画像フォルダを設定')
        if path:
            for _, _, img, _ in self.rows:
                img.setText(path)

    def refresh_from_tool(self):
        config = self.config
        count = config.normalized_run_count()
        for widget, value in ((self.machine, config.machine_model),
                              (self.side, config.inspection_side),
                              (self.target, config.target_accuracy),
                              (self.block, config.block_size),
                              (self.max_rows, config.max_rows)):
            if not widget.hasFocus():
                if isinstance(widget, QComboBox):
                    widget.setCurrentText(value)
                else:
                    widget.setText(value)
        self.run_count.setText(f'現在の回数：{count}回（メイン画面で変更）')
        for i, (section, csv, img, reverse) in enumerate(self.rows):
            section.setVisible(i < count)
            if not csv.hasFocus():csv.setText(self.config.runs[i].csv)
            if not img.hasFocus():img.setText(self.config.runs[i].image_dir)
            if not self.simulation_edits[i].hasFocus():
                self.simulation_edits[i].setText(self.config.runs[i].simulation_csv)
            reverse.setChecked(self.config.runs[i].reverse)

    def save(self):
        try:
            value = float(self.target.text().strip())
            if not 0 <= value <= 100:raise ValueError
            if int(self.block.text()) <= 0 or int(self.max_rows.text()) <= 0:raise ValueError
        except ValueError:
            warn(self,'入力エラー','目標一致率は0〜100、反転行数は正の整数を入力してください。')
            return False
        self.config.sync_report_folders()
        A.save_config(self.config)
        self.tool._update_settings_status()
        return True
