# -*- coding: utf-8 -*-
"""InspectionSuite main shell — Home launcher + browser-like live tool tabs.

V4.6 shell rules
----------------
* Home is a lightweight launcher and is always available.
* Clicking a Home card opens/focuses exactly one live tab for that tool.
* A card shows ON only while its tool tab exists.
* Closing a tab releases that tool instance; clicking the card opens it again.
* Tools stay lazy: nothing heavy is imported until the user opens that tool.
"""

from __future__ import annotations

import sys
import traceback
import json
import subprocess
import os
import threading
import time
import platform
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import __version__  # noqa: E402
from core.startup_log import log_app_event  # noqa: E402

_STARTUP_MONOTONIC = time.monotonic()
_ORIGINAL_EXCEPTOOK = sys.excepthook
log_app_event('process_entry', version=__version__, python=sys.version.split()[0],
              platform=platform.platform(), argv=sys.argv)


def _log_unhandled_exception(exc_type, exc_value, exc_traceback):
    log_app_event('unhandled_exception', exception_type=getattr(exc_type, '__name__', str(exc_type)),
                  message=str(exc_value),
                  traceback=''.join(traceback.format_exception(exc_type, exc_value, exc_traceback)))
    _ORIGINAL_EXCEPTOOK(exc_type, exc_value, exc_traceback)


sys.excepthook = _log_unhandled_exception


