"""Report controls bound to one experiment instance, never to global selection."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QComboBox, QPushButton, QMessageBox, QDialog
from core.tool_icons import tool_icon

FORMATS = {
    'tools.repeatability': [('Excelレポート', 'export_excel_report')],
    'tools.vision_review.accuracy_up': [('Excelレポート', 'export_image_report')],
    'tools.vision_studio_bridge': [('総合結果 Excel', 'export_results'), ('画像付き Excel', 'export_full'), ('PowerPoint', 'export_ppt')],
}


class ExperimentReportBar(QWidget):
    def __init__(self, tool, module):
        super().__init__(tool)
        self.tool = tool
        self.module = module
        self.setObjectName('experimentReportBar')
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 10, 8)
        row.addWidget(QLabel('評価報告書出力'))
        self.status = QLabel(); self.status.setWordWrap(True); row.addWidget(self.status, 1)
        self.formats = QComboBox(); self.formats.setAccessibleName('この検証のレポート形式')
        for title, method in FORMATS[module]: self.formats.addItem(title, method)
        row.addWidget(self.formats)
        self.export_button = QPushButton('報告書を出力'); self.export_button.setIcon(tool_icon('report'))
        row.addWidget(self.export_button)
        self.export_button.clicked.connect(self.export)
        self.timer = QTimer(self); self.timer.setInterval(750); self.timer.timeout.connect(self.refresh)
        self.timer.start(); self.refresh()

    def ready(self):
        if getattr(self.tool, '_saving', False) or getattr(self.tool, '_report_task', None): return False
        task = getattr(self.tool, '_task', None)
        if task is not None and getattr(task, 'is_running', False): return False
        if self.module == 'tools.repeatability': return bool(getattr(self.tool, 'details', []))
        if self.module == 'tools.vision_review.accuracy_up': return bool(getattr(self.tool, 'samples', []))
        studio = getattr(self.tool, '_studio', None)
        return bool(studio and all(review.engine.samples for review in studio.reviews.values()))

    def refresh(self):
        ready = self.ready()
        self.export_button.setEnabled(ready)
        self.status.setText('この検証の結果を出力します。' if ready else 'データの読み込み・検証を完了してください。')

    def export(self):
        if not self.ready():
            QMessageBox.information(self, '評価報告書出力', 'この検証のデータを先に作成してください。'); return
        target = self.tool._studio if self.module == 'tools.vision_studio_bridge' else self.tool
        getattr(target, self.formats.currentData())()


def install_experiment_reports(tool, module):
    if module not in FORMATS: return None
    bar = ExperimentReportBar(tool, module)
    dialog = QDialog(tool)
    dialog.setWindowTitle('評価報告書出力 — ' + tool.TITLE)
    layout = QHBoxLayout(dialog); layout.addWidget(bar)
    tool._experiment_report_bar = bar
    tool._experiment_report_dialog = dialog
    return bar


def open_experiment_reports(tool):
    studio = getattr(tool, '_studio', None)
    if studio is not None:
        studio.tabs.setCurrentWidget(studio.report_page)
        return
    tool._experiment_report_bar.refresh()
    tool._experiment_report_dialog.show()
    tool._experiment_report_dialog.raise_()
    tool._experiment_report_dialog.activateWindow()
