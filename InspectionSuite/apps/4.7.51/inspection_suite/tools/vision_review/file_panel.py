# -*- coding: utf-8 -*-
"""Non-modal input/workflow view for the active manual/accuracy tab."""
import os
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QRadioButton, QVBoxLayout, QWidget)
from core.responsive_layout import constrain_combo, FlowLayout
from core.file_workspace import FilePathRow
from core.file_workspace import join_path_text, split_path_text


class ReviewFilePanel(QWidget):
    def __init__(self, tool):
        super().__init__(tool)
        self.tool = tool
        self._refreshing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)
        label = QLabel(tool.INPUT_BOX_TITLE)
        label.setWordWrap(True)
        layout.addWidget(label)

        self.image_row = FilePathRow('JPG画像フォルダ', pick=self._pick_image,
                                     changed=self._image_changed)
        layout.addWidget(self.image_row)
        self.edits = [self.image_row.edit]
        if tool.SHOW_CSV_SECTION:
            self.csv_row = FilePathRow('確認用CSV（複数は「複数選択」）', pick=self._pick_csv,
                                       changed=self._csv_changed)
            self.csv_row.edit.setProperty("inspectionsuite_multiple_paths", True)
            self.csv_row.setAcceptDrops(True)
            layout.addWidget(self.csv_row)
            self.edits.append(self.csv_row.edit)
            self.csv_count = QLabel('')
            layout.addWidget(self.csv_count)
            self.selected_csv = QComboBox()
            constrain_combo(self.selected_csv, 16)
            self.selected_csv.currentIndexChanged.connect(self._select_csv)
            layout.addWidget(self.selected_csv)
            self.mode = QComboBox()
            constrain_combo(self.mode, 16)
            self.mode.addItems(['タイムスタンプで直接照合', '先頭画像を指定して順番に対応'])
            self.mode.currentIndexChanged.connect(self._mode_changed)
            layout.addWidget(self.mode)
            self.anchor = FilePathRow('先頭画像タイムスタンプ', changed=self._anchor_changed)
            self.anchor.edit.setProperty("inspectionsuite_path", False)
            self.anchor.setAcceptDrops(False)
            layout.addWidget(self.anchor)
            go_anchor = QPushButton('選択中の画像を使う')
            go_anchor.clicked.connect(self._use_anchor)
            layout.addWidget(go_anchor)
        actions = FlowLayout()
        items = [
            ('読み込み', tool.load_data), ('選択状態を保存', tool.save_workspace_state),
            ('選択状態を復元', self._restore), ('目視判定を出力', tool.export_manual),
            ('目視判定を読み込み', tool.import_manual_result),
        ]
        if tool.SHOW_ORDER_CHECK:
            items.append(('CSV/画像順序確認', tool.timestamp_check))
        if tool.SHOW_IMAGE_REPORT:
            items.append(('精度評価Excelレポート', tool.export_image_report))
        if tool.SHOW_CSV_SECTION:
            items.append(('全CSV精度比較', tool.show_csv_accuracy_comparison))
        for i, (title, callback) in enumerate(items):
            button = QPushButton(title)
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        layout.addStretch(1)
        self.refresh_from_tool()

    def _image_changed(self, text):
        if self._refreshing:
            return
        self.tool.image_dir = text.strip()
        self.tool.image_dir_label.setText('画像：' + text.strip())

    def _csv_changed(self, text):
        if self._refreshing:
            return
        values = split_path_text(text)
        self.tool.csv_paths = values
        self.tool.csv_names = [f'{i+1}. {os.path.basename(x)}' for i,x in enumerate(values)]
        self.tool.selected_csv_index = 0
        self.tool._refresh_csv_combo()
        self.tool.csv_path_label.setText('CSV：' + (str(len(values)) + ' 件' if values else '未選択'))
        self.tool.btn_load.setStyleSheet('QPushButton { background:#fff2b3; font-weight:bold; }')

    def _pick_image(self):
        self.tool.choose_image_dir()
        self.refresh_from_tool()

    def _pick_csv(self):
        self.tool.choose_csv()
        self.refresh_from_tool()

    def _restore(self):
        self.tool.restore_workspace_state()
        self.refresh_from_tool()

    def _select_csv(self, index):
        if not self._refreshing and index >= 0:
            self.tool.csv_combo.setCurrentIndex(index)

    def _mode_changed(self, index):
        if not self._refreshing:
            (self.tool.radio_anchor if index == 1 else self.tool.radio_timestamp).setChecked(True)
            self.tool._on_read_mode_changed()
            self.anchor.setVisible(index == 1)

    def _anchor_changed(self, text):
        if not self._refreshing:
            self.tool.anchor_combo.setCurrentText(text)

    def _use_anchor(self):
        self.tool._use_current_as_anchor()
        self.refresh_from_tool()

    def refresh_from_tool(self):
        self._refreshing = True
        try:
            self.image_row.edit.setText(self.tool.image_dir)
            if self.tool.SHOW_CSV_SECTION:
                paths = self.tool.csv_paths
                self.csv_row.edit.setText(join_path_text(paths))
                self.csv_count.setText('CSV ' + str(len(paths)) + ' 件')
                self.selected_csv.clear()
                self.selected_csv.addItems(self.tool.csv_names)
                if self.tool.csv_names:
                    self.selected_csv.setCurrentIndex(min(self.tool.selected_csv_index, len(self.tool.csv_names)-1))
                self.mode.setCurrentIndex(1 if self.tool.radio_anchor.isChecked() else 0)
                self.anchor.edit.setText(self.tool.anchor_combo.currentText())
                self.anchor.setVisible(self.mode.currentIndex() == 1)
        finally:
            self._refreshing = False