if hasattr(threading, 'excepthook'):
    _ORIGINAL_THREAD_EXCEPTOOK = threading.excepthook

    def _log_thread_exception(args):
        log_app_event('thread_exception', thread=args.thread.name if args.thread else None,
                      exception_type=getattr(args.exc_type, '__name__', str(args.exc_type)),
                      message=str(args.exc_value),
                      traceback=''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        _ORIGINAL_THREAD_EXCEPTOOK(args)

    threading.excepthook = _log_thread_exception

log_app_event('qt_import_started')
from PySide6.QtCore import Qt, QSize, QCoreApplication, QProcess, QTimer, QThread, Signal, qVersion  # noqa: E402
from PySide6.QtGui import QFont, QIcon, QKeySequence, QShortcut  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QMenu,
    QMessageBox,
    QSplitter,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QLineEdit,
    QProgressBar,
    QProgressDialog,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitterHandle,
    QStatusBar,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import (  # noqa: E402
    language,
    load_custom_dictionaries,
    register_language_listener,
    tr,
)
from core.settings import JsonStore  # noqa: E402
from core.toolbase import ToolTab  # noqa: E402
from core.file_tree import CommonFileTree, PathDropFilter  # noqa: E402
from core.tool_icons import tool_icon
from tools import TOOL_SPECS, ToolSpec  # noqa: E402

log_app_event('qt_import_completed', elapsed_seconds=round(time.monotonic() - _STARTUP_MONOTONIC, 3))

WINDOW_SETTINGS_FILE = "window_settings.json"


class _BrowserTabBar(QTabBar):
    """Small browser-like behavior: middle click closes a tool tab."""

    middle_close_requested = Signal(int)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MiddleButton:
            index = self.tabAt(event.position().toPoint())
            if index >= 0:
                self.middle_close_requested.emit(index)
                event.accept()
                return
        super().mouseReleaseEvent(event)


class _OtaWorker(QThread):
    completed = Signal(str, bool, str)
    progress = Signal(int, int)

    def __init__(self, action: str, root: Path, parent=None):
        super().__init__(parent)
        self.action = action
        self.root = root

    def run(self):
        runtime = self.root / 'runtime'
        if os.name == 'nt':
            candidates = (runtime / 'python.exe', runtime / 'Scripts/python.exe')
            python = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
        else:
            python = runtime / 'bin/python'
        # Use the verified updater shipped with this application version. The
        # installed root launcher may be older and can turn an OTA timeout into
        # a native startup-error popup before its deployment repair runs.
        bundled_deploy = Path(__file__).resolve().parent / 'maintenance' / 'deploy.py'
        deploy_script = bundled_deploy if bundled_deploy.is_file() else self.root / 'deploy.py'
        command = [str(python), str(deploy_script), '--root', str(self.root), self.action]
        if self.action == 'check-ota':
            command.append('--json')
        try:
            process = subprocess.Popen(command, cwd=self.root, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                                       errors='replace', bufsize=1,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            timer = threading.Timer(1800, process.kill)
            timer.daemon = True
            timer.start()
            lines = []
            try:
                for line in process.stdout:
                    line = line.strip()
                    if line.startswith('OTA_PROGRESS:'):
                        try:
                            done, total = (int(value) for value in line.split(':', 2)[1:])
                            self.progress.emit(done, total)
                        except (TypeError, ValueError):
                            lines.append(line)
                    elif line:
                        lines.append(line)
            finally:
                timer.cancel()
            return_code = process.wait()
            self.completed.emit(self.action, return_code == 0, '\n'.join(lines))
        except Exception as exc:
            self.completed.emit(self.action, False, str(exc))


class _UpdateDialog(QDialog):
    """Branded, in-app OTA prompt and progress/result window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('InspectionSuite ソフトウェア更新')
        self.setWindowIcon(parent.windowIcon() if parent else QIcon())
        self.setMinimumWidth(520)
        self.setModal(False)
        self.setStyleSheet('''
            QDialog { background:#F8FAFC; color:#172033; }
            QLabel#brand { color:#2563EB; font-size:10pt; font-weight:700; }
            QLabel#title { color:#172033; font-size:17pt; font-weight:700; }
            QLabel#message { color:#475569; font-size:10pt; }
            QPlainTextEdit { background:#FFFFFF; border:1px solid #D7E0EA; border-radius:7px; padding:9px; }
            QProgressBar { min-height:14px; border:0; border-radius:7px; background:#E2E8F0; text-align:center; }
            QProgressBar::chunk { border-radius:7px; background:#1673D1; }
            QPushButton { min-width:100px; min-height:34px; padding:0 12px; border:1px solid #CBD5E1; border-radius:6px; background:#FFFFFF; }
            QPushButton#primary { color:white; border:0; background:#1267B1; font-weight:600; }
            QPushButton#primary:hover { background:#0F5797; }
            QPushButton:disabled { color:#94A3B8; background:#E2E8F0; }
        ''')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        brand = QLabel('INSPECTION SUITE')
        brand.setObjectName('brand')
        layout.addWidget(brand)
        self.title = QLabel('ソフトウェア更新')
        self.title.setObjectName('title')
        layout.addWidget(self.title)
        self.message = QLabel('')
        self.message.setObjectName('message')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.progress_detail = QLabel('')
        self.progress_detail.setObjectName('message')
        self.progress_detail.hide()
        layout.addWidget(self.progress_detail)

        self.overview_label = QLabel('更新概要')
        self.overview_label.setObjectName('message')
        self.overview_label.setStyleSheet('font-weight:700;color:#334155;')
        self.overview_label.hide()
        layout.addWidget(self.overview_label)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumBlockCount(300)
        self.details.hide()
        layout.addWidget(self.details)

        self.buttons = QHBoxLayout()
        self.buttons.addStretch(1)
        layout.addLayout(self.buttons)
        self.primary_button = None
        self.secondary_button = None

    def _set_buttons(self, primary_text, primary_accept=True, secondary_text=None):
        # Keep the stretch at the left so actions align with the dialog edge.
        while self.buttons.count() > 1:
            item = self.buttons.takeAt(1)
            if item.widget():
                item.widget().deleteLater()
        self.primary_button = QPushButton(primary_text)
        self.primary_button.setObjectName('primary')
        self.primary_button.clicked.connect(self.accept if primary_accept else self.reject)
        self.secondary_button = None
        if secondary_text:
            self.secondary_button = QPushButton(secondary_text)
            self.secondary_button.clicked.connect(self.reject)
            self.buttons.addWidget(self.secondary_button)
        self.buttons.addWidget(self.primary_button)

    def show_available(self, current_version, new_version, notes=''):
        self.title.setText('新しいバージョンが利用できます')
        self.message.setText(f'バージョン {new_version} に更新できます。現在のバージョン: {current_version}')
        overview = notes.strip() or (
            f'InspectionSuite {new_version} の更新です。アプリの安定性と使いやすさを改善します。'
        )
        self.overview_label.show()
        self.details.setPlainText(overview)
        self.details.setMinimumHeight(110)
        self.details.show()
        self._set_buttons('ダウンロードして更新', True, '後で')

    def show_up_to_date(self, version):
        self.title.setText('最新の状態です')
        self.message.setText(f'InspectionSuite {version} は最新バージョンです。')
        self._set_buttons('閉じる', False)

    def show_installing(self, version):
        self.title.setText('更新をインストールしています')
        self.message.setText(f'InspectionSuite {version} を安全にダウンロードして検証しています。')
        self.progress.setValue(0)
        self.progress.show()
        self.progress_detail.setText('接続しています...')
        self.progress_detail.show()
        self._set_buttons('更新中...', False)
        self.primary_button.setEnabled(False)

    def set_progress(self, done, total):
        if total <= 0:
            return
        percent = max(0, min(100, int(done * 100 / total)))
        self.progress.setValue(percent)
        if done >= total:
            self.message.setText('ダウンロードが完了しました。パッケージを検証してインストールしています。')
            self.progress_detail.setText('検証とインストール中...')
        else:
            self.progress_detail.setText(f'{done / (1024 * 1024):.1f} MB / {total / (1024 * 1024):.1f} MB')

    def show_installed(self, version):
        self.title.setText('更新の準備ができました')
        self.message.setText(f'InspectionSuite {version} をインストールしました。再起動すると新しいバージョンを使用できます。')
        self.progress.hide()
        self.progress_detail.hide()
        self._set_buttons('今すぐ再起動', True, '後で')

    def show_error(self, message):
        self.title.setText('更新を完了できませんでした')
        self.message.setText('現在のバージョンはそのまま利用できます。しばらくしてからもう一度お試しください。')
        self.progress.hide()
        self.progress_detail.hide()
        self.overview_label.hide()
        if message:
            self.details.setPlainText(message)
            self.details.setMinimumHeight(110)
            self.details.show()
        self._set_buttons('閉じる', False)


class _PlaceholderPage(QWidget):
    """Temporary page shown while a lazily loaded tool is being prepared."""

    def __init__(self, title: str, message: str, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setContentsMargins(40, 40, 40, 40)

        heading = QLabel(tr(title))
        heading.setAlignment(Qt.AlignCenter)
        font = QFont()
        font.setPointSize(16)
        font.setBold(True)
        heading.setFont(font)
        heading.setStyleSheet("color:#334155;")
        layout.addWidget(heading)

        body = QLabel(message)
        body.setAlignment(Qt.AlignCenter)
        body.setWordWrap(True)
        body.setMaximumWidth(760)
        body.setStyleSheet("color:#64748B;margin-top:12px;")
        layout.addWidget(body, alignment=Qt.AlignCenter)


class _ToolCard(QPushButton):
    """Home launcher card. The ON state mirrors whether a live tab exists."""

    def __init__(self, spec: ToolSpec, parent: QWidget | None = None, *, title=None, description=None, steps=""):
        super().__init__(parent)
        self.spec = spec
        self.card_title = title or spec.title
        self.card_description = description if description is not None else spec.description
        self.steps = steps
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.glyph = QLabel()
        self.glyph.setPixmap(tool_icon(spec.module).pixmap(64, 64))
        self.glyph.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self.glyph)
        self.heading = QLabel()
        self.heading.setStyleSheet('font-weight:700;font-size:12pt;color:#173F67;background:transparent;')
        self.body = QLabel()
        self.flow = QLabel(steps)
        self.flow.setStyleSheet('color:#64748B;font-size:9pt;background:transparent;')
        for label in (self.heading, self.body, self.flow):
            label.setWordWrap(True)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(label)
        self.flow.hide()
        self.setMinimumWidth(0)
        self._opened = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(164 if steps else 156)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.setProperty("toolOpen", False)
        self.refresh_text()

    def set_opened(self, opened: bool) -> None:
        self._opened = bool(opened)
        self.setProperty("toolOpen", self._opened)
        self.refresh_text()
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def refresh_text(self) -> None:
        state = "   ● ON" if self._opened else ""
        self.heading.setText(f'{tr(self.card_title)}{state}')
        self.body.setText(tr(self.card_description))
        self.setAccessibleName(tr(self.card_title))
        self.setToolTip(tr(self.card_description))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.store = JsonStore(WINDOW_SETTINGS_FILE)
        deploy_root = os.environ.get('INSPECTION_SUITE_DEPLOY_ROOT', '').strip()
        candidate_root = Path(deploy_root).resolve() if deploy_root else None
        self.deployment_root = candidate_root if candidate_root and (candidate_root / 'deploy.py').is_file() else None
        self._ota_worker = None
        self._ota_dialog = None
        self._ota_automatic_check = False
        self._ota_target_version = ''
        self._restart_after_update = False

        # Runtime state is keyed by module name because tab order is user-movable.
        self._instances: dict[QWidget, ToolTab] = {}
        self._open_pages: dict[str, list[QWidget]] = {}
        self._page_specs: dict[QWidget, ToolSpec] = {}
        self._loading: set[QWidget] = set()
        self._last_active: dict[str, QWidget] = {}
        self._home_cards: dict[str, _ToolCard] = {}
        self._section_labels: list[tuple[QLabel, str]] = []

        self.setWindowTitle(f"InspectionSuite  v{__version__}")
        def dimension(key, default, minimum):
            try:
                return max(minimum, min(10000, int(self.store.get(key, default))))
            except (TypeError, ValueError, OverflowError):
                return default
        self.resize(dimension('width', 1400, 640), dimension('height', 950, 480))

        self._path_drop_filter = PathDropFilter(self)
        QApplication.instance().installEventFilter(self._path_drop_filter)
        self._build_ui()
        self._install_shortcuts()
        register_language_listener(self._retranslate_titles)
        self.tabs.setCurrentWidget(self.home_page)
        if self.deployment_root is not None:
            QTimer.singleShot(4000, lambda: self._run_ota('check-ota', automatic=True))

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setMaximumWidth(160)
        self.busy.hide()
        self.status.addPermanentWidget(self.busy)
        self.status.showMessage(tr("準備完了"))

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(5)

        layout.addLayout(self._build_top_bar())

        self.tabs = QTabWidget()
        browser_bar = _BrowserTabBar(self.tabs)
        self.tabs.setTabBar(browser_bar)
        self.tabs.setDocumentMode(True)
        self.tabs.setIconSize(QSize(20, 20))
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabCloseRequested.connect(self._close_tool_tab)
        browser_bar.middle_close_requested.connect(self._close_tool_tab)
        # Multi-instance actions must be available while working in a tool,
        # not just by returning to its Home launcher card.
        browser_bar.setContextMenuPolicy(Qt.CustomContextMenu)
        browser_bar.customContextMenuRequested.connect(self._tab_context_menu)
        self.new_instance_button = QPushButton("＋")
        self.new_instance_button.setToolTip("現在のツールを新しいタブで開く (Ctrl+Shift+N)")
        self.new_instance_button.setFixedSize(34, 28)
        self.new_instance_button.clicked.connect(self._open_current_tool_new_instance)
        self.tabs.setCornerWidget(self.new_instance_button, Qt.TopRightCorner)
        self.tabs.currentChanged.connect(self._update_new_instance_button)
        self.tabs.currentChanged.connect(self._ensure_current_loaded)
        # V4.7.4: one true three-pane splitter, not a nested 2+2 splitter.
        # Every divider can be dragged continuously; hidden settings become a
        # genuine two-pane tree/workspace layout without duplicating tool state.
        self.workflow_hint = QLabel()
        self.workflow_hint.setWordWrap(True)
        self.workflow_hint.setStyleSheet('background:#EEF6FD;color:#173F67;padding:10px;border-radius:6px;')
        self.workflow_hint.hide()
        layout.addWidget(self.workflow_hint)
        self.workspace_splitter = QSplitter(Qt.Horizontal)
        self.workspace_splitter.setOpaqueResize(True)
        self.workspace_splitter.setHandleWidth(10)  # easy to grab without mis-dragging
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.setStyleSheet("""
            QSplitter::handle:horizontal {
                background: #D8E2EC;
                border-left: 2px solid #F4F7FA;
                border-right: 2px solid #F4F7FA;
            }
            QSplitter::handle:horizontal:hover { background: #86B5DE; }
        """)
        self.file_tree = CommonFileTree(str(self.store.get("file_tree_root", "")), defer_root=True)
        self.file_tree.setMinimumWidth(150)
        self.file_tree.setMaximumWidth(340)
        self.file_tree.root_changed.connect(self._on_tree_root_changed)
        self.workspace_splitter.addWidget(self.file_tree)

        self.settings_scroll = QScrollArea()
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setMinimumWidth(200)
        self.settings_scroll.setMaximumWidth(380)
        # The file settings pane is a vertical form.  Keep its viewport tied
        # to the splitter width so long labels/paths never create a second,
        # horizontal page that users have to pan across.
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.settings_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.settings_scroll.setFrameShape(QFrame.NoFrame)
        self.settings_scroll.setStyleSheet("""
            QLineEdit { min-height: 32px; padding: 4px 8px; }
            QLineEdit:focus { border: 1px solid #559ACD; }
        """)
        self.settings_host = QWidget()
        self.settings_layout = QVBoxLayout(self.settings_host)
        self.settings_layout.setContentsMargins(10, 10, 10, 10)
        self.settings_layout.setSpacing(10)
        self.path_nav_title = QLabel('入力設定')
        self.settings_layout.addWidget(self.path_nav_title)
        self.settings_scroll.setWidget(self.settings_host)
        self.workspace_splitter.addWidget(self.settings_scroll)
        self.workspace_splitter.addWidget(self.tabs)
        self.tabs.setMinimumWidth(500)
        self.workspace_splitter.setStretchFactor(0, 1)
        self.workspace_splitter.setStretchFactor(1, 1)
        self.workspace_splitter.setStretchFactor(2, 2)
        self._active_settings_tool = None
        self._active_settings_widget = None

        # Old V4.7.2 settings are migrated, then kept independently for 2/3 panes.
        saved_three = self.store.get('file_three_ratios', None)
        saved_two = self.store.get('file_two_ratios', None)
        self._three_ratios = self._valid_ratios(saved_three, [.24, .26, .50])
        self._two_ratios = self._valid_ratios(saved_two, [.28, .72])
        self._default_three_ratios = list(self._three_ratios)
        self._default_two_ratios = list(self._two_ratios)
        stored_by_tool = self.store.get('file_workspace_ratios_by_tool', {})
        self._persistent_workspace_ratios = {}
        if isinstance(stored_by_tool, dict):
            for module, values in stored_by_tool.items():
                if not isinstance(values, dict):
                    continue
                ratios = {}
                if 'two' in values:
                    ratios['two'] = self._valid_ratios(values['two'], self._default_two_ratios)
                if 'three' in values:
                    ratios['three'] = self._valid_ratios(values['three'], self._default_three_ratios)
                if ratios:
                    self._persistent_workspace_ratios[str(module)] = ratios
        self._applying_split_sizes = False
        self._pane_ratios_by_page = {}
        self._split_ratio_page = None
        self._auto_file_tree_change = False
        self._file_tree_input_modules = {
            "tools.repeatability", "tools.csv_editor", "tools.vision_review.manual",
            "tools.vision_review.accuracy_up", "tools.image_crop", "tools.jpeg_rename",
            "tools.tool_metric", "tools.pallet_tracker", "tools.channel_difference",
            "tools.image_measurement",
        }
        self.workspace_splitter.splitterMoved.connect(self._remember_workspace_split)
        self.file_tree.hide()  # main workspace gets 100% until file manager opens
        self.settings_scroll.hide()
        layout.addWidget(self.workspace_splitter, 1)
        self.tabs.currentChanged.connect(self._on_active_tab_changed)

        self.home_page = self._make_home_page()
        self.tabs.addTab(self.home_page, "⌂ " + tr("ホーム"))
        self._protect_home_tab()
        self._update_new_instance_button(self.tabs.currentIndex())

        self.setCentralWidget(central)
        self._apply_shell_style()

    def _build_top_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setContentsMargins(4, 0, 4, 0)
        bar.setSpacing(8)

        self.title_label = QLabel("InspectionSuite")
        font = QFont()
        font.setPointSize(12)
        font.setBold(True)
        self.title_label.setFont(font)
        self.title_label.setStyleSheet("color:#1E293B;")
        bar.addWidget(self.title_label)
        self.tree_toggle = QPushButton('ファイル管理 ▶')
        self.tree_toggle.setCheckable(True)
        self.tree_toggle.setChecked(False)
        self.tree_toggle.toggled.connect(self._toggle_file_workspace)
        bar.addWidget(self.tree_toggle)
        self.report_action = QPushButton('評価報告書')
        self.report_action.setIcon(tool_icon('report'))
        self.report_action.hide()
        self.report_action.clicked.connect(self._open_current_report)
        bar.addWidget(self.report_action)
        self.update_button = QPushButton('ソフトウェア更新')
        self.update_button.setToolTip('オンラインで安定版の更新を確認してインストールします')
        self.update_button.setVisible(self.deployment_root is not None)
        self.update_button.clicked.connect(lambda: self._run_ota('check-ota'))
        bar.addWidget(self.update_button)

        self.shell_hint = QLabel(tr("ホームからツールを開くと、上部にONタブとして保持されます。"))
        self.shell_hint.setStyleSheet("color:#64748B;")
        bar.addWidget(self.shell_hint)
        bar.addStretch(1)

        # This release ships one Japanese interface. Older saved locale values
        # are ignored and normalized when the window settings are next saved.
        self.store.set("language", "ja")
        return bar

    def _run_ota(self, action, automatic=False):
        if self.deployment_root is None or self._ota_worker is not None:
            return
        self._ota_automatic_check = automatic
        self.update_button.setEnabled(False)
        self.status.showMessage('オンライン更新を確認しています...' if action == 'check-ota'
                                else '更新をダウンロードしてインストールしています...')
        worker = _OtaWorker(action, self.deployment_root, self)
        worker.completed.connect(self._on_ota_completed)
        worker.progress.connect(self._on_ota_progress)
        worker.finished.connect(lambda: self._clear_ota_worker(worker))
        self._ota_worker = worker
        if action == 'install-ota':
            self._ota_dialog = _UpdateDialog(self)
            self._ota_dialog.setWindowModality(Qt.WindowModal)
            self._ota_dialog.show_installing(self._ota_target_version or '新しいバージョン')
            self._ota_dialog.show()
        worker.start()

    def _on_ota_progress(self, done, total):
        if self._ota_dialog is not None:
            self._ota_dialog.set_progress(done, total)
        if total > 0:
            percent = max(0, min(100, int(done * 100 / total)))
            self.status.showMessage(f'ソフトウェアを更新しています... {percent}%')

    def _clear_ota_worker(self, worker):
        if self._ota_worker is worker:
            self._ota_worker = None
            self.update_button.setEnabled(True)

    def _on_ota_completed(self, action, succeeded, output):
        worker = self._ota_worker
        if worker is not None:
            self._clear_ota_worker(worker)
        self.status.showMessage('準備完了')
        if not succeeded:
            if self._ota_automatic_check:
                self.status.showMessage('オンライン更新を確認できませんでした。', 8000)
            else:
                dialog = self._ota_dialog or _UpdateDialog(self)
                dialog.show_error(output or '更新処理に失敗しました。')
                dialog.exec()
            self._ota_dialog = None
            self._ota_automatic_check = False
            return
        try:
            result = json.loads(output)
        except (TypeError, ValueError):
            dialog = self._ota_dialog or _UpdateDialog(self)
            dialog.show_error('更新サーバーから読み取れない応答が返されました。')
            dialog.exec()
            self._ota_dialog = None
            self._ota_automatic_check = False
            return
        if action == 'check-ota':
            automatic = self._ota_automatic_check
            self._ota_automatic_check = False
            if result.get('status') == 'up_to_date':
                if not automatic:
                    dialog = _UpdateDialog(self)
                    dialog.show_up_to_date(result.get('current_version', __version__))
                    dialog.exec()
                return
            if result.get('status') != 'update_available':
                dialog = _UpdateDialog(self)
                dialog.show_error('更新情報を確認できませんでした。')
                dialog.exec()
                return
            self._ota_target_version = result['version']
            dialog = _UpdateDialog(self)
            dialog.show_available(result.get('current_version') or __version__,
                                  result['version'], result.get('release_notes', '').strip())
            if dialog.exec() == QDialog.Accepted:
                self._run_ota('install-ota')
            return
        if result.get('status') != 'installed':
            dialog = self._ota_dialog or _UpdateDialog(self)
            dialog.show_error('更新は適用されませんでした。')
            dialog.exec()
            self._ota_dialog = None
            return
        dialog = self._ota_dialog or _UpdateDialog(self)
        dialog.show_installed(result['version'])
        if dialog.exec() == QDialog.Accepted:
            self._restart_after_update = True
            if not self.close():
                self._restart_after_update = False
        self._ota_dialog = None

    def _make_home_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(28, 24, 28, 32)
        root.setSpacing(18)

        self.home_heading = QLabel(tr("検証ワークスペース"))
        f = QFont()
        f.setPointSize(21)
        f.setBold(True)
        self.home_heading.setFont(f)
        self.home_heading.setStyleSheet("color:#0F172A;")
        root.addWidget(self.home_heading)

        self.home_message = QLabel(
            tr("検証を選択して開始")
        )
        self.home_message.setWordWrap(True)
        self.home_message.setStyleSheet("color:#64748B;font-size:10.5pt;margin-bottom:4px;")
        root.addWidget(self.home_message)

        experiments = [
            ('tools.vision_studio_bridge', '機差評価', '装置間を比較', 'main'),
            ('tools.repeatability', '繰返し性評価', '同一装置を比較', 'main'),
            ('tools.vision_review.accuracy_up', '精度UP', '見逃し・過検出を確認', 'main'),
        ]
        self._home_grid_sections = []
        primary_modules = {item[0] for item in experiments}
        primary = QGridLayout()
        primary.setSpacing(12)
        cards = []
        for module, title, description, steps in experiments:
            spec = next(spec for spec in TOOL_SPECS if spec.module == module)
            card = _ToolCard(spec, title=title, description=description, steps=steps)
            card.setObjectName('experimentCard')
            card.clicked.connect(lambda _checked=False, s=spec: self._open_tool(s))
            card.setContextMenuPolicy(Qt.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda pos, c=card, s=spec: self._tool_context_menu(c, s, pos))
            self._home_cards[module] = card
            cards.append(card)
        root.addLayout(primary)
        self._home_grid_sections.append((primary, cards, 0))

        note = QLabel('データは各検証画面で選択します。')
        note.setWordWrap(True)
        note.setStyleSheet('color:#64748B;')
        root.addWidget(note)
        self.auxiliary_toggle = QPushButton('補助ツールを表示 ▾')
        self.auxiliary_toggle.setCheckable(True)
        self.auxiliary_toggle.setToolTip('目視分類、CSV編集・結合、画像変換などを開きます')
        root.addWidget(self.auxiliary_toggle, alignment=Qt.AlignLeft)
        self.auxiliary_panel = QWidget()
        aux_layout = QVBoxLayout(self.auxiliary_panel)
        aux_layout.setContentsMargins(0, 0, 0, 0)
        aux_note = QLabel('データ準備・目視分類・個別分析に必要なときに使用します。')
        aux_note.setWordWrap(True)
        aux_layout.addWidget(aux_note)
        grid = QGridLayout()
        grid.setSpacing(12)
        cards = []
        for spec in TOOL_SPECS:
            if spec.module in primary_modules:
                continue
            card = _ToolCard(spec)
            card.clicked.connect(lambda _checked=False, s=spec: self._open_tool(s))
            card.setContextMenuPolicy(Qt.CustomContextMenu)
            card.customContextMenuRequested.connect(lambda pos, c=card, s=spec: self._tool_context_menu(c, s, pos))
            self._home_cards[spec.module] = card
            cards.append(card)
        aux_layout.addLayout(grid)
        self._home_grid_sections.append((grid, cards, 0))
        self.auxiliary_panel.hide()
        self.auxiliary_toggle.toggled.connect(self.auxiliary_panel.setVisible)
        self.auxiliary_toggle.toggled.connect(lambda opened: self.auxiliary_toggle.setText('補助ツールを閉じる ▴' if opened else '補助ツールを表示 ▾'))
        root.addWidget(self.auxiliary_panel)
        root.addStretch(1)
        scroll.setWidget(content)
        QTimer.singleShot(0, self._relayout_home_cards)
        return page

    def _relayout_home_cards(self):
        """Use fewer launcher columns when the visible workspace is narrow."""
        if not hasattr(self, "_home_grid_sections"):
            return
        width = self.home_page.width() if hasattr(self, "home_page") else self.width()
        columns = 1 if width < 700 else 2 if width < 1100 else 3
        updated = []
        for grid, cards, previous in self._home_grid_sections:
            if columns != previous:
                while grid.count():
                    grid.takeAt(0)
                for index, card in enumerate(cards):
                    grid.addWidget(card, index // columns, index % columns)
                for column in range(max(previous, columns)):
                    grid.setColumnStretch(column, 1 if column < columns else 0)
            updated.append((grid, cards, columns))
        self._home_grid_sections = updated

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._relayout_home_cards()

    def _apply_shell_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background:#F6F8FB; }
            QTabWidget::pane {
                border:1px solid #D9E1EA;
                background:#FFFFFF;
                border-radius:0 7px 7px 7px;
            }
            QTabBar::tab {
                background:#E9EEF4;
                color:#526174;
                border:1px solid #D6DEE8;
                border-bottom:none;
                padding:8px 14px;
                margin-right:2px;
                min-width:110px;
                max-width:250px;
                border-top-left-radius:7px;
                border-top-right-radius:7px;
            }
            QTabBar::tab:hover { background:#F2F5F8; color:#27364A; }
            QTabBar::tab:selected {
                background:#FFFFFF;
                color:#173B63;
                font-weight:700;
                border-color:#C8D5E2;
            }
            QTabBar::close-button { subcontrol-position:right; }
            QPushButton[toolOpen="false"] {
                text-align:left;
                padding:13px 15px;
                background:#FFFFFF;
                color:#334155;
                border:1px solid #D9E2EC;
                border-radius:9px;
                font-size:10.5pt;
            }
            QPushButton[toolOpen="false"]:hover {
                background:#F8FBFE;
                border-color:#9DB9D4;
            }
            QPushButton[toolOpen="true"] {
                text-align:left;
                padding:13px 15px;
                background:#EEF6FD;
                color:#173F67;
                border:1px solid #7FAED4;
                border-radius:9px;
                font-weight:600;
                font-size:10.5pt;
            }
            QPushButton[toolOpen="true"]:hover { background:#E7F2FB; }
            QComboBox { min-height:24px; }
            """
        )

    def _protect_home_tab(self) -> None:
        index = self.tabs.indexOf(self.home_page)
        if index < 0:
            return
        bar = self.tabs.tabBar()
        bar.setTabButton(index, QTabBar.ButtonPosition.LeftSide, None)
        bar.setTabButton(index, QTabBar.ButtonPosition.RightSide, None)
        bar.setTabToolTip(index, tr("ホーム"))

    def _install_shortcuts(self) -> None:
        self._close_shortcut = QShortcut(QKeySequence("Ctrl+W"), self)
        self._close_shortcut.activated.connect(self._close_current_tab)
        self._home_shortcut = QShortcut(QKeySequence("Ctrl+Home"), self)
        self._home_shortcut.activated.connect(lambda: self.tabs.setCurrentWidget(self.home_page))
        self._new_instance_shortcut = QShortcut(QKeySequence("Ctrl+Shift+N"), self)
        self._new_instance_shortcut.activated.connect(self._open_current_tool_new_instance)

    # ------------------------------------------------------------- open/close
    def _update_new_instance_button(self, index):
        page = self.tabs.widget(index) if index >= 0 else None
        self.new_instance_button.setEnabled(page in self._page_specs)

    def _open_current_tool_new_instance(self):
        page = self.tabs.currentWidget()
        spec = self._page_specs.get(page)
        if spec is not None:
            self._open_tool(spec, new_instance=True)

    def _tab_context_menu(self, pos):
        bar = self.tabs.tabBar()
        index = bar.tabAt(pos)
        if index < 0:
            return
        page = self.tabs.widget(index)
        spec = self._page_specs.get(page)
        if spec is None:
            return
        menu = QMenu(self)
        new_tab = menu.addAction("新しいタブで開く")
        chosen = menu.exec(bar.mapToGlobal(pos))
        if chosen == new_tab:
            self._open_tool(spec, new_instance=True)

    def _tool_context_menu(self, card, spec, pos):
        menu = QMenu(self)
        action = menu.addAction("新しいタブで開く")
        if menu.exec(card.mapToGlobal(pos)) == action:
            self._open_tool(spec, new_instance=True)

    def _on_tree_root_changed(self, path):
        self.store.set("file_tree_root", path)
        self.store.save()

    def _release_settings_panel(self):
        widget = self._active_settings_widget
        tool = self._active_settings_tool
        self._active_settings_widget = None
        self._active_settings_tool = None
        if widget is not None:
            self.settings_layout.removeWidget(widget)
            widget.hide()
            # Tool is still the owner; never accidentally destroy its UI when switching tabs.
            if tool is not None:
                widget.setParent(tool)

    @staticmethod
    def _valid_ratios(value, fallback):
        """Ignore malformed/stale settings without losing the current layout."""
        try:
            values = [float(x) for x in value]
            if len(values) != len(fallback) or min(values) <= 0:
                raise ValueError
            total = sum(values)
            if total <= 0:
                raise ValueError
            return [x / total for x in values]
        except (TypeError, ValueError, OverflowError):
            return list(fallback)

    def _remember_workspace_split(self, _pos, _index):
        if self._applying_split_sizes or not self.tree_toggle.isChecked():
            return
        sizes = self.workspace_splitter.sizes()
        if self.settings_scroll.isVisible():
            # A collapsed pane must not destroy the last non-zero ratios.
            if len(sizes) == 3 and min(sizes) > 0:
                total = sum(sizes)
                self._three_ratios = [x / total for x in sizes]
                if self._split_ratio_page is not None:
                    previous = self._pane_ratios_by_page.get(self._split_ratio_page, {})
                    previous['three'] = list(self._three_ratios)
                    self._pane_ratios_by_page[self._split_ratio_page] = previous
                    key = self._workspace_ratio_key(self._split_ratio_page)
                    self._persistent_workspace_ratios.setdefault(key, {})['three'] = list(self._three_ratios)
        elif len(sizes) == 3 and sizes[0] > 0 and sizes[2] > 0:
            total = sizes[0] + sizes[2]
            self._two_ratios = [sizes[0] / total, sizes[2] / total]
            if self._split_ratio_page is not None:
                previous = self._pane_ratios_by_page.get(self._split_ratio_page, {})
                previous['two'] = list(self._two_ratios)
                self._pane_ratios_by_page[self._split_ratio_page] = previous
                key = self._workspace_ratio_key(self._split_ratio_page)
                self._persistent_workspace_ratios.setdefault(key, {})['two'] = list(self._two_ratios)

    def _workspace_ratio_key(self, page):
        spec = self._page_specs.get(page)
        return spec.module if spec is not None else '__home__'

    def _apply_workspace_sizes(self):
        if not self.tree_toggle.isChecked():
            return
        self._applying_split_sizes = True
        try:
            # QSplitter handles have their own width; setSizes operates on
            # content sizes. No fixed proportions after the initial restore.
            width = max(300, self.workspace_splitter.width())
            if self.settings_scroll.isVisible():
                ratios = self._three_ratios
                self.workspace_splitter.setSizes([round(width * r) for r in ratios])
            else:
                ratios = self._two_ratios
                self.workspace_splitter.setSizes([round(width * ratios[0]), 0,
                                                  round(width * ratios[1])])
        finally:
            self._applying_split_sizes = False

    def _refresh_file_workspace(self):
        if self.tree_toggle.isChecked():
            self._remember_workspace_split(0, 0)
        self._release_settings_panel()
        if not self.tree_toggle.isChecked():
            return
        page = self.tabs.currentWidget()
        # Every live tab has independent remembered widths. Tool switching
        # changes the active ratio, but never copies paths or splitter state.
        key = self._workspace_ratio_key(page)
        saved = self._pane_ratios_by_page.get(page, self._persistent_workspace_ratios.get(key, {}))
        self._three_ratios = list(saved.get('three', self._default_three_ratios))
        self._two_ratios = list(saved.get('two', self._default_two_ratios))
        self._split_ratio_page = page
        widget = None
        if page is not None:
            factory = getattr(page, 'file_settings_widget', None)
            if callable(factory):
                widget = factory()
        if widget is None:
            # Cleaner, CSV結合, 機差評価, CSV Editor: only tree + main view.
            self.settings_scroll.hide()
        else:
            self._active_settings_tool = page
            self._active_settings_widget = widget
            self.settings_layout.addWidget(widget)
            self.settings_scroll.show()
            refresh = getattr(widget, 'refresh_from_tool', None)
            if callable(refresh):
                refresh()
            widget.show()
        self._apply_workspace_sizes()
        QTimer.singleShot(0, self._apply_workspace_sizes)

    def _toggle_file_workspace(self, visible):
        if not self._auto_file_tree_change:
            self._auto_file_tree_page = None
        if visible:
            self.file_tree.show()
            self._refresh_file_workspace()
        else:
            self._remember_workspace_split(0, 0)
            self._release_settings_panel()
            self.settings_scroll.hide()
            self.file_tree.hide()
            self._applying_split_sizes = True
            try:
                self.workspace_splitter.setSizes([0, 0, max(300, self.workspace_splitter.width())])
            finally:
                self._applying_split_sizes = False
        self.tree_toggle.setText('ファイル管理 ◀' if visible else 'ファイル管理 ▶')

    def show_file_manager(self):
        if not self.tree_toggle.isChecked():
            self.tree_toggle.setChecked(True)
        else:
            self._refresh_file_workspace()

    def _on_active_tab_changed(self, index):
        page = self.tabs.widget(index) if index >= 0 else None
        spec = self._page_specs.get(page)
        if spec is not None:
            self._last_active[spec.module] = page
        flows = {
            'tools.vision_studio_bridge': '装置間差の検証：データ選択 → 装置・条件設定 → 差の評価 → レポート',
            'tools.repeatability': '単一装置の繰返し性評価：各回のCSV選択 → 比較条件設定 → 再現性の確認 → 出力',
            'tools.vision_review.accuracy_up': '装置と目視検査の比較：CSV・画像選択 → 目視判定 → 結果の比較 → 出力',
        }
        guidance = flows.get(spec.module, '') if spec else ''
        self.workflow_hint.setText(guidance)
        self.workflow_hint.hide()
        self.report_action.setVisible(bool(spec and spec.module in (
            'tools.vision_studio_bridge', 'tools.repeatability', 'tools.vision_review.accuracy_up')))
        was_visible = self.tree_toggle.isChecked()
        auto_visible = bool(spec and spec.module in self._file_tree_input_modules
                            and not getattr(page, '_file_workspace_ready', False))
        self._set_file_tree_automatically(auto_visible, page)
        if was_visible and self.tree_toggle.isChecked():
            self._refresh_file_workspace()
        # Background tools may finish their own tasks; avoid forcing a pause.

    def _open_current_report(self):
        page = self.tabs.currentWidget()
        if page in self._instances and hasattr(page, '_experiment_report_bar'):
            from core.experiment_reports import open_experiment_reports
            open_experiment_reports(page)

    def _set_file_tree_automatically(self, visible, page=None):
        self._auto_file_tree_page = page if visible else None
        if self.tree_toggle.isChecked() == bool(visible):
            return
        self._auto_file_tree_change = True
        try:
            self.tree_toggle.setChecked(bool(visible))
        finally:
            self._auto_file_tree_change = False

    def _on_tool_file_workspace_ready(self, tool):
        if self.tabs.currentWidget() is tool and self._auto_file_tree_page is tool:
            self._set_file_tree_automatically(False, tool)

    def _tab_label(self, spec, page):
        pages = self._open_pages.get(spec.module, [])
        try:
            ordinal = pages.index(page) + 1
        except ValueError:
            ordinal = 1
        return f"{tr(spec.title)}  #{ordinal}" if len(pages) > 1 else tr(spec.title)

    def _update_module_tabs(self, module):
        pages = self._open_pages.get(module, [])
        for page in pages:
            idx = self.tabs.indexOf(page)
            if idx >= 0:
                spec = self._page_specs.get(page)
                if spec:
                    self.tabs.setTabText(idx, self._tab_label(spec, page))
        self._set_card_open(module, bool(pages))

    def _open_tool(self, spec: ToolSpec, new_instance: bool = False) -> None:
        pages = self._open_pages.get(spec.module, [])
        if pages and not new_instance:
            existing = self._last_active.get(spec.module)
            if existing not in pages:
                existing = pages[-1]
            self.tabs.setCurrentWidget(existing)
            return
        message = tr("このツールは選択された時点で読み込みます。") if spec.ready else (
            tr("このツールは現在利用できません。") + (f"\n\n{spec.note}" if spec.note else "")
        )
        page = _PlaceholderPage(spec.title, message)
        self._open_pages.setdefault(spec.module, []).append(page)
        self._page_specs[page] = spec
        self.tabs.addTab(page, tool_icon(spec.module), tr(spec.title))
        index = self.tabs.indexOf(page)
        self.tabs.setTabToolTip(index, tr(spec.description) if spec.description else tr(spec.title))
        self._last_active[spec.module] = page
        self._update_module_tabs(spec.module)
        self._protect_home_tab()
        self.tabs.setCurrentWidget(page)

    def _replace_page(self, old_page, replacement, spec):
        index = self.tabs.indexOf(old_page)
        if index < 0:
            replacement.deleteLater()
            return False
        self.tabs.blockSignals(True)
        try:
            self.tabs.removeTab(index)
            self.tabs.insertTab(index, replacement, tool_icon(spec.module), tr(spec.title))
        finally:
            self.tabs.blockSignals(False)
        self._page_specs.pop(old_page, None)
        self._page_specs[replacement] = spec
        if old_page is self._auto_file_tree_page:
            self._auto_file_tree_page = replacement
        pages = self._open_pages.get(spec.module, [])
        if old_page in pages:
            pages[pages.index(old_page)] = replacement
        if self._last_active.get(spec.module) is old_page:
            self._last_active[spec.module] = replacement
        old_page.deleteLater()
        self.tabs.setTabToolTip(index, tr(spec.description) if spec.description else tr(spec.title))
        self._update_module_tabs(spec.module)
        self.tabs.setCurrentWidget(replacement)
        self._protect_home_tab()
        if self.tree_toggle.isChecked():
            self._refresh_file_workspace()
        auto_visible = spec.module in self._file_tree_input_modules and not getattr(
            replacement, '_file_workspace_ready', False)
        self._set_file_tree_automatically(auto_visible, replacement)
        return True

    def _ensure_current_loaded(self, index: int) -> None:
        if index < 0:
            return
        page = self.tabs.widget(index)
        if page is None or page is self.home_page:
            self.status.showMessage(tr("準備完了"))
            return
        spec = self._page_specs.get(page)
        if spec is None:
            return
        if page in self._instances or page in self._loading or not spec.ready:
            return
        if not isinstance(page, _PlaceholderPage) or page.property("loadFailed"):
            return
        self._loading.add(page)
        self.busy.show()
        self.status.showMessage(tr("読み込み中...") + f"  {tr(spec.title)}")
        loading = QProgressDialog(self)
        loading.setWindowTitle(tr("ツールを読み込み中"))
        loading.setLabelText(tr("準備中...") + f"\n{tr(spec.title)}")
        loading.setRange(0, 100)
        loading.setValue(5)
        loading.setCancelButton(None)
        loading.setWindowModality(Qt.WindowModal)
        loading.setMinimumDuration(0)
        loading.setAutoClose(False)
        loading.show()
        QCoreApplication.processEvents()
        try:
            loading.setValue(25)
            tool_class = spec.load()
            loading.setValue(60)
            tool: ToolTab = tool_class()
            from core.experiment_reports import install_experiment_reports
            install_experiment_reports(tool, spec.module)
            tool.file_workspace_ready.connect(lambda t=tool: self._on_tool_file_workspace_ready(t))
            prepare = getattr(tool, 'prepare_file_shell', None)
            if callable(prepare):
                prepare()
            tool.status_changed.connect(self.status.showMessage)
            loading.setValue(90)
            if self._replace_page(page, tool, spec):
                self._instances[tool] = tool
            self.status.showMessage(tr("準備完了"))
        except Exception as exc:
            detail = traceback.format_exc()
            error_page = _PlaceholderPage(
                spec.title,
                tr("読み込みに失敗しました。タブを閉じてホームから再度開くと再試行できます。")
                + f"\n\n{exc}\n\n{detail}",
            )
            error_page.setProperty("loadFailed", True)
            self._replace_page(page, error_page, spec)
            self.status.showMessage(tr("読み込みに失敗しました。"))
        finally:
            self._loading.discard(page)
            self.busy.hide()
            loading.setValue(100)
            loading.close()

    def _close_tool_tab(self, index: int) -> None:
        page = self.tabs.widget(index)
        if page is None or page is self.home_page:
            return
        spec = self._page_specs.get(page)
        if spec is None or page in self._loading:
            return
        tool = self._instances.get(page)
        if tool is not None:
            try:
                if not tool.on_close():
                    return
                tool._closing = True
            except Exception as exc:
                QMessageBox.warning(self, "終了確認", str(exc))
                return
        if tool is not None and self._active_settings_tool is tool:
            self._release_settings_panel()
        if tool is not None:
            dispose = getattr(tool, "on_dispose", None)
            if callable(dispose):
                dispose()
        self._instances.pop(page, None)
        self._pane_ratios_by_page.pop(page, None)
        if self._split_ratio_page is page:
            self._split_ratio_page = None
        pages = self._open_pages.get(spec.module, [])
        if page in pages:
            pages.remove(page)
        if not pages:
            self._open_pages.pop(spec.module, None)
        self._page_specs.pop(page, None)
        self.tabs.removeTab(index)
        page.deleteLater()
        if self._last_active.get(spec.module) is page:
            self._last_active.pop(spec.module, None)
        self._update_module_tabs(spec.module)
        self._protect_home_tab()
        self.status.showMessage(tr("準備完了"))

    def _close_current_tab(self) -> None:
        index = self.tabs.currentIndex()
        if index >= 0:
            self._close_tool_tab(index)

    def _set_card_open(self, module: str, opened: bool) -> None:
        card = self._home_cards.get(module)
        if card is not None:
            card.set_opened(opened)

    def _retranslate_titles(self) -> None:
        home_index = self.tabs.indexOf(self.home_page)
        if home_index >= 0:
            self.tabs.setTabText(home_index, "⌂ " + tr("ホーム"))

        for page, spec in list(self._page_specs.items()):
            index = self.tabs.indexOf(page)
            if index >= 0:
                self.tabs.setTabText(index, self._tab_label(spec, page))
                self.tabs.setTabToolTip(index, tr(spec.description) if spec.description else tr(spec.title))

        for card in self._home_cards.values():
            card.refresh_text()
        for label, source in self._section_labels:
            label.setText(tr(source))

        self.shell_hint.setText(tr("ホームからツールを開くと、上部にONタブとして保持されます。"))
        self.home_heading.setText(tr("検証ワークスペース"))
        self.home_message.setText(
            tr("検証を選択して開始")
        )
        self._protect_home_tab()
        self.status.showMessage(tr("準備完了"))

    # ---------------------------------------------------------------- close
    def closeEvent(self, event):  # noqa: N802
        if self._ota_worker is not None and self._ota_worker.isRunning():
            QMessageBox.information(self, 'オンライン更新', '更新処理が完了してからアプリを終了してください。')
            event.ignore()
            return
        # Ask every live tool before the shell exits. This also lets embedded
        # Studio tools protect unsaved work.
        for tool in list(self._instances.values()):
            try:
                if not tool.on_close():
                    event.ignore()
                    return
                tool._closing = True
            except Exception:
                pass

        for tool in list(self._instances.values()):
            dispose = getattr(tool, "on_dispose", None)
            if callable(dispose):
                dispose()
        try:
            from core.worker import cancel_all_tasks, wait_for_global_tasks
            cancel_all_tasks()
            wait_for_global_tasks(1200)
        except Exception:
            pass

        self._release_settings_panel()
        self.store.update({
            "width": self.width(),
            "height": self.height(),
            "language": language(),
            "file_tree_root": self.file_tree.root_edit.text(),
            "file_three_ratios": self._three_ratios,
            "file_two_ratios": self._two_ratios,
            "file_workspace_ratios_by_tool": self._persistent_workspace_ratios,
        })
        self.store.save()
        QApplication.instance().removeEventFilter(self._path_drop_filter)
        super().closeEvent(event)
        if self._restart_after_update and event.isAccepted() and self.deployment_root is not None:
            self._launch_updated_version()

    def _launch_updated_version(self):
        root = self.deployment_root
        if root is None:
            return
        runtime = root / 'runtime'
        if os.name == 'nt':
            candidates = (runtime / 'pythonw.exe', runtime / 'Scripts/pythonw.exe',
                          runtime / 'python.exe', runtime / 'Scripts/python.exe')
            python = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
        else:
            python = runtime / 'bin/python'
        QProcess.startDetached(str(python), [str(root / 'deploy.py'), '--root', str(root), 'start'], str(root))


def main() -> int:
    log_app_event('qapplication_creation_started')
    app = QApplication(sys.argv)
    app.setApplicationName("InspectionSuite")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Inspection Tools")
    log_app_event('qapplication_ready', qt_version=qVersion())
    icon_path = Path(__file__).resolve().parent / "assets" / "InspectionSuite.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    from core.load_governor import get_load_governor
    get_load_governor().install_on(app)

    # The shipped interface is Japanese; loading unused translation files is unnecessary.
    if language() != "ja":
        load_custom_dictionaries()
    log_app_event('startup_services_ready')
    window = MainWindow()
    log_app_event('main_window_constructed', title=window.windowTitle(),
                  size=f'{window.width()}x{window.height()}')
    window.show()
    log_app_event('main_window_shown', visible=window.isVisible())
    app.aboutToQuit.connect(lambda: log_app_event(
        'application_exit', uptime_seconds=round(time.monotonic() - _STARTUP_MONOTONIC, 3)))
    health_attempts = [0]
    def report_ready():
        from core.startup_health import report_startup_ready
        if not report_startup_ready(os.environ.get('INSPECTION_SUITE_STARTUP_HEALTH_FILE', ''), __version__):
            health_attempts[0] += 1
            if health_attempts[0] < 10:
                QTimer.singleShot(250, report_ready)
            return
        log_app_event('startup_health_passed', visible=window.isVisible(),
                      uptime_seconds=round(time.monotonic() - _STARTUP_MONOTONIC, 3))
        # Repair the Python launch/update layer shipped by old Setup versions.
        def repair():
            from core.deployment_repair import repair_deployment
            repair_deployment()
        threading.Thread(target=repair, name='deployment-repair', daemon=True).start()
    QTimer.singleShot(0, report_ready)
    QTimer.singleShot(60000, lambda: log_app_event(
        'application_running_60_seconds', visible=window.isVisible(),
        uptime_seconds=round(time.monotonic() - _STARTUP_MONOTONIC, 3)))
    log_app_event('event_loop_entering')
    exit_code = app.exec()
    log_app_event('event_loop_returned', exit_code=exit_code,
                  uptime_seconds=round(time.monotonic() - _STARTUP_MONOTONIC, 3))
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ImportError as exc:
        print("起動できません:", exc)
        print("必要なパッケージ: pip install -r requirements.txt")
        raise
