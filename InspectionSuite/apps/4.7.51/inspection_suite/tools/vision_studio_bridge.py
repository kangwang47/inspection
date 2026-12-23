# -*- coding: utf-8 -*-
"""Embedded VISION Studio bridge.

VISION Studio stays in the same process and the same InspectionSuite workspace,
so Python / Qt / Pillow / openpyxl / python-pptx are shared by one runtime.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout

from core.toolbase import ToolTab


_STUDIO_STYLE = r'''
QMainWindow,QWidget{font-family:"Yu Gothic UI","Meiryo",sans-serif;font-size:10pt}
QFrame#studioBanner{background-color:#25384D;border-radius:6px}
QLabel#studioBrand{color:white;font-weight:700;font-size:19pt}
QLabel#studioVersion{color:#C5D6E5;font-weight:600}
QLabel#projectBadge{color:#B5E2CF;font-weight:600;padding-right:10px}
QFrame#studioBanner QPushButton{background:#E9F1F8;color:#204260;border-radius:4px}
QFrame#foldedPanel{background-color:#F4F7FA;border:1px solid #D2DFEB;border-radius:5px}
QToolButton{background:#EDF3F9;border:1px solid #D1DFEC;border-radius:4px;padding:7px 10px;font-weight:600}
QTabWidget::pane{border:1px solid #CBD5E1}
QTabBar::tab{padding:7px 15px;min-width:68px;background:#EFF2F7;border:1px solid #CFD9E2}
QTabBar::tab:selected{background:white;border-bottom:2px solid #377BBA;color:#164B7A;font-weight:700}
QPushButton{padding:4px 8px;min-height:22px;border:1px solid #B9C6D3;border-radius:4px;background:#F8FAFC}
QPushButton:hover{background:#EEF5FB;border-color:#8EB6D8}
QPushButton:pressed{background:#DCEAF6;border-color:#6F9FC8;padding-top:5px;padding-bottom:3px}
QPushButton:disabled{background:#EEF1F4;color:#9AA4AE;border-color:#D8DEE4}
QGroupBox{margin-top:11px;border:1px solid #CAD4DE;border-radius:5px;padding-top:7px}
QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 4px}
QTableView,QTableWidget{gridline-color:#DCE3EB}
QSplitter::handle{background:#D2DCE6;width:10px}
'''


class VisionStudioTool(ToolTab):
    TITLE = "機差評価"
    DESCRIPTION = "PLA / PLB の装置間機差評価・画像レビュー・Excel/PPTレポート"

    def build(self):
        # Import only when this ON tab is opened. This keeps InspectionSuite's
        # startup lightweight even though VISION Studio is a large workspace.
        from vision_studio_app.vision_studio import Main

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._studio = Main()
        self._studio.compact_embedded_layout()
        # QMainWindow is also a QWidget. Turning it into a child widget preserves
        # its menu bar / central widget / status bar while removing a second OS
        # window, so it behaves like a browser workspace tab.
        self._studio.setWindowFlags(Qt.Widget)
        self._studio.setParent(self)
        self._studio.setStyleSheet(_STUDIO_STYLE)
        layout.addWidget(self._studio, 1)
        self._studio.show()
        self.set_status("VISION Studio（機差評価）を開きました")

    def on_close(self):
        if getattr(self, "_studio", None) is None:
            return True
        # Main.closeEvent protects unsaved projects and returns False when the
        # user chooses not to discard changes.
        return bool(self._studio.close())
