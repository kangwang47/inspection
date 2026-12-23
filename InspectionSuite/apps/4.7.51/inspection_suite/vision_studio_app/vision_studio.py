# -*- coding: utf-8 -*-
"""VISION Studio V4 — PySide6 native UI, V35 comparison and report semantics.
The UI does not import tkinter or spawn the legacy program.
"""
import sys,os,json,csv,copy,io,logging,traceback,time,html,shutil
from pathlib import Path

# All shipped tools share InspectionSuite's release version.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.file_workspace import AdaptivePathRows, file_path_line
from core.responsive_layout import FlowLayout, constrain_combo
from core import __version__ as APP_VERSION
from collections import OrderedDict
from types import SimpleNamespace
from PySide6.QtCore import (Qt,QObject,Signal,QRunnable,QThreadPool,QTimer,QAbstractTableModel,QItemSelectionModel,
                            QModelIndex,QEvent,QSize,QSortFilterProxyModel,QRegularExpression,QPropertyAnimation,QEasingCurve)
from PySide6.QtGui import QPixmap,QColor,QBrush,QFont,QShortcut,QKeySequence
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,
    QLabel,QLineEdit,QPushButton,QFileDialog,QMessageBox,QTabWidget,QTableView,QTableWidget,QTableWidgetItem,
    QHeaderView,QSplitter,QScrollArea,QGridLayout,QCheckBox,QGroupBox,QComboBox,QProgressBar,QSpinBox,
    QAbstractItemView,QDialog,QDialogButtonBox,QTextEdit,QPlainTextEdit,QStatusBar,QMenu,QFrame,QToolButton,QGraphicsOpacityEffect,QSizePolicy)
try:
    from . import vision_core as core
    from . import io_services as ios
    from .review_engine import ReviewEngine, category
    from . import v35_reports as reports
except ImportError:  # standalone source execution
    import vision_core as core
    import io_services as ios
    from review_engine import ReviewEngine, category
    import v35_reports as reports

# Frozen builds must save user settings beside the EXE, NOT inside PyInstaller's
# transient extraction or _internal directory. Source installations stay portable.
APP_DIR=Path(sys.executable if getattr(sys,'frozen',False) else __file__).resolve().parent
if os.environ.get('INSPECTION_SUITE_DATA_DIR'):
    APP_DIR=Path(os.environ['INSPECTION_SUITE_DATA_DIR']).resolve()/'vision_studio'
    APP_DIR.mkdir(parents=True,exist_ok=True)
    HOME=APP_DIR/'state'
else:
    HOME=Path.home()/'.vision_studio_v4'  # preserve legacy source-mode state
HOME.mkdir(parents=True,exist_ok=True)
LOG=HOME/'vision_studio.log'
logging.basicConfig(filename=LOG,level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
KEYS=('d1a','d1b','d2a','d2b')
LABELS={'d1a':'装置1 PLA','d1b':'装置1 PLB','d2a':'装置2 PLA','d2b':'装置2 PLB'}
TEXT={
 'ja':{'load':'データ読込','old':'旧CSV（画像位置基準）','new':'新VISION CSV','pics':'画像フォルダー','choose':'参照','blank':'欠損クリア',
       'rev':'反転クリア','final':'最終欠損確認','preset':'反転行一括選択','apply':'適用','odd':'奇数行','even':'偶数行','all':'全選択','none':'全解除',
       'mode':'表示','compact':'コンパクト','detailed':'詳細','files':'ファイル・読込設定','reverses':'反転行一括設定',
       'compare':'比較実行','excel':'結果出力 Excel','csv':'比較CSV','tools':'NGツール統計','gray':'GRAY記憶設定','man':'人判定','total':'総合統計'} }
LANG='ja'
def T(key):return TEXT['ja'].get(key,key)

class AnimatedButton(QPushButton):
    """Lightweight click feedback without moving layout geometry."""
    def __init__(self,title='',parent=None):
        super().__init__(title,parent)
        self._fx=QGraphicsOpacityEffect(self);self._fx.setOpacity(1.0);self.setGraphicsEffect(self._fx)
        self._anim=QPropertyAnimation(self._fx,b"opacity",self)
        self._anim.setDuration(130);self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.pressed.connect(self._press_feedback);self.released.connect(self._release_feedback)
    def _animate_to(self,value,duration):
        self._anim.stop();self._anim.setDuration(duration);self._anim.setStartValue(self._fx.opacity());self._anim.setEndValue(value);self._anim.start()
    def _press_feedback(self):self._animate_to(0.72,55)
    def _release_feedback(self):self._animate_to(1.0,130)

def button(title,fn,tip=None):
    x=AnimatedButton(title);x.clicked.connect(fn)
    if tip:x.setToolTip(tip)
    return x

def row(*widgets):
    out=FlowLayout()
    for w in widgets:
        if w is None:out.addStretch()
        elif isinstance(w,QWidget):out.addWidget(w)
        else:out.addLayout(w)
    return out

def alert(parent,title,msg,level='info'):
    if level=='error':QMessageBox.critical(parent,title,str(msg))
    elif level=='warning':QMessageBox.warning(parent,title,str(msg))
    else:QMessageBox.information(parent,title,str(msg))

class Signals(QObject):
    done=Signal(object);failed=Signal(str);progress=Signal(int,str)
class Work(QRunnable):
    def __init__(self,fn,*args,**kwargs):
        super().__init__();self.fn=fn;self.args=args;self.kw=kwargs;self.signals=Signals()
    def run(self):
        try:self.signals.done.emit(self.fn(*self.args,progress=self.signals.progress.emit,**self.kw))
        except Exception:
            msg=traceback.format_exc();logging.error(msg);self.signals.failed.emit(msg)

class LanePanel(QWidget):
    changed=Signal();loaded=Signal()
    def __init__(self,key,pool,parent=None):
        super().__init__(parent);self.key=key;self.pool=pool;self.lane=core.Lane(LABELS[key]);self.jobs=[]
        self._seq=0;self._busy=False;self._ignore=False
        self.view_mode='compact'  # V4.1 defaults to an overview of all 20 x 25 cells.
        root=QVBoxLayout(self);root.setContentsMargins(8,6,8,6);root.setSpacing(5)
        # Persistent single-line toolbar: no CSV paths or optional settings consume
        # the height needed by the full-screen palette.
        toolbar=FlowLayout();toolbar.setSpacing(5)
        self.filetoggle=QToolButton();self.filetoggle.setCheckable(True)
        self.filetoggle.toggled.connect(lambda on:self._toggle_section(self.filepanel,self.filetoggle,on,T('files')))
        toolbar.addWidget(self.filetoggle)
        self.reversetoggle=QToolButton();self.reversetoggle.setCheckable(True)
        self.reversetoggle.toggled.connect(lambda on:self._toggle_section(self.reversepanel,self.reversetoggle,on,T('reverses')))
        toolbar.addWidget(self.reversetoggle)
        self.clearbtn=button(T('blank'),self.clear_blanks)
        self.clearrev=button(T('rev'),self.clear_reverse)
        self.finalbtn=button(T('final'),self.final_blanks)
        self.selblankbtn=button('選択→欠損指定',self.set_selected_blanks)
        self.selclearbtn=button('選択→欠損解除',self.clear_selected_blanks)
        for w in (self.clearbtn,self.clearrev,self.finalbtn,self.selblankbtn,self.selclearbtn):toolbar.addWidget(w)
        toolbar.addStretch(1)
        self.mode_label=QLabel(T('mode')+':');toolbar.addWidget(self.mode_label)
        self.modebox=QComboBox();self.modebox.addItems([T('compact'),T('detailed')]);self.modebox.setMinimumWidth(112)
        toolbar.addWidget(self.modebox);self.modebox.currentIndexChanged.connect(self.set_view_mode)
        root.addLayout(toolbar)
        self.filepanel=QFrame();self.filepanel.setObjectName('foldedPanel')
        filelayout=QVBoxLayout(self.filepanel);filelayout.setContentsMargins(9,8,9,8)
        form=AdaptivePathRows(controls=False, label_width=110);self.paths={};self.labels={};self.browse_buttons={}
        for part,label,isdir in [('old',T('old'),False),('new',T('new'),False),('pics',T('pics'),True)]:
            entry=file_path_line();entry.setPlaceholderText(label)
            b=button(T('choose'),lambda checked=False,key=part,dir=isdir:self.browse(key,dir))
            l=QLabel(label);form.add_row(l,entry,b);self.paths[part]=entry;self.labels[part]=l;self.browse_buttons[part]=b
        filelayout.addWidget(form)
        self.load_btn=button(T('load'),self.load)
        self.baseload_btn=button('旧CSV・画像のみ読み込み',self.load_old_only)
        self.image_mode=QComboBox()
        self.image_mode.addItem('旧CSVの画像時刻', 'timestamp')
        self.image_mode.addItem('画像時刻順（旧CSV不要）', 'sequence')
        self.image_mode.currentIndexChanged.connect(self.image_mode_changed)
        self.navigation_btn=button('画像時刻付き旧CSVを作成',self.save_navigation_csv)
        filelayout.addLayout(row(QLabel('画像の対応方法'),self.image_mode,None))
        filelayout.addLayout(row(self.load_btn,self.baseload_btn,self.navigation_btn,None))
        self.navigation_btn.hide()
        root.addWidget(self.filepanel);self.filepanel.hide()
        self.reversepanel=QFrame();self.reversepanel.setObjectName('foldedPanel')
        revline=QHBoxLayout(self.reversepanel);revline.setContentsMargins(9,7,9,7)
        self.revlabel=QLabel(T('preset')+':');revline.addWidget(self.revlabel)
        self.reverse=QLineEdit();self.reverse.setPlaceholderText('例: 1,3,5-10');self.reverse.setMaximumWidth(210)
        self.reverse.returnPressed.connect(self.apply_reverse);revline.addWidget(self.reverse)
        self.revbuttons={}
        for key,func in [('apply',self.apply_reverse),('odd',lambda:self.preset('odd')),('even',lambda:self.preset('even')),('all',lambda:self.preset('all')),('none',lambda:self.preset('none'))]:
            b=button(T(key),func);revline.addWidget(b);self.revbuttons[key]=b
        revline.addStretch();root.addWidget(self.reversepanel);self.reversepanel.hide()
        self._toggle_section(self.filepanel,self.filetoggle,False,T('files'))
        self._toggle_section(self.reversepanel,self.reversetoggle,False,T('reverses'))
        infobar=QHBoxLayout();self.info=QLabel('未読込');infobar.addWidget(self.info,1)
        self.load_progress=QProgressBar();self.load_progress.setRange(0,100);self.load_progress.setFixedWidth(240);self.load_progress.hide();infobar.addWidget(self.load_progress)
        self.legend=QLabel('<span style="color:#79B5E0">■</span> BLANK　'
                           '<span style="color:#D97C7C">■</span> NG　'
                           '<span style="color:#71B994">■</span> 反転行')
        infobar.addWidget(self.legend);root.addLayout(infobar)
        self.grid=QTableWidget(core.NROW,core.NCOL+1)
        self.grid.setHorizontalHeaderLabels(['反転']+[str(c) for c in range(1,21)])
        self.grid.verticalHeader().hide()  # The first column already contains the row index.
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.grid.setWordWrap(True)
        for r in range(core.NROW):
            item=QTableWidgetItem(f'{r+1:02d}\nOFF');item.setTextAlignment(Qt.AlignCenter);self.grid.setItem(r,0,item)
            for c in range(core.NCOL):
                p=core.pallet_position(r,c);item=QTableWidgetItem(str(p));item.setTextAlignment(Qt.AlignCenter);self.grid.setItem(r,c+1,item)
        self.grid.cellClicked.connect(self.clicked)
        # V4.8: plain single click toggles blank; Ctrl/Shift/drag remain selection-only.
        # Double-click has no separate blank action.
        self.grid.setMouseTracking(True)
        root.addWidget(self.grid,1)
        self._fit_timer=QTimer(self);self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self.fit_compact_grid)
        self.grid.viewport().installEventFilter(self)
        self.info.setToolTip('青=欠損指定 / 赤=NG / 灰=未読み込み。左端をクリックすると当該行を反転します。')
        self.set_view_mode(0)
        self.refresh()
    @staticmethod
    def _toggle_section(panel,toggle,on,label):
        panel.setVisible(on)
        toggle.setText(('▼ ' if on else '▶ ')+label)
    def eventFilter(self,obj,event):
        if hasattr(self,'grid') and obj is self.grid.viewport() and event.type()==QEvent.Type.Resize and self.view_mode=='compact':
            self._fit_timer.start(0)
        return super().eventFilter(obj,event)
    def set_view_mode(self,index):
        self.view_mode='compact' if index==0 else 'detailed'
        compact=self.view_mode=='compact'
        self.grid.setFont(QFont('Meiryo',8 if compact else 9))
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff if compact else Qt.ScrollBarAsNeeded)
        self.grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff if compact else Qt.ScrollBarAsNeeded)
        if compact:
            self.grid.horizontalHeader().setFixedHeight(21)
            self._fit_timer.start(0)
        else:
            self.grid.horizontalHeader().setFixedHeight(26)
            self.grid.setColumnWidth(0,64)
            for c in range(1,21):self.grid.setColumnWidth(c,132)
            for r in range(25):self.grid.setRowHeight(r,58)
        self.refresh()
    def fit_compact_grid(self):
        if self.view_mode!='compact':return
        viewport=self.grid.viewport()
        avail_w=max(440,viewport.width()-2);avail_h=max(300,viewport.height()-2)
        reverse_width=49
        cell_width=max(19,(avail_w-reverse_width)//core.NCOL)
        self.grid.setColumnWidth(0,reverse_width)
        for c in range(1,core.NCOL+1):
            if self.grid.columnWidth(c)!=cell_width:self.grid.setColumnWidth(c,cell_width)
        cell_height=max(18,avail_h//core.NROW)
        for r in range(core.NROW):
            if self.grid.rowHeight(r)!=cell_height:self.grid.setRowHeight(r,cell_height)
    def relabel(self):
        for k,l in self.labels.items():l.setText(T(k))
        for b in self.browse_buttons.values():b.setText(T('choose'))
        self.load_btn.setText(T('load'));self.clearbtn.setText(T('blank'));self.clearrev.setText(T('rev'));self.finalbtn.setText(T('final'))
        self.revlabel.setText(T('preset')+':')
        self._toggle_section(self.filepanel,self.filetoggle,self.filetoggle.isChecked(),T('files'))
        self._toggle_section(self.reversepanel,self.reversetoggle,self.reversetoggle.isChecked(),T('reverses'))
        self.mode_label.setText(T('mode')+':')
        self.modebox.setItemText(0,T('compact'));self.modebox.setItemText(1,T('detailed'))
        for key,b in self.revbuttons.items():b.setText(T(key))
    def browse(self,part,isdir):
        value=QFileDialog.getExistingDirectory(self,T('pics'),self.paths[part].text()) if isdir else QFileDialog.getOpenFileName(self,part,'','CSV (*.csv);;All (*)')[0]
        if value:
            self.paths[part].setText(value);self.changed.emit()
            # V35: selecting new CSV after old+photo automatically binds new records.
            if self.image_mode.currentData() == 'timestamp' and all(self.paths[k].text().strip() for k in ('old','new','pics')):
                QTimer.singleShot(0,self.load)
    def image_mode_changed(self):
        sequential = self.image_mode.currentData() == 'sequence'
        for widget in (self.paths['old'], self.labels['old'], self.browse_buttons['old'], self.baseload_btn):
            widget.setEnabled(not sequential)
        self.navigation_btn.setVisible(sequential)
        self.changed.emit()

    def save_navigation_csv(self):
        lane = self.lane
        new_path = self.paths['new'].text().strip()
        photo_path = self.paths['pics'].text().strip()
        if (not lane.items or not lane.old or lane.old['path'] or lane.new['path'] != new_path
                or lane._cached_photo_path != photo_path):
            return alert(self,'旧CSVを作成','先に「画像時刻順」で新CSVと画像を読み込んでください。','warning')
        if len(lane.blanks) != lane.need:
            return alert(self,'旧CSVを作成',f'欠損位置を{lane.need}件指定してください（設定済：{len(lane.blanks)}件）。','warning')
        default = Path(new_path).with_name(f'{Path(new_path).stem}_image_navigation.csv')
        target = QFileDialog.getSaveFileName(self,'画像時刻付き旧CSVを保存',str(default),'CSV (*.csv)')[0]
        if not target:
            return
        if Path(target).resolve() == Path(new_path).resolve():
            return alert(self,'旧CSVを作成','新CSVとは別のファイル名を指定してください。','warning')
        try:
            ios.write_navigation_csv(target,lane.old,lane.blanks)
            old = core.read_csv(target)
            self.apply_loaded(old,lane.new,lane._photo_index,photo_path)
        except (OSError, ValueError) as exc:
            return alert(self,'旧CSVを作成',str(exc),'error')
        self.paths['old'].setText(target)
        self.image_mode.setCurrentIndex(0)
        self.refresh()
        self.loaded.emit()
        self.changed.emit()
        alert(self,'旧CSVを作成',f'画像時刻と欠損位置を保存しました。\n{target}')

    def _worker(self,task,on_done):
        if self._busy:return
        self._busy=True;self._seq+=1;seq=self._seq;self.filepanel.setEnabled(False)
        self.info.setText('バックグラウンドで読込中...');self.load_progress.setRange(0,0);self.load_progress.show()
        def progress(value,text):
            if seq!=self._seq:return
            if value < 0:self.load_progress.setRange(0,0)
            else:
                if self.load_progress.maximum()==0:self.load_progress.setRange(0,100)
                self.load_progress.setValue(max(0,min(100,value)))
            if text:self.info.setText(text)
        def finish(data):
            if seq!=self._seq:return
            self._busy=False;self.filepanel.setEnabled(True);self.load_progress.hide()
            try:on_done(data);self.refresh();self.loaded.emit();self.changed.emit()
            except Exception as e:alert(self,'読込エラー',e,'error')
        def fail(msg):
            if seq!=self._seq:return
            self._busy=False;self.filepanel.setEnabled(True);self.load_progress.hide();self.info.setText('読込失敗');alert(self,'読込エラー',msg,'error')
        w=Work(task);self.jobs.append(w)
        w.signals.progress.connect(progress)
        w.signals.done.connect(lambda result:(self.jobs.remove(w) if w in self.jobs else None,finish(result)))
        w.signals.failed.connect(lambda error:(self.jobs.remove(w) if w in self.jobs else None,fail(error)))
        self.pool.start(w)
    def load_old_only(self):
        o,p=self.paths['old'].text().strip(),self.paths['pics'].text().strip()
        if not os.path.isfile(o) or not os.path.isdir(p):return alert(self,'読込','旧CSV・画像フォルダーを確認してください。','warning')
        def task(progress):
            progress(5,'旧CSVを読込中...');old=core.read_csv(o);progress(25,'画像フォルダーを走査中...')
            pics=core.scan_pics(p,lambda n:progress(-1,f'画像フォルダー走査中... {n:,} ファイル確認'))
            progress(100,'読込データを反映中...');return old,pics
        def done(vals):
            old,pics=vals
            self.apply_loaded(old,None,pics,p)
        self._worker(task,done)

    def apply_loaded(self,old,new,pics,photo_path):
        items = core.align_inputs(old,new,pics) if new else []
        embedded = old['blank_positions']
        blanks = self.lane.blanks if embedded is None else embedded
        required = core.CAP - len(items)
        if new and len(blanks) > required:
            raise ValueError(f'保存済み欠損位置が多すぎます：{len(blanks)} / {required}')
        self.lane.old = old
        self.lane.new = new
        self.lane.items = items
        self.lane.blanks = set(blanks)
        self.lane.final = []
        self.lane._photo_index = pics
        self.lane._cached_photo_path = photo_path

    def load(self):
        o,n,p=[self.paths[k].text().strip() for k in ('old','new','pics')]
        sequential = self.image_mode.currentData() == 'sequence'
        if not (os.path.isfile(n) and os.path.isdir(p)) or (not sequential and not os.path.isfile(o)):
            message = '新CSV、画像フォルダーを確認してください。' if sequential else '旧CSV、新CSV、画像フォルダーを確認してください。'
            return alert(self,'読込',message,'warning')
        def task(progress):
            progress(5,'画像フォルダーを走査中...')
            if sequential:
                core.clear_pic_scan_cache(p)
            pics = core.scan_pics(p,lambda count:progress(-1,f'画像フォルダー走査中... {count:,} ファイル確認'))
            progress(60,'新VISION CSVを読込中...')
            new = core.read_csv(n)
            progress(82,'画像とCSVを対応付け中...')
            old = core.pair_by_image_order(new,pics) if sequential else core.read_csv(o)
            return old,new,pics
        self._worker(task,lambda data:self.apply_loaded(*data,p))

    def load_sync(self,old_only=False):
        o,n,p=[self.paths[k].text().strip() for k in ('old','new','pics')]
        sequential = not old_only and self.image_mode.currentData() == 'sequence'
        if not os.path.isdir(p) or (not sequential and not os.path.isfile(o)):
            return False
        new = core.read_csv(n) if not old_only and os.path.isfile(n) else None
        if sequential and new is None:
            return False
        pics = core.scan_pics(p)
        old = core.pair_by_image_order(new,pics) if sequential else core.read_csv(o)
        self.apply_loaded(old,new,pics,p)
        self.refresh()
        return True

    @staticmethod
    def parse_reverse(s):
        val=s.replace('，',',').replace('－','-').replace('〜','-').replace('~','-');res=set()
        for tok in val.split(','):
            tok=tok.strip()
            if not tok:continue
            if '-' in tok:
                a,b=[int(z) for z in tok.split('-',1)];res.update(range(min(a,b),max(a,b)+1))
            else:res.add(int(tok))
        bad=sorted(x for x in res if x<1 or x>25)
        if bad:raise ValueError(f'行番号は1～25で指定：{bad}')
        return {x-1 for x in res}
    def apply_reverse(self):
        try:self.lane.rev=self.parse_reverse(self.reverse.text());self.refresh();self.changed.emit()
        except Exception as e:alert(self,'反転行',str(e),'error')
    def preset(self,mode):
        if mode=='all':self.lane.rev=set(range(25))
        elif mode=='odd':self.lane.rev={r for r in range(25) if (r+1)%2}
        elif mode=='even':self.lane.rev={r for r in range(25) if not (r+1)%2}
        else:self.lane.rev.clear()
        self.refresh();self.changed.emit()
    def clicked(self,r,c):
        # V4.8: a plain single click toggles blank immediately. Modified clicks are
        # selection-only, preserving Ctrl/Shift multi-select and drag selection.
        if c==0:
            if r in self.lane.rev:self.lane.rev.discard(r)
            else:self.lane.rev.add(r)
            self.refresh();self.changed.emit();return
        if not self.lane.items or self.embedded_blanks():return
        mods=QApplication.keyboardModifiers()
        if mods & (Qt.ControlModifier|Qt.ShiftModifier|Qt.AltModifier):return
        p=core.pallet_position(r,c-1)
        if p in self.lane.blanks:self.lane.blanks.discard(p)
        elif len(self.lane.blanks)<self.lane.need:self.lane.blanks.add(p)
        else:return
        self.refresh();self.changed.emit()
    def double_clicked(self,r,c):
        # Preserve a fast one-cell blank toggle without breaking drag selection.
        if c<=0 or not self.lane.items or self.embedded_blanks():return
        p=core.pallet_position(r,c-1)
        if p in self.lane.blanks:self.lane.blanks.discard(p)
        elif len(self.lane.blanks)<self.lane.need:self.lane.blanks.add(p)
        self.refresh();self.changed.emit()
    def selected_pallet_positions(self):
        return sorted({core.pallet_position(i.row(),i.column()-1) for i in self.grid.selectedIndexes() if i.column()>0})
    def embedded_blanks(self):
        return self.lane.old is not None and self.lane.old['blank_positions'] is not None
    def set_selected_blanks(self):
        if not self.lane.items or self.embedded_blanks():return
        positions=self.selected_pallet_positions()
        room=max(0,self.lane.need-len(self.lane.blanks))
        add=[p for p in positions if p not in self.lane.blanks][:room]
        self.lane.blanks.update(add);self.refresh();self.changed.emit()
    def clear_selected_blanks(self):
        if self.embedded_blanks():return
        positions=self.selected_pallet_positions()
        self.lane.blanks.difference_update(positions);self.refresh();self.changed.emit()
    def clear_blanks(self):
        if self.embedded_blanks():return
        self.lane.blanks.clear();self.refresh();self.changed.emit()
    def clear_reverse(self):self.lane.rev.clear();self.refresh();self.changed.emit()
    def final_blanks(self):
        try:
            slots=self.lane.build();positions=[str(i+1) for i,x in enumerate(slots) if x is None]
            alert(self,T('final'),', '.join(positions) if positions else 'なし')
        except Exception as e:alert(self,'欠損数を確認',str(e),'warning')
    def refresh(self):
        lane=self.lane;old_count=len(lane.old['records']) if lane.old else 0
        tip=f'{lane.name} | レコード:{len(lane.items)} | 必要欠損:{lane.need if lane.items else (core.CAP-old_count if old_count else 0)} | 設定済:{len(lane.blanks)} | 反転行:{len(lane.rev)}'
        if self.embedded_blanks():
            tip += ' | 欠損位置：生成した旧CSV'
        self.info.setText(tip)
        for control in (self.clearbtn,self.selblankbtn,self.selclearbtn):
            control.setEnabled(not self.embedded_blanks())
        if not self.reverse.hasFocus():self.reverse.setText(','.join(str(r+1) for r in sorted(lane.rev)))
        it=iter(lane.items);slots=[None if p in lane.blanks else next(it,None) for p in range(1,core.CAP+1)] if lane.items else [None]*core.CAP
        for r in range(25):
            item=self.grid.item(r,0);on=r in lane.rev;item.setText(f'{r+1:02d}\n'+('ON' if on else 'OFF'))
            item.setBackground(QBrush(QColor('#BEE6D1' if on else '#EFF3F7')))
            for c in range(20):
                p=core.pallet_position(r,c);rec=slots[p-1];item=self.grid.item(r,c+1)
                if p in lane.blanks:
                    label=f'{p}\nBLANK';bg='#C4DEF3';tip=f'位置: {p}\n欠損設定済'
                elif rec:
                    result=rec['new']['result']
                    label=(f'{p}\n{result}' if self.view_mode=='compact'
                           else f'{p}\n{rec["old"]["ts"].split()[-1]}\n{result}')
                    bg='#FFD7D7' if result=='NG' else '#FFFFFF'
                    tip=(f'位置: {p}\n旧CSV画像時刻: {rec["old"]["ts"]}\n'
                         f'新VISION時刻: {rec["new"]["ts"]}\n判定: {result}')
                else:label=f'{p}\n-';bg='#EAEFF3';tip=f'位置: {p}\n未読込 / 未割当'
                item.setText(label);item.setBackground(QBrush(QColor(bg)));item.setToolTip(tip)
    def state(self):
        return ios.lane_cfg(self.lane,self.paths['old'].text().strip(),self.paths['new'].text().strip(),self.paths['pics'].text().strip(),self.image_mode.currentData())
    def set_state(self,s,load=False,old_only=False):
        if self._busy:
            self._seq += 1
            self._busy = False
            self.filepanel.setEnabled(True)
            self.load_progress.hide()
        for k,field in [('old','old_csv'),('new','new_csv'),('pics','photo_folder')]:self.paths[k].setText(str(s.get(field,'') or ''))
        self.image_mode.setCurrentIndex(int(not old_only and s.get('image_mode') == 'sequence'))
        self.lane.name=s.get('name',LABELS[self.key]);self.lane.blanks={int(x) for x in s.get('blank_positions',[]) if 1<=int(x)<=500}
        self.lane.rev={int(x)-1 for x in s.get('reversed_rows',[]) if 1<=int(x)<=25}
        self.lane.old=self.lane.new=None;self.lane.items=[];self.lane.final=[]
        if load:self.load_sync(old_only)
        self.refresh()

class SampleModel(QAbstractTableModel):
    HEADERS=('No.','行','列','装置1画像時刻','装置1判定','装置2画像時刻','装置2判定','人判定','一致','欠損・分類','NGツール')
    def __init__(self,engine):
        super().__init__();self.engine=engine;self.order=[];self.rows=[]
    def rowCount(self,parent=QModelIndex()):return 0 if parent.isValid() else len(self.order)
    def columnCount(self,parent=QModelIndex()):return len(self.HEADERS)
    def headerData(self,section,orientation,role=Qt.DisplayRole):
        if role==Qt.DisplayRole:return self.HEADERS[section] if orientation==Qt.Horizontal else str(section+1)
    def sample(self,r):return self.engine.samples[self.order[r]-1]
    def _build_row(self,no):
        s=self.engine.samples[no-1];x,y=s['x'],s['y']
        blank=('搬送汚れ' if s.get('transport_dirt') else 'BOTH' if not x and not y else 'MISMATCH' if bool(x)!=bool(y) else s.get('auto_gray_reason','') if s.get('auto_gray') else '')
        return tuple(str(v) for v in [s['no'],(s['no']-1)//20+1,core.pallet_physical_column(s['no']),
                x['old']['ts'] if x else '',s['j1'],y['old']['ts'] if y else '',s['j2'],
                s['manual'],'Y' if s['same'] else '',blank,
                ('D1:'+','.join(x['new']['tools']) if x and x['new']['tools'] else '')+
                (' D2:'+','.join(y['new']['tools']) if y and y['new']['tools'] else '')])
    def _rebuild_all_rows(self):
        # Text comparison data is deliberately materialized in one pass.  The
        # table therefore never waits for per-row parsing while scrolling;
        # only image thumbnails remain viewport/debounce driven.
        self.rows=[self._build_row(no) for no in self.order]
    def data(self,index,role=Qt.DisplayRole):
        if not index.isValid() or not 0<=index.row()<len(self.order):return None
        s=self.sample(index.row());c=index.column();x,y=s['x'],s['y']
        if role==Qt.DisplayRole:
            return self.rows[index.row()][c] if index.row()<len(self.rows) else self._build_row(self.order[index.row()])[c]
        if role==Qt.BackgroundRole:
            kind=category(s)
            if s.get('transport_dirt'):return QBrush(QColor('#FFE2B1'))
            if kind=='GRAY':return QBrush(QColor('#ECEEF2'))
            if not x or not y:return QBrush(QColor('#DEECF7'))
            if s['valid'] and not s['same']:return QBrush(QColor('#FFE0E0'))
        if role==Qt.ForegroundRole and s['valid'] and not s['same'] and c in (4,6,8):return QBrush(QColor('#AD1F1F'))
        if role==Qt.FontRole and s['valid'] and not s['same'] and c in (4,6,8):
            f=QFont();f.setBold(True);return f
        return None
    def set_order(self,by_category=False):
        self.beginResetModel();self.order=self.engine.ordered_positions(by_category);self._rebuild_all_rows();self.endResetModel()
    def update_numbers(self,numbers):
        locations={no:i for i,no in enumerate(self.order)}
        for no in numbers:
            pos=locations.get(no)
            if pos is not None:
                if pos<len(self.rows):self.rows[pos]=self._build_row(no)
                self.dataChanged.emit(self.index(pos,0),self.index(pos,self.columnCount()-1))


class SampleFilterProxy(QSortFilterProxyModel):
    def __init__(self,parent=None):
        super().__init__(parent);self.mode='ALL';self.query='';self.tool_positions=None;self.setDynamicSortFilter(True)
    def set_mode(self,mode):self.mode=mode;self.invalidateFilter()
    def set_query(self,text):self.query=(text or '').strip().lower();self.invalidateFilter()
    def set_tool_positions(self,positions):
        self.tool_positions=positions
        self.invalidate()
    def filterAcceptsRow(self,row,parent):
        src=self.sourceModel();sm=src.sample(row)
        if self.tool_positions is not None:return sm['no'] in self.tool_positions
        kind=category(sm)
        mode=self.mode
        if mode=='MISMATCH' and not (sm.get('valid') and not sm.get('same')):return False
        if mode=='GRAY' and kind!='GRAY':return False
        if mode=='DIRT' and not sm.get('transport_dirt'):return False
        if mode=='NG' and kind!='NG':return False
        if mode=='OK' and kind!='OK':return False
        if mode=='UNSET' and (sm.get('manual') or kind in ('GRAY','NG','OK')):return False
        if self.query:
            vals=[]
            for c in range(src.columnCount()):
                v=src.data(src.index(row,c),Qt.DisplayRole);vals.append(str(v or '').lower())
            if self.query not in ' '.join(vals):return False
        return True
    def lessThan(self,left,right):
        # Numeric sorting for No./row/column, lexical sorting elsewhere.
        if left.column() in (0,1,2):
            try:return int(left.data())<int(right.data())
            except Exception:pass
        return str(left.data() or '').lower()<str(right.data() or '').lower()

class PhotoGrid(QWidget):
    changed=Signal()
    def __init__(self,parent=None):
        super().__init__(parent);layout=QHBoxLayout(self);layout.setContentsMargins(1,1,1,1)
        self.grids=[];self.tool_labels=[]
        self.groupboxes=[];self.labels=[[],[]];self.image_pixmaps=[[None]*4 for _ in range(2)]
        for device in range(2):
            box=QGroupBox(f'装置{device+1}');v=QVBoxLayout(box);v.setContentsMargins(6,5,6,6);v.setSpacing(4)
            tools=QLabel('NGツール：未選択');tools.setWordWrap(True);tools.setMinimumHeight(24)
            tools.setStyleSheet('font-weight:600;color:#334B63;background:#F1F5F9;padding:4px 6px;border-radius:3px;')
            self.tool_labels.append(tools);v.addWidget(tools)
            grid_host=QWidget();g=QGridLayout(grid_host);g.setContentsMargins(0,0,0,0)
            for i in range(4):
                label=QLabel(f'画像{i+1}\n画像なし');label.setAlignment(Qt.AlignCenter);label.setFrameShape(QFrame.Box)
                label.setMinimumSize(105,105);label.setStyleSheet('background:#E8EDF2;border:1px solid #BAC9D8;')
                label.installEventFilter(self);g.addWidget(label,i,0);g.setRowStretch(i,1);self.labels[device].append(label)
            v.addWidget(grid_host,1);self.grids.append(g);self.groupboxes.append(box);layout.addWidget(box,1)
        layout.setSpacing(5)
        self.empty=QLabel('比較後にサンプルを選択してください。画像がない場合はデータ設定をご確認ください。')
        self.empty.setWordWrap(True);self.empty.setAlignment(Qt.AlignCenter);layout.addWidget(self.empty,1)
        for box in self.groupboxes:box.hide()
    def set_view(self,index):
        for device in range(2):
            for i,label in enumerate(self.labels[device]):
                visible=index==0 or i==index-1
                label.setVisible(visible);self.grids[device].setRowStretch(i,1 if visible else 0)

    def set_ng_tools(self, device, tools):
        values=[]
        for value in (tools or []):
            text=str(value).strip()
            if text and text not in values:values.append(text)
        label=self.tool_labels[device]
        label.setText('NGツール：' + ('、'.join(values) if values else 'なし'))
        label.setToolTip('\n'.join(values) if values else 'この画像に対応するNGツールはありません。')

    def set_pixmap(self,d,i,pixmap):
        self.image_pixmaps[d][i]=pixmap;self._update_label(d,i)
        ready=any(pm is not None and not pm.isNull() for group in self.image_pixmaps for pm in group)
        self.empty.setVisible(not ready)
        for box in self.groupboxes:box.setVisible(ready)
    def _update_label(self,d,i):
        lab=self.labels[d][i];pm=self.image_pixmaps[d][i]
        if pm is None or pm.isNull():lab.clear();lab.setText(f'画像{i+1}\n画像なし');return
        dim=lab.size()-QSize(12,12)
        if dim.width()<30 or dim.height()<30:return
        lab.setPixmap(pm.scaled(dim,Qt.KeepAspectRatio,Qt.SmoothTransformation));lab.setText('')
    def eventFilter(self,obj,event):
        if event.type()==QEvent.Resize:
            for d in range(2):
                for i,lab in enumerate(self.labels[d]):
                    if obj is lab:self._update_label(d,i);break
        return super().eventFilter(obj,event)
    def clear(self):
        for d in range(2):
            self.set_ng_tools(d, [])
            for i in range(4):self.set_pixmap(d,i,None)

class NGToolFilterDialog(QDialog):
    def __init__(self,review):
        super().__init__(review, Qt.WindowType.Tool)
        self.review = review
        self.active = None
        self.setWindowTitle(f'{review.name} NGツール統計')
        self.resize(440, 320)
        layout = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.tables = {}
        for side in ('x', 'y'):
            table = QTableWidget(0, 2)
            table.setHorizontalHeaderLabels(['NGツール', 'NG件数'])
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            table.verticalHeader().hide()
            table.setSelectionBehavior(QAbstractItemView.SelectRows)
            table.setSelectionMode(QAbstractItemView.SingleSelection)
            table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            table.cellClicked.connect(lambda row, col, device=side: self.select_tool(device, row))
            table.cellActivated.connect(lambda row, col, device=side: self.select_tool(device, row))
            self.tables[side] = table
            self.tabs.addTab(table, '')
        layout.addLayout(row(button('絞り込み解除',self.clear_filter),
                             button('詳細・CSV出力',self.show_detail),None,button('閉じる',self.close)))
        self.finished.connect(self.clear_filter)

    def refresh(self):
        self.positions = self.review.engine.ng_tool_positions()
        for index, (side, table) in enumerate(self.tables.items()):
            names = self.positions[side]
            self.tabs.setTabText(index, self.review.owner.device_name(index + 1) or f'装置{index + 1}')
            ordered = sorted(names, key=lambda tool: (-len(names[tool]), tool))
            table.setRowCount(len(ordered))
            for r, tool in enumerate(ordered):
                table.setItem(r, 0, QTableWidgetItem(tool))
                table.setItem(r, 1, QTableWidgetItem(str(len(names[tool]))))
                if self.active == (side, tool):
                    table.selectRow(r)
        if self.active and self.active[1] in self.positions[self.active[0]]:
            self.apply_filter(*self.active)
        else:
            self.clear_filter()

    def select_tool(self,side,row_index):
        self.apply_filter(side,self.tables[side].item(row_index,0).text())

    def apply_filter(self,side,tool):
        self.active = side, tool
        for device, table in self.tables.items():
            if device != side:
                table.clearSelection()
        positions = self.positions[side][tool]
        device = self.tabs.tabText(0 if side == 'x' else 1)
        self.status.setText(f'{device}｜{tool}（{len(positions)}件）')
        self.review.set_ng_tool_filter(positions)

    def clear_filter(self):
        was_active = self.active is not None
        self.active = None
        for table in self.tables.values():
            table.clearSelection()
        self.status.setText('NGツールを選ぶと、その装置の該当行だけを表示します。')
        if was_active:
            self.review.set_ng_tool_filter(None)

    def show_detail(self):
        NGStatisticsDialog(self,self.review.engine).exec()


class NGStatisticsDialog(QDialog):
    def __init__(self,parent,engine):
        super().__init__(parent);self.engine=engine;self.results=engine.collect_ng_tool_statistics()
        self.setWindowTitle(f'{engine.name} NGツール統計・元画像番号');self.resize(1550,760)
        outer=QVBoxLayout(self);st=self.results
        outer.addWidget(QLabel(f'基本サンプル数：{st["base_total"]}     GRAY除外後：{st["nongray_total"]}\n'
            '画像番号＝旧CSV元順序。欠損・反転後の位置とは異なります。赤字対象はダブルクリックして確認できます。'))
        tabs=QTabWidget();outer.addWidget(tabs,1)
        self.tables=[];self.rowdata=[]
        heads=['順位','NGツール','NGサンプル数','全サンプル比率','不一致数','元画像番号（挿空・反転前）',
               'GRAY除外後NG数','GRAY除外後比率','GRAY除外後不一致','GRAY除外後画像番号']
        for device,base,nongray in [('装置1',st['d1_base'],st['d1_nongray']),('装置2',st['d2_base'],st['d2_nongray'])]:
            table=QTableWidget();table.setColumnCount(len(heads));table.setHorizontalHeaderLabels(heads)
            tabrows=[]
            names=sorted(set(base)|set(nongray),key=lambda nm:(-(base.get(nm) or {}).get('count',0),nm))
            table.setRowCount(len(names))
            for r,nm in enumerate(names):
                b=base.get(nm,{'count':0,'numbers':[],'mismatch_numbers':[]});g=nongray.get(nm,{'count':0,'numbers':[],'mismatch_numbers':[]})
                bp=b['count']/st['base_total']*100 if st['base_total'] else 0
                gp=g['count']/st['nongray_total']*100 if st['nongray_total'] else 0
                vals=[r+1,nm,b['count'],f'{bp:.2f}%',len(b.get('mismatch_numbers',[])),
                      ', '.join(map(str,b['numbers'])),g['count'],f'{gp:.2f}%',len(g.get('mismatch_numbers',[])),', '.join(map(str,g['numbers']))]
                for c,val in enumerate(vals):
                    cell=QTableWidgetItem(str(val));cell.setFlags(cell.flags()&~Qt.ItemIsEditable)
                    if c in (5,9) and (b.get('mismatch_numbers') or g.get('mismatch_numbers')):
                        cell.setForeground(QBrush(QColor('#C0392B')))
                    table.setItem(r,c,cell)
                tabrows.append((nm,b,g,device))
            table.setAlternatingRowColors(True);table.setSelectionBehavior(QAbstractItemView.SelectRows);table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            table.verticalHeader().setDefaultSectionSize(27)
            for col,width in enumerate([54,315,115,116,95,400,128,132,145,400]):table.setColumnWidth(col,width)
            table.cellDoubleClicked.connect(lambda r,c,t=tabrows:self.show_detail(t[r]))
            tabs.addTab(table,device);self.tables.append(table);self.rowdata.append(tabrows)
        bottom=QHBoxLayout();bottom.addStretch();bottom.addWidget(button('CSV出力',self.export));bottom.addWidget(button('閉じる',self.accept));outer.addLayout(bottom)
    def show_detail(self,payload):
        name,b,g,device=payload
        win=QDialog(self);win.setWindowTitle(f'{self.engine.name} {device} - {name}');win.resize(820,550)
        vl=QVBoxLayout(win);vl.addWidget(QLabel(f'{device}   {name}'))
        editor=QTextEdit();editor.setReadOnly(True);vl.addWidget(editor)
        def numbers(nums,mismatch):
            bad=set(mismatch);return ', '.join(f'<b style="color:#C0392B">{n}</b>' if n in bad else str(n) for n in nums) or 'なし'
        bnums=b.get('numbers',[]);gnums=g.get('numbers',[])
        editor.setHtml(f'<h3>基本統計画像番号（不一致 {len(b.get("mismatch_numbers",[]))}/{len(bnums)}）</h3>'+
                       '<p>'+numbers(bnums,b.get('mismatch_numbers',[]))+'</p><hr/>'+
                       f'<h3>GRAY除外後画像番号（不一致 {len(g.get("mismatch_numbers",[]))}/{len(gnums)}）</h3>'+
                       '<p>'+numbers(gnums,g.get('mismatch_numbers',[]))+'</p>')
        btn=QHBoxLayout();btn.addWidget(button('全画像番号をコピー',lambda:QApplication.clipboard().setText(f'{name}\n{device}\n基本画像番号：'+', '.join(map(str,bnums))+'\nGRAY除外後：'+', '.join(map(str,gnums)))))
        bad=sorted(set(b.get('mismatch_numbers',[]))|set(g.get('mismatch_numbers',[])))
        btn.addWidget(button('不一致画像番号のみコピー',lambda:QApplication.clipboard().setText(f'{name}\n{device}\n不一致画像番号: '+', '.join(map(str,bad)))))
        vl.addLayout(btn);win.exec()
    def export(self):
        path=QFileDialog.getSaveFileName(self,'NGツール統計CSV',f'{self.engine.name}_NG_tool_image_numbers_{time.strftime("%Y%m%d_%H%M%S")}.csv','CSV (*.csv)')[0]
        if path:
            try:ios.ng_stats_csv(path,self.engine.name,self.results);alert(self,'出力完了',path)
            except Exception as e:alert(self,'CSV出力エラー',e,'error')

def create_thumbnails(paths,progress=None):
    from PIL import Image
    images=[]
    for idx,p in enumerate(paths):
        if not p or not os.path.isfile(p):images.append(None);continue
        try:
            with Image.open(p) as src:
                try:src.draft('RGB',(550,400))
                except Exception:pass
                src=src.convert('RGB');src.thumbnail((550,400))
                buffer=io.BytesIO();src.save(buffer,format='PNG');images.append(buffer.getvalue())
        except Exception:images.append(None)
        # Cooperative throttle: thumbnail bursts are CPU + disk heavy. Yield between
        # files so the GUI/event thread keeps getting scheduler time on HDD systems.
        if idx + 1 < len(paths):time.sleep(0.004)
    return images

class ReviewPanel(QWidget):
    changed=Signal();completed=Signal()
    def __init__(self,name,panels,pool,owner):
        super().__init__(owner);self.name=name;self.panels=panels;self.pool=pool;self.owner=owner
        self.engine=ReviewEngine(name,panels[0].lane,panels[1].lane,APP_DIR)
        self.jobs=[];self.photo_version=0;self.photo_cache=OrderedDict();self.photo_cache_bytes=0
        self.prefetch_generation=0;self.prefetch_queue=[];self.prefetch_workers=0;self.prefetch_max_workers=1
        self.model=SampleModel(self.engine);self.proxy=SampleFilterProxy(self);self.proxy.setSourceModel(self.model)
        vl=QVBoxLayout(self);vl.setContentsMargins(7,7,7,7)
        toolbar=QHBoxLayout();self.runbtn=button(T('compare'),self.compare);toolbar.addWidget(self.runbtn)
        self.xlsxbtn=button(T('excel'),self.export_xlsx);toolbar.addWidget(self.xlsxbtn)
        self.csvbtn=button(T('csv'),self.export_csv);toolbar.addWidget(self.csvbtn)
        self.stats_popup=None
        self.statsbtn=button(T('tools'),self.show_stats);toolbar.addWidget(self.statsbtn)
        self.graybtn=button(T('gray'),self.gray_settings);toolbar.addWidget(self.graybtn)
        self.compare_progress=QProgressBar();self.compare_progress.setFixedWidth(180);self.compare_progress.hide();toolbar.addWidget(self.compare_progress)
        toolbar.addStretch();self.rate=QLabel('0.00%');self.rate.setStyleSheet('font-size:24px;font-weight:700;color:#245F8D');toolbar.addWidget(self.rate)
        vl.addLayout(toolbar)
        actions=FlowLayout();self.autosort=QCheckBox('人判定後に自動分類');actions.addWidget(self.autosort)
        self.prefetch=QCheckBox('画像：停止位置±1画面を先読み');self.prefetch.setChecked(True);actions.addWidget(self.prefetch)
        self.prefetch.toggled.connect(lambda _:self.schedule_viewport_prefetch())
        actions.addWidget(button('分類順に並べる',self.sort_by_classification));actions.addWidget(QLabel('順序：GRAY → 搬送汚れ → NG → OK → 未判定'))
        actions.addStretch()
        self.filterbox=QComboBox();self.filterbox.addItems(['すべて','不一致','GRAY','搬送汚れ','NG','OK','未判定']);actions.addWidget(self.filterbox)
        self.filter_modes=['ALL','MISMATCH','GRAY','DIRT','NG','OK','UNSET'];self.filterbox.currentIndexChanged.connect(lambda i:self.proxy.set_mode(self.filter_modes[i]))
        self.search=QLineEdit();self.search.setPlaceholderText('結果内検索…');self.search.setClearButtonEnabled(True);self.search.setMaximumWidth(220);self.search.textChanged.connect(self.proxy.set_query);actions.addWidget(self.search)
        self.options_panel=QWidget();self.options_panel.setLayout(actions);self.options_panel.hide()
        vl.addWidget(self.options_panel)
        for widget in (self.filterbox,self.search):
            actions.removeWidget(widget);toolbar.addWidget(widget)
        self.list_toggle=button('一覧',lambda:None);self.list_toggle.setCheckable(True);self.list_toggle.setChecked(True)
        toolbar.addWidget(self.list_toggle)
        self.details_toggle=button('詳細',lambda:None);self.details_toggle.setCheckable(True);toolbar.addWidget(self.details_toggle)
        self.options_toggle=button('表示設定',lambda:None);self.options_toggle.setCheckable(True)
        self.options_toggle.toggled.connect(self.options_panel.setVisible);toolbar.addWidget(self.options_toggle)
        more=QToolButton();more.setText('その他');more.setPopupMode(QToolButton.InstantPopup);menu=QMenu(more)
        for control in (self.xlsxbtn,self.csvbtn,self.graybtn):
            toolbar.removeWidget(control);control.hide();menu.addAction(control.text(),control.click)
        more.setMenu(menu);toolbar.addWidget(more)
        self.rate.setStyleSheet('font-size:13px;font-weight:700;color:#245F8D')
        self.detail=QLabel('未比較');self.detail.setWordWrap(True);self.detail.hide();vl.addWidget(self.detail)
        splitter=QSplitter(Qt.Horizontal);vl.addWidget(splitter,1)
        left=QWidget();ll=QVBoxLayout(left);ll.setContentsMargins(0,0,0,0)
        self.table=QTableView();self.table.setModel(self.proxy);self.table.setSortingEnabled(True);self.table.horizontalHeader().setSortIndicatorShown(True);self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)  # 機差評価の既定順序: 1 → 500
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection);self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(26);self.table.setAlternatingRowColors(False)
        for c,w in enumerate([70,45,45,182,76,182,76,83,58,132,360]):self.table.setColumnWidth(c,w)
        self.table.selectionModel().selectionChanged.connect(self.schedule_show)
        self.table.verticalScrollBar().valueChanged.connect(self.on_viewport_scrolled)
        ll.addWidget(self.table);splitter.addWidget(left)
        right=QWidget();rl=QVBoxLayout(right);rl.setContentsMargins(1,1,1,1)
        man=QHBoxLayout();man.addWidget(QLabel('目視判定'))
        for val in ('OK','NG','GRAY'):man.addWidget(button(val,lambda checked=False,v=val:self.manual(v)))
        man.addStretch()
        self.photos=PhotoGrid();rl.addWidget(self.photos,1);rl.addLayout(man);splitter.addWidget(right)
        self.view_combo=QComboBox();self.view_combo.addItems(['全画像','画像1','画像2','画像3','画像4'])
        self.view_combo.currentIndexChanged.connect(self.photos.set_view);toolbar.insertWidget(1,self.view_combo)
        self.list_toggle.toggled.connect(left.setVisible)
        self.details_toggle.toggled.connect(self.set_detail_columns)
        self.set_detail_columns(False)
        splitter.setStretchFactor(0,0);splitter.setStretchFactor(1,1)
        splitter.setSizes([355,1100]);self.splitter=splitter
        self.model.modelReset.connect(self.refresh_stats_popup)
        self.photo_timer=QTimer(self);self.photo_timer.setSingleShot(True);self.photo_timer.timeout.connect(self.show_photos)
        self.prefetch_timer=QTimer(self);self.prefetch_timer.setSingleShot(True);self.prefetch_timer.setInterval(200);self.prefetch_timer.timeout.connect(self.prefetch_viewport_window)
        for key,fn in [('1',lambda:self.manual('OK')),('2',lambda:self.manual('NG')),('3',lambda:self.manual('GRAY'))]:
            keybinding=QShortcut(QKeySequence(key),self.table);keybinding.activated.connect(fn)
    def set_detail_columns(self, expanded):
        for column in (1,2,3,5,8,10):self.table.setColumnHidden(column,not expanded)
        for column,width in ((0,45),(4,65),(6,65),(7,65),(9,90)):
            self.table.setColumnWidth(column,width)
        self.detail.setVisible(expanded)

    def relabel(self):
        self.runbtn.setText(T('compare'));self.xlsxbtn.setText(T('excel'));self.csvbtn.setText(T('csv'))
        self.statsbtn.setText(T('tools'));self.graybtn.setText(T('gray'))
    def compare(self):
        # Comparison is pure data work but can touch the disk when inherited GRAY
        # images are copied. Keep it off the GUI thread as well.
        self.engine.l1=self.panels[0].lane;self.engine.l2=self.panels[1].lane
        if self.stats_popup:self.stats_popup.close()
        self.statsbtn.setEnabled(False)
        self.runbtn.setEnabled(False);self.detail.setText('比較中...');self.compare_progress.setRange(0,0);self.compare_progress.show()
        work=Work(lambda progress:self.engine.run());self.jobs.append(work)
        def done(_):
            if work in self.jobs:self.jobs.remove(work)
            self.statsbtn.setEnabled(True)
            self.runbtn.setEnabled(True);self.compare_progress.hide()
            self.model.set_order(self.autosort.isChecked())
            if not self.autosort.isChecked(): self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
            self.calc();self.changed.emit();self.completed.emit()
            QTimer.singleShot(0,self.schedule_viewport_prefetch)
        def failed(msg):
            if work in self.jobs:self.jobs.remove(work)
            self.statsbtn.setEnabled(True)
            self.runbtn.setEnabled(True);self.compare_progress.hide();self.detail.setText('比較失敗');alert(self,'比較不可',msg,'warning')
        work.signals.done.connect(done);work.signals.failed.connect(failed);self.owner.compute_pool.start(work)
    def calc(self):
        st=self.engine.calc();n=st['gray_valid'];s=st['gray_same'];self.rate.setText(f'{s/n*100:.2f}%' if n else '0.00%')
        self.detail.setText(f'両装置有効: {n}   一致: {s}   不一致: {n-s}   GRAY除外: {st["gray_count"]}   搬送汚れ除外: {st["excluded"]}')
        if self.owner:self.owner.update_summary()
    def selected_numbers(self):
        out=set()
        for index in self.table.selectionModel().selectedRows():
            src=self.proxy.mapToSource(index)
            if 0<=src.row()<len(self.model.order):out.add(self.model.order[src.row()])
        return sorted(out)
    def manual(self,value):
        positions=self.selected_numbers()
        if not positions:return
        changed=self.engine.manual(positions,value);self.model.update_numbers(changed)
        if self.autosort.isChecked():
            self.model.set_order(True)
            sel=self.table.selectionModel();sel.clearSelection()
            for no in changed:
                try:r=self.model.order.index(no)
                except ValueError:continue
                idx=self.proxy.mapFromSource(self.model.index(r,0));sel.select(idx,QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.calc();self.changed.emit()
    def sort_by_classification(self):self.model.set_order(True)
    def schedule_show(self,*args):self.photo_timer.start(60)
    def show_photos(self):
        selected=self.selected_numbers()
        if not selected:self.photo_version+=1;self.photos.clear();return
        sm=self.engine.samples[selected[0]-1]
        for device, side in enumerate(('x','y')):
            record=sm.get(side) or {}
            new=record.get('new') or {}
            self.photos.set_ng_tools(device, new.get('tools', []))
        paths=tuple((sm.get(side) or {}).get('pics',{}).get(i) for side in ('x','y') for i in range(1,5))
        self.photo_version+=1;token=self.photo_version
        # Cache by path/mtime, with bounded bytes rather than an unbounded photo list.
        def cache_key(p):
            if p and os.path.isfile(p):return (p,os.path.getmtime(p))
            return None
        keys=tuple(cache_key(p) for p in paths)
        if all(k is None or k in self.photo_cache for k in keys):
            result=[]
            for k in keys:
                if k is None:result.append(None)
                else:self.photo_cache.move_to_end(k);result.append(self.photo_cache[k])
            self.apply_photos(token,result);self.schedule_viewport_prefetch();return
        self.photos.clear()
        work=Work(create_thumbnails,paths);self.jobs.append(work)
        def done(pngs):
            if work in self.jobs:self.jobs.remove(work)
            # Even stale thumbnails are useful in LRU, but never display stale frames.
            for k,blob in zip(keys,pngs):
                if k and blob and k not in self.photo_cache:
                    self.photo_cache[k]=blob;self.photo_cache_bytes+=len(blob)
            while self.photo_cache_bytes>80*1024*1024 and self.photo_cache:
                _,old=self.photo_cache.popitem(last=False);self.photo_cache_bytes-=len(old)
            if token==self.photo_version:
                self.apply_photos(token,pngs);self.schedule_viewport_prefetch()
        work.signals.done.connect(done);work.signals.failed.connect(lambda _:self.jobs.remove(work) if work in self.jobs else None)
        self.owner.foreground_pool.start(work)
    def on_viewport_scrolled(self,*args):
        # Scrolling means the old surrounding preload window is no longer useful.
        # Invalidate queued work immediately, but do not start new disk I/O until
        # the viewport has stayed still for 200 ms.
        self.prefetch_generation+=1
        self.prefetch_queue.clear()
        if hasattr(self,'prefetch_timer'):
            self.prefetch_timer.start()

    def schedule_viewport_prefetch(self,*args):
        # Non-scroll events (comparison/filter/prefetch toggle/photo display) also
        # settle through the same 200 ms debounce.  This keeps image I/O tied to
        # where the user finally stops rather than every intermediate scroll row.
        if hasattr(self,'prefetch_timer'):
            self.prefetch_timer.start()
    def _photo_identity(self,path):
        try:return (path,os.path.getmtime(path)) if path and os.path.isfile(path) else None
        except OSError:return None
    def _sample_photo_keys_paths(self,no):
        if not (1<=no<=len(self.engine.samples)):return (),()
        sample=self.engine.samples[no-1]
        paths=tuple((sample.get(side) or {}).get('pics',{}).get(i) for side in ('x','y') for i in range(1,5))
        return tuple(self._photo_identity(p) for p in paths),paths
    def _visible_proxy_rows(self):
        total=self.proxy.rowCount()
        if total<=0:return 0,-1,0
        top=self.table.rowAt(0)
        if top<0:top=0
        bottom=self.table.rowAt(max(0,self.table.viewport().height()-1))
        if bottom<0:bottom=min(total-1,top+max(1,self.table.viewport().height()//max(1,self.table.verticalHeader().defaultSectionSize()))-1)
        bottom=max(top,min(total-1,bottom));return top,bottom,bottom-top+1
    def prefetch_viewport_window(self):
        if not self.prefetch.isChecked() or not self.engine.samples:return
        top,bottom,n=self._visible_proxy_rows()
        if n<=0:return
        lo=max(0,top-n);hi=min(self.proxy.rowCount()-1,bottom+n)
        wanted=[];keep=set()
        # Visible rows first, then nearest rows outside the viewport.
        order=list(range(top,bottom+1))
        for d in range(1,n+1):
            if top-d>=lo:order.append(top-d)
            if bottom+d<=hi:order.append(bottom+d)
        for prow in order:
            src=self.proxy.mapToSource(self.proxy.index(prow,0))
            if not src.isValid() or not (0<=src.row()<len(self.model.order)):continue
            no=self.model.order[src.row()];keys,paths=self._sample_photo_keys_paths(no)
            for key in keys:
                if key:keep.add(key)
            if any(key and key not in self.photo_cache for key in keys):wanted.append((keys,paths))
        self.prefetch_generation+=1;generation=self.prefetch_generation
        self.prefetch_queue=[(generation,keys,paths) for keys,paths in wanted]
        # Drop decoded thumbnails outside the 3-screen window.  This makes memory
        # scale with what the user can actually see instead of the CSV size.
        for key in list(self.photo_cache):
            if key not in keep:
                blob=self.photo_cache.pop(key);self.photo_cache_bytes-=len(blob)
        self._pump_prefetch()
    def _pump_prefetch(self):
        while self.prefetch_workers<self.prefetch_max_workers and self.prefetch_queue:
            generation,keys,paths=self.prefetch_queue.pop(0)
            if generation!=self.prefetch_generation:continue
            if not any(k and k not in self.photo_cache for k in keys):continue
            self.prefetch_workers+=1;worker=Work(create_thumbnails,paths);self.jobs.append(worker)
            def done(pngs,worker=worker,keys=keys,generation=generation):
                self.prefetch_workers=max(0,self.prefetch_workers-1)
                if worker in self.jobs:self.jobs.remove(worker)
                if generation==self.prefetch_generation:
                    for key,blob in zip(keys,pngs):
                        if key and blob and key not in self.photo_cache:
                            self.photo_cache[key]=blob;self.photo_cache_bytes+=len(blob)
                self._pump_prefetch()
            def failed(_,worker=worker):
                self.prefetch_workers=max(0,self.prefetch_workers-1)
                if worker in self.jobs:self.jobs.remove(worker)
                self._pump_prefetch()
            worker.signals.done.connect(done);worker.signals.failed.connect(failed);self.owner.prefetch_pool.start(worker)
    def apply_photos(self,token,pngs):
        if token!=self.photo_version:return
        for d in range(2):
            for i in range(4):
                data=pngs[d*4+i];pic=QPixmap();pic.loadFromData(data) if data else None
                self.photos.set_pixmap(d,i,pic if data else None)
    def gray_settings(self):
        dialog=QDialog(self);dialog.setWindowTitle(f'{self.name} GRAY記憶・画像フォルダー');dialog.resize(700,520)
        root=QVBoxLayout(dialog);txt=QLabel('同一物理位置のGRAY判定は、新CSV読込時も自動で継承します。\n新しいデータをOK/NGに人判定すると、その位置の記憶を解除します。');txt.setWordWrap(True);root.addWidget(txt)
        line=QLineEdit(self.engine.gray_folder);rr=QHBoxLayout();rr.addWidget(QLabel('GRAY画像保存フォルダー:'));rr.addWidget(line,1)
        rr.addWidget(button('参照',lambda:line.setText(QFileDialog.getExistingDirectory(dialog,'GRAY画像保存先',line.text())) or None));root.addLayout(rr)
        desc=QLabel('人判定でGRAYを選択、または新CSVでGRAYを継承した場合、該当する最大8枚を自動コピーします。');desc.setWordWrap(True);root.addWidget(desc)
        positions=QPlainTextEdit(', '.join(map(str,sorted(self.engine.gray_positions))) or 'なし');positions.setReadOnly(True);root.addWidget(positions,1)
        root.addWidget(QLabel(f'記憶中のGRAY位置数：{len(self.engine.gray_positions)}'))
        bottom=QHBoxLayout();bottom.addWidget(button('GRAY位置記憶をクリア',lambda:self.clear_gray(dialog,positions)));bottom.addStretch()
        bottom.addWidget(button('保存',lambda:(setattr(self.engine,'gray_folder',line.text().strip()),self.engine._save_gray_memory(),dialog.accept(),self.changed.emit())))
        bottom.addWidget(button('閉じる',dialog.reject));root.addLayout(bottom);dialog.exec()
    def clear_gray(self,dialog,edit):
        if QMessageBox.question(dialog,'確認','記憶済みのGRAY位置をすべて消去しますか？（コピー済み画像には影響しません）')==QMessageBox.Yes:
            self.engine.gray_positions.clear();self.engine._save_gray_memory();edit.setPlainText('なし');self.changed.emit()
    def show_stats(self):
        if not self.engine.samples:return alert(self,'NGツール統計','先に比較を実行してください。','warning')
        if self.stats_popup is None:
            self.stats_popup = NGToolFilterDialog(self)
        self.stats_popup.refresh()
        self.stats_popup.show()
        self.stats_popup.raise_()

    def refresh_stats_popup(self):
        if self.stats_popup and self.stats_popup.isVisible():
            if self.engine.samples:
                self.stats_popup.refresh()
            else:
                self.stats_popup.close()

    def set_ng_tool_filter(self,positions):
        active = positions is not None
        self.filterbox.setEnabled(not active)
        self.search.setEnabled(not active)
        self.proxy.set_tool_positions(positions)
        if active:
            self.list_toggle.setChecked(True)
            if not self.selected_numbers() and self.proxy.rowCount():
                self.table.selectRow(0)
        self.schedule_show()
        self.schedule_viewport_prefetch()
    def export_csv(self):
        if not self.engine.samples:return alert(self,'CSV','先に比較を実行してください。','warning')
        path=QFileDialog.getSaveFileName(self,'比較CSV',f'{self.name}_comparison_{time.strftime("%Y%m%d_%H%M%S")}.csv','CSV (*.csv)')[0]
        if path:
            try:ios.comparison_csv(path,self.name,self.engine.samples);alert(self,'出力完了',path)
            except Exception as e:alert(self,'CSV出力',e,'error')
    def export_xlsx(self):
        if not self.engine.samples:return alert(self,'Excel','先に比較を実行してください。','warning')
        path=QFileDialog.getSaveFileName(self,'機差評価レポート',f'{self.name}_machine_difference_report_{time.strftime("%Y%m%d_%H%M%S")}.xlsx','Excel (*.xlsx)')[0]
        if not path:return
        engine=copy.deepcopy(self.engine);ctx=self.owner.report_context()
        engine.app=ctx
        def task(progress):
            result=[]
            reports._export_report_worker(engine,path,progress,lambda ok,msg:result.append((ok,msg)))
            if not result or not result[0][0]:raise RuntimeError(result[0][1] if result else 'Excel出力失敗')
            return path
        self.owner.run_task(f'{self.name} Excel',task)
    def state(self):
        return {'gray_positions':sorted(self.engine.gray_positions),'gray_folder':self.engine.gray_folder,
                'manual_overrides':self.engine.override_payload()}
    def set_state(self,conf):
        self.engine.gray_positions={int(x) for x in conf.get('gray_positions',[]) if 1<=int(x)<=500}
        self.engine.gray_folder=str(conf.get('gray_folder','') or '')
        self.engine.load_overrides(conf.get('manual_overrides',[]));self.engine._save_gray_memory()
        self.engine.reset();self.model.set_order();self.photos.clear();self.calc()

class ZipSelection(QDialog):
    def __init__(self,parent):
        super().__init__(parent);self.owner=parent;self.setWindowTitle('CSV・対応画像ZIP作成');self.resize(900,600)
        root=QVBoxLayout(self);root.addWidget(QLabel('選択した各CSVを個別ZIP化し、CSVに対応する画像のみを収録します。'))
        box=QGroupBox('出力対象CSV');g=QGridLayout(box)
        g.addWidget(QLabel('装置・グループ'),0,0);g.addWidget(QLabel('旧CSV（画像時刻で直接照合）'),0,1);g.addWidget(QLabel('新VISION CSV（設定した画像対応）'),0,2)
        self.choices={}
        for r,key in enumerate(KEYS,1):
            panel=parent.panels[key];g.addWidget(QLabel(panel.lane.name),r,0)
            for c,typ in [(1,'old'),(2,'new')]:
                field=panel.paths[typ].text().strip();check=QCheckBox(Path(field).name if field else '未設定')
                check.setChecked(bool(field and os.path.isfile(field)));g.addWidget(check,r,c);self.choices[key,typ]=check
        root.addWidget(box)
        root.addLayout(row(button('全選択',lambda:[c.setChecked(True) for c in self.choices.values()]),
                           button('全解除',lambda:[c.setChecked(False) for c in self.choices.values()]),None))
        select=QHBoxLayout();select.addWidget(QLabel('ZIP保存先:'))
        self.dest=QLineEdit(str(APP_DIR/'PLA_PLB_CSV画像ZIP'));select.addWidget(self.dest)
        select.addWidget(button('参照',lambda:self.dest.setText(QFileDialog.getExistingDirectory(self,'ZIP保存先',self.dest.text()) or self.dest.text())))
        root.addLayout(select)
        self.manifest=QCheckBox('manifest.csv（CSV時刻・画像時刻・画像ファイル・照合結果）を追加');self.manifest.setChecked(True);root.addWidget(self.manifest)
        root.addWidget(QLabel('出力ファイルには対象CSV、対応画像、README、および任意のmanifestを含めます。'))
        root.addStretch();self.start=button('選択したCSVを個別ZIP化',self.execute)
        root.addLayout(row(self.start,None,button('閉じる',self.reject)))
    def execute(self):
        selection=[(key,typ) for (key,typ),cb in self.choices.items() if cb.isChecked()]
        dest=self.dest.text().strip()
        if not selection or not dest:return alert(self,'ZIP作成','CSVを選択して保存先を指定してください。','warning')
        # Snapshot all inputs in the GUI thread; worker never reads Qt widgets.
        settings=[]
        for key,typ in selection:
            panel=self.owner.panels[key];state=panel.state();lane=copy.deepcopy(panel.lane)
            settings.append((key,typ,state,lane))
        manifest=self.manifest.isChecked();names={k:self.owner.panels[k].lane.name for k in KEYS}
        stamp=time.strftime('%Y%m%d_%H%M%S')
        def task(progress):
            results=[]
            for i,(key,typ,s,lane) in enumerate(settings,1):
                try:
                    csvpath,entries=ios.zip_entries(lane,typ,s['old_csv'],s['new_csv'],s['photo_folder'],s['image_mode'])
                    path=Path(dest)/(f'{ios.safe_name(names[key])}_{typ.upper()}_{ios.safe_name(Path(csvpath).stem)}_{stamp}.zip')
                    stat=ios.zip_csv_images(path,names[key],typ,csvpath,entries,manifest)
                    results.append(f'{names[key]} {typ.upper()}: 画像{stat["matched"]}枚 → {path}')
                except Exception as e:results.append(f'{names[key]} {typ.upper()}: エラー {e}')
                progress(round(i*100/len(settings)),f'{i}/{len(settings)} 完了')
            return '\n'.join(results)
        self.start.setEnabled(False)
        self.owner.run_task('CSV・対応画像ZIP',task,on_done=lambda msg:(self.start.setEnabled(True),alert(self,'ZIP作成結果',msg)),
                            on_failed=lambda _:self.start.setEnabled(True))

class Main(QMainWindow):
    def __init__(self):
        super().__init__();self.resize(1780,1000);self.setWindowTitle(f'VISION Studio v{APP_VERSION} — PLA / PLB 機差評価')
        # V4.6 workload isolation. Never let background prefetch/report work occupy the
        # interactive lane. The Qt GUI thread itself is never used for these jobs.
        self.foreground_pool=QThreadPool(self);self.foreground_pool.setMaxThreadCount(1)  # selected image / immediate response
        self.io_pool=QThreadPool(self);self.io_pool.setMaxThreadCount(1)                  # CSV + folder scans
        self.prefetch_pool=QThreadPool(self);self.prefetch_pool.setMaxThreadCount(1)      # speculative images, lowest pressure
        self.report_pool=QThreadPool(self);self.report_pool.setMaxThreadCount(1)          # XLSX/PPT/ZIP
        self.compute_pool=QThreadPool(self);self.compute_pool.setMaxThreadCount(1)        # comparison/stat computation
        self.pool=self.io_pool
        self.jobs=[];self.current_project=None;self.dirty=False;self.restoring=False
        self.pref_path=APP_DIR/'PLA_PLB_device_names.json';self.fixed_pref_path=APP_DIR/'PLA_PLB_fixed_folders.json'
        self.preferences=self._read_json(self.pref_path,{})
        self.fixed=self._read_json(self.fixed_pref_path,{'base_folder':'','position_folder':''})
        self.gray_image_limit=int(self.preferences.get('gray_image_limit',5));self.dirt_image_limit=int(self.preferences.get('dirt_image_limit',5))
        self.ng_tool_image_limit=int(self.preferences.get('ng_tool_image_limit',2))
        central=QWidget();self.setCentralWidget(central)
        root=QVBoxLayout(central);root.setContentsMargins(9,8,9,7);root.setSpacing(6)
        banner=QFrame();banner.setObjectName('studioBanner')
        top=QHBoxLayout(banner);top.setContentsMargins(14,9,14,9)
        brand=QLabel('VISION STUDIO｜機差評価');brand.setObjectName('studioBrand');top.addWidget(brand)
        ver=QLabel(f'v{APP_VERSION}');ver.setObjectName('studioVersion');top.addWidget(ver)
        top.addStretch()
        self.project_badge=QLabel('新規工程');self.project_badge.setObjectName('projectBadge')
        self.project_badge.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.project_badge.setMinimumWidth(0)
        top.addWidget(self.project_badge,1)
        top.addWidget(button('工程を開く',self.open_project))
        top.addWidget(button('工程保存',self.save_project))
        top.addWidget(button('作業状態をバックアップ',self.backup_all))
        top.addWidget(button('作業状態を復元',self.restore_all))
        self.banner=banner;root.addWidget(banner)
        self.globaltoggle=QToolButton();self.globaltoggle.setCheckable(True)
        self.globaltoggle.setText('▶ 工程・共通設定 / ファイル出力')
        root.addWidget(self.globaltoggle,alignment=Qt.AlignLeft)
        self.globalpanel=QFrame();self.globalpanel.setObjectName('foldedPanel')
        common=QVBoxLayout(self.globalpanel);common.setContentsMargins(9,8,9,8);common.setSpacing(5)
        header=FlowLayout()
        header.addWidget(QLabel('装置名1：'));self.dev1=QLineEdit(self.preferences.get('device1','装置1'));self.dev1.setMaximumWidth(175);header.addWidget(self.dev1)
        header.addWidget(QLabel('装置名2：'));self.dev2=QLineEdit(self.preferences.get('device2','装置2'));self.dev2.setMaximumWidth(175);header.addWidget(self.dev2)
        header.addWidget(QLabel('目標一致率：'))
        self.target=QLineEdit(f'{float(self.preferences.get("target_rate",.99))*100:.2f}%')
        self.target.setMaximumWidth(100);header.addWidget(self.target)
        header.addWidget(button('装置名・目標保存',self.save_names))
        header.addWidget(button('画像出力設定',self.image_limits));header.addStretch()
        common.addLayout(header)
        mainbuttons=FlowLayout()
        for title,callback in [('新規工程',self.new_project),('名前を付けて保存',self.save_project_as),
                ('自動復元',self.restore_autosave),('CSV・対応画像ZIP',self.zip_dialog),
                ('全修正CSV出力',self.export_corrected)]:
            mainbuttons.addWidget(button(title,callback))
        mainbuttons.addStretch();common.addLayout(mainbuttons)
        fixedbox=QGroupBox('固定設定フォルダー');fix=QGridLayout(fixedbox)
        self.base_label=QLabel();self.position_label=QLabel()
        for label in (self.base_label,self.position_label):
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        for n,(kind,lbl) in enumerate([('base',self.base_label),('position',self.position_label)]):
            fix.addWidget(lbl,n,0)
            fix.addWidget(button('フォルダー変更',lambda checked=False,k=kind:self.choose_fixed(k)),n,1)
            fix.addWidget(button('設定を保存',lambda checked=False,k=kind:self.save_fixed(k)),n,2)
            fix.addWidget(button('設定を読込',lambda checked=False,k=kind:self.load_fixed(k)),n,3)
        fix.setColumnStretch(0,1);common.addWidget(fixedbox);self.show_fixed_labels()
        root.addWidget(self.globalpanel);self.globalpanel.hide()
        self.globaltoggle.toggled.connect(lambda on:(self.globalpanel.setVisible(on),self.globaltoggle.setText(
            ('▼' if on else '▶')+' 工程・共通設定 / ファイル出力')))
        self.tabs=QTabWidget();root.addWidget(self.tabs,1);self.panels={}
        for key in KEYS:
            panel=LanePanel(key,self.pool);panel.changed.connect(lambda k=key:self.lane_changed(k))
            self.panels[key]=panel;self.tabs.addTab(panel,LABELS[key])
        self.reviews={}
        for group,keys in [('PLA',('d1a','d2a')),('PLB',('d1b','d2b'))]:
            view=ReviewPanel(group,[self.panels[k] for k in keys],self.pool,self)
            view.changed.connect(self.mark_dirty);view.completed.connect(self.update_summary)
            self.reviews[group]=view;self.tabs.addTab(view,f'{group} 検査結果レビュー')
        overview=QWidget();layout=QVBoxLayout(overview)
        label=QLabel('機差評価 総合統計');label.setStyleSheet('font-size:28px;font-weight:700;margin-top:28px;');label.setAlignment(Qt.AlignCenter);layout.addWidget(label)
        self.summary=QLabel('A側（PLA） 未読込 | B側（PLB） 未読込');self.summary.setAlignment(Qt.AlignCenter)
        self.summary.setStyleSheet('font-size:20px;margin:22px;');self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.output_buttons={}
        for ident,name,action in [('full','PLA・PLB統合レポート Excel',self.export_full),
                                  ('ppt','PLA・PLB統合PPT（画像対照付き）',self.export_ppt),
                                  ('result','機差評価総合結果 Excel',self.export_results)]:
            b=button(name,action);b.setMinimumHeight(48);b.setMaximumWidth(620);layout.addWidget(b,alignment=Qt.AlignHCenter)
            self.output_buttons[ident]=b
        layout.addStretch();self.report_page=overview;self.tabs.addTab(overview,'結果・報告書')
        self.statusBar().showMessage(f'準備完了 | ログ：{LOG}')
        self.autosave_timer=QTimer(self);self.autosave_timer.setSingleShot(True);self.autosave_timer.timeout.connect(self.autosave)
        self.dev1.editingFinished.connect(self.save_names);self.dev2.editingFinished.connect(self.save_names)
        self.target.editingFinished.connect(self.save_names)
        self.create_menus();self.update_title()
    @staticmethod
    def _read_json(path,default):
        try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except Exception:return dict(default)
    def create_menus(self):
        bar=self.menuBar()
        filemenu=bar.addMenu('ファイル')
        for title,fn in [('新規工程',self.new_project),('工程を開く',self.open_project),('工程保存',self.save_project)]:
            filemenu.addAction(title,fn)
        cfgmenu=bar.addMenu('設定')
        for title,fn in [('基準設定を別名保存',lambda:self.save_config_as('base')),('基準設定ファイル読込',lambda:self.load_config_file('base')),
                         ('欠損位置設定を別名保存',lambda:self.save_config_as('position')),('欠損位置設定ファイル読込',lambda:self.load_config_file('position'))]:
            cfgmenu.addAction(title,fn)
        cfgmenu.addSeparator()
        for title,fn in [('基準設定 保存',lambda:self.save_fixed('base')),('基準設定 読込',lambda:self.load_fixed('base')),
                         ('位置設定 保存',lambda:self.save_fixed('position')),('位置設定 読込',lambda:self.load_fixed('position')),
                         ('画像出力設定',self.image_limits)]:cfgmenu.addAction(title,fn)
        report=bar.addMenu('出力')
        for title,fn in [('全修正CSV',self.export_corrected),('CSV・対応画像ZIP',self.zip_dialog),
                         ('統合Excel画像レポート',self.export_full),('統合PPT',self.export_ppt),('総合結果Excel',self.export_results)]:report.addAction(title,fn)
    def update_title(self):
        project=Path(self.current_project).name if self.current_project else '新規工程'
        self.setWindowTitle(f'VISION Studio v{APP_VERSION} — PLA / PLB 機差評価 — {project}{" *" if self.dirty else ""}')
        if hasattr(self,'project_badge'):
            self.project_badge.setText(f'{project}'+(' ●' if self.dirty else ' ✓'))
            self.project_badge.setToolTip(self.current_project or project)
    def mark_dirty(self):
        if self.restoring:return
        self.dirty=True;self.update_title();self.autosave_timer.start(1800)
    def lane_changed(self,key):
        group='PLA' if key.endswith('a') else 'PLB'
        panel=self.reviews.get(group)
        if panel and panel.engine.samples:
            panel.engine.reset();panel.model.set_order();panel.photos.clear();panel.calc()
        self.mark_dirty()
    def update_summary(self):
        if not hasattr(self,'summary'):return
        lines=[]
        for group,side in [('PLA','A側'),('PLB','B側')]:
            rev=self.reviews.get(group)
            if not rev or not rev.engine.samples:lines.append(f'{side}（{group}） 未読込');continue
            st=rev.engine.stats;raw=sum(s.get('valid',False) for s in rev.engine.samples)
            valid=st.get('gray_valid',0);same=st.get('gray_same',0)
            lines.append(f'{side}（{group}）排除前 {raw}件 / 最終 {valid}件 / 一致率 {same/valid*100:.2f}%' if valid else f'{side}（{group}）排除前 {raw}件 / 最終 0件')
        self.summary.setText('  |  '.join(lines))
    def device_name(self,index):return self.dev1.text().strip() if index==1 else self.dev2.text().strip()
    def target_rate(self):
        text=self.target.text().strip().replace('％','%').replace(',','.')
        if text.endswith('%'):rate=float(text[:-1].strip())/100
        else:
            rate=float(text)
            if rate>1:rate/=100
        if not 0<=rate<=1:raise ValueError('目標一致率は0～100%で入力してください。')
        return rate
    def save_names(self):
        try:
            target=self.target_rate();self.target.setText(f'{target*100:.2f}%')
            self.preferences={'device1':self.device_name(1) or '装置1','device2':self.device_name(2) or '装置2',
                              'target_rate':target,'gray_image_limit':self.gray_image_limit,
                              'dirt_image_limit':self.dirt_image_limit,'ng_tool_image_limit':self.ng_tool_image_limit}
            ios.atomic_json(self.pref_path,self.preferences)
            for key,panel in self.panels.items():
                panel.lane.name=self.device_name(1 if key.startswith('d1') else 2)+' '+('PLA' if key.endswith('a') else 'PLB')
                self.tabs.setTabText(KEYS.index(key),panel.lane.name)
            self.mark_dirty();self.statusBar().showMessage('装置名・目標一致率を保存しました',3500)
        except Exception as e:alert(self,'設定エラー',e,'error')
    def image_limits(self):
        dlg=QDialog(self);dlg.setWindowTitle('レポート画像出力設定');form=QFormLayout(dlg)
        fields=[]
        for label,value in [('GRAY 展示グループ数',self.gray_image_limit),('搬送汚れ 展示グループ数',self.dirt_image_limit),
                            ('NGツール 各ツール展示グループ数',self.ng_tool_image_limit)]:
            field=QSpinBox();field.setRange(0,100);field.setValue(value);form.addRow(label,field);fields.append(field)
        form.addRow(QLabel('1組＝2装置×各4枚。0で画像出力を省略し、統計値は残します。'))
        bb=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);form.addRow(bb)
        bb.accepted.connect(dlg.accept);bb.rejected.connect(dlg.reject)
        if dlg.exec()==QDialog.Accepted:
            self.gray_image_limit,self.dirt_image_limit,self.ng_tool_image_limit=[x.value() for x in fields]
            self.save_names()
    def compact_embedded_layout(self):
        self.menuBar().hide();self.statusBar().hide();self.banner.hide()
        root=self.centralWidget().layout();root.setContentsMargins(2,2,2,2);root.setSpacing(3)
        root.removeWidget(self.globaltoggle)
        strip=QWidget();row=QHBoxLayout(strip);row.setContentsMargins(2,0,2,0)
        self.globaltoggle.setText('データ・設定');self.globaltoggle.toggled.connect(lambda on:self.globaltoggle.setText('データ・設定 '+('▴' if on else '▾')));row.addWidget(self.globaltoggle)
        self.project_badge.setStyleSheet("color:#526174;font-weight:600;")
        row.addWidget(self.project_badge,1)
        row.addWidget(button('工程を開く',self.open_project));row.addWidget(button('工程保存',self.save_project))
        row.addWidget(button('作業状態をバックアップ',self.backup_all));row.addWidget(button('作業状態を復元',self.restore_all))
        root.insertWidget(0,strip)
        for i in range(4):self.tabs.setTabText(i,LABELS[KEYS[i]])
        self.tabs.setTabText(4,'PLA');self.tabs.setTabText(5,'PLB')
        self.tabs.setCurrentIndex(4)

    def report_context(self):
        name1=self.device_name(1);name2=self.device_name(2);target=self.target_rate()
        # The worker reads frozen values, never Qt widgets.
        return SimpleNamespace(device_name=lambda n:name1 if n==1 else name2,target_rate=lambda:target,
                               gray_image_limit=self.gray_image_limit,dirt_image_limit=self.dirt_image_limit,
                               ng_tool_image_limit=self.ng_tool_image_limit)
    def combined_context(self):
        snap=self.report_context();snap.ra=copy.deepcopy(self.reviews['PLA'].engine);snap.rb=copy.deepcopy(self.reviews['PLB'].engine)
        return snap
    def both_ready(self):
        if not all(rev.engine.samples for rev in self.reviews.values()):
            alert(self,'確認','PLAとPLBの両方で先に比較実行してください。','warning');return False
        return True
    def run_task(self,title,task,on_done=None,on_failed=None):
        dlg=QDialog(self);dlg.setWindowTitle(title);dlg.setModal(False);dlg.resize(540,155)
        box=QVBoxLayout(dlg);box.addWidget(QLabel(f'{title} を作成しています'))
        bar=QProgressBar();bar.setRange(0,100);box.addWidget(bar)
        state=QLabel('準備中...');box.addWidget(state);dlg.show()
        worker=Work(lambda progress:task(progress));self.jobs.append(worker)
        worker.signals.progress.connect(lambda v,t:(bar.setValue(v),state.setText(t)))
        def success(value):
            if worker in self.jobs:self.jobs.remove(worker)
            dlg.accept()
            if on_done:on_done(value)
            else:alert(self,'出力完了',str(value))
        def fail(error):
            if worker in self.jobs:self.jobs.remove(worker)
            dlg.reject();alert(self,f'{title} 出力エラー',error,'error')
            if on_failed:on_failed(error)
        worker.signals.done.connect(success);worker.signals.failed.connect(fail);self.report_pool.start(worker)
    def export_ppt(self):
        if not self.both_ready():return
        path=QFileDialog.getSaveFileName(self,'PLA・PLB統合PPT',f'PLA_PLB_combined_inspection_report_{time.strftime("%Y%m%d_%H%M%S")}.pptx','PowerPoint (*.pptx)')[0]
        if path:
            try:ctx=self.combined_context();self.run_task('統合PPT',lambda progress:reports.write_combined_ppt(ctx,path,progress))
            except Exception as e:alert(self,'PPT',e,'error')
    def export_full(self):
        if not self.both_ready():return
        path=QFileDialog.getSaveFileName(self,'機差評価レポート',f'machine_difference_report_{time.strftime("%Y%m%d_%H%M%S")}.xlsx','Excel (*.xlsx)')[0]
        if path:
            try:ctx=self.combined_context();self.run_task('統合Excel画像レポート',lambda progress:reports.write_full_combined_xlsx(ctx,path,progress))
            except Exception as e:alert(self,'Excel',e,'error')
    def export_results(self):
        if not self.both_ready():return
        path=QFileDialog.getSaveFileName(self,'機差評価総合結果',f'machine_difference_summary_{time.strftime("%Y%m%d_%H%M%S")}.xlsx','Excel (*.xlsx)')[0]
        if path:
            try:ctx=self.combined_context();self.run_task('総合結果Excel',lambda progress:reports.write_combined_results(ctx,path))
            except Exception as e:alert(self,'Excel',e,'error')
    def export_corrected(self):
        folder=QFileDialog.getExistingDirectory(self,'全修正CSV出力')
        if not folder:return
        try:
            # This operation preserves the V35 original text encoding and unmodified record contents.
            paths=ios.export_corrected(folder,{k:p.lane for k,p in self.panels.items()});alert(self,'全修正CSV',f'{len(paths)}ファイルを出力しました。\n{folder}')
        except Exception as e:alert(self,'全修正CSV',e,'error')
    def zip_dialog(self):ZipSelection(self).exec()
    def show_fixed_labels(self):
        self.base_label.setText(f'基準設定：{self.fixed.get("base_folder") or "未設定"}')
        self.position_label.setText(f'欠損位置設定：{self.fixed.get("position_folder") or "未設定"}')
    def choose_fixed(self,kind):
        key='base_folder' if kind=='base' else 'position_folder'
        folder=QFileDialog.getExistingDirectory(self,'固定フォルダーを選択',self.fixed.get(key,'') or str(APP_DIR))
        if not folder:return
        self.fixed[key]=folder;ios.atomic_json(self.fixed_pref_path,self.fixed);self.show_fixed_labels();self.mark_dirty()
        target=Path(folder)/('PLA_PLB_base_config.json' if kind=='base' else 'PLA_PLB_position_config.json')
        if target.exists() and QMessageBox.question(self,'設定ファイル','既存の設定ファイルを読み込みますか？')==QMessageBox.Yes:self.load_fixed(kind)
    def save_config_as(self,kind):
        name='PLA_PLB_base_config.json' if kind=='base' else 'PLA_PLB_position_config.json'
        path=QFileDialog.getSaveFileName(self,'基準設定・位置設定保存',name,'JSON (*.json)')[0]
        if not path:return
        try:
            data=ios.base_config(self.panels) if kind=='base' else ios.position_config(self.panels)
            data['version']=3 if kind=='base' else 1 # The V35 arbitrary-file save schema.
            ios.atomic_json(path,data);alert(self,'設定保存完了',path)
        except Exception as e:alert(self,'設定保存',e,'error')
    def load_config_file(self,kind):
        path=QFileDialog.getOpenFileName(self,'基準設定・位置設定読込','','JSON (*.json);;All (*)')[0]
        if path:self.apply_config_path(kind,Path(path))
    def apply_config_path(self,kind,path):
        try:
            data=self._read_json(path,{})
            if data.get('layout') not in (None,'snake_20_columns'):
                raise ValueError('20列蛇行配列の設定ファイルではありません')
            errors=[];self.restoring=True
            try:
                for key,p in self.panels.items():
                    conf=data.get('lanes',{}).get(key)
                    if conf is None:continue
                    if kind=='base':
                        try:
                            # V35 arbitrary base config restores old CSV + picture path only.
                            p.set_state({**p.state(),**conf},load=True,old_only=True)
                        except Exception as e:errors.append(f'{p.lane.name}: {e}');continue
                        expected=core.CAP-len(p.lane.old['records']) if p.lane.old else 0
                        if p.lane.blanks and len(p.lane.blanks)!=expected:
                            errors.append(f'{p.lane.name}: 空白数={len(p.lane.blanks)} 旧CSV要求={expected}')
                    else:
                        blanks={int(x) for x in conf.get('blank_positions',[]) if 1<=int(x)<=500}
                        if p.lane.items and len(blanks)!=p.lane.need:
                            errors.append(f'{p.lane.name}: 保存済欠損数={len(blanks)} 必要={p.lane.need}');continue
                        if not p.embedded_blanks():p.lane.blanks=blanks
                        p.lane.rev={int(x)-1 for x in conf.get('reversed_rows',[]) if 1<=int(x)<=25};p.refresh()
            finally:self.restoring=False
            self.invalidate_all();self.mark_dirty()
            alert(self,'設定読込結果',str(path)+('\n\n適用できなかった項目:\n'+'\n'.join(errors) if errors else ''),'warning' if errors else 'info')
        except Exception as e:self.restoring=False;alert(self,'設定読込',e,'error')
    def fixed_path(self,kind):
        key='base_folder' if kind=='base' else 'position_folder'
        folder=self.fixed.get(key,'')
        if not folder:
            self.choose_fixed(kind);folder=self.fixed.get(key,'')
        if not folder:return None
        return Path(folder)/('PLA_PLB_base_config.json' if kind=='base' else 'PLA_PLB_position_config.json')
    def save_fixed(self,kind):
        path=self.fixed_path(kind)
        if path is None:return
        try:
            data=ios.base_config(self.panels) if kind=='base' else ios.position_config(self.panels)
            ios.atomic_json(path,data);alert(self,'保存完了',str(path))
        except Exception as e:alert(self,'固定設定保存',e,'error')
    def load_fixed(self,kind):
        path=self.fixed_path(kind)
        if path is None:return
        if not path.is_file():return alert(self,'設定読込',f'ファイルが見つかりません：\n{path}','warning')
        self.apply_config_path(kind,path)
    def invalidate_all(self):
        for rev in self.reviews.values():
            rev.engine.l1=rev.panels[0].lane;rev.engine.l2=rev.panels[1].lane
            rev.engine.reset();rev.model.set_order();rev.photos.clear();rev.calc()
    def all_state(self):
        return {'backup_type':'PLA_PLB_ALL_SELECTIONS','version':1,'created':time.strftime('%Y-%m-%d %H:%M:%S'),
                'device1_name':self.device_name(1),'device2_name':self.device_name(2),'target_rate':self.target_rate(),
                'gray_image_limit':self.gray_image_limit,'dirt_image_limit':self.dirt_image_limit,'ng_tool_image_limit':self.ng_tool_image_limit,
                'fixed_folders':dict(self.fixed),'lanes':{k:p.state() for k,p in self.panels.items()},
                'reviews':{k:r.state() for k,r in self.reviews.items()}}
    def backup_main_folder(self):
        if self.current_project:
            return str(Path(self.current_project).resolve().parent)
        from core.project_state import project_main_folder
        paths=[]
        for panel in self.panels.values():
            state=panel.state()
            paths.extend((state.get('old_csv',''),state.get('new_csv',''),state.get('photo_folder','')))
        return project_main_folder(paths)
    def backup_folder(self,main_folder=''):
        from core.project_state import validation_backup_root
        main_folder=main_folder or self.backup_main_folder()
        return validation_backup_root(main_folder,'MachineDifference') if main_folder else ''
    def backup_all(self):
        try:
            root_path=self.backup_folder()
            if not root_path:
                main_folder=QFileDialog.getExistingDirectory(self,'機差評価の主フォルダーを選択')
                if not main_folder:return
                root_path=self.backup_folder(main_folder)
            root=Path(root_path);root.mkdir(parents=True,exist_ok=True)
            folder=root/(time.strftime('%Y%m%d_%H%M%S')+'_'+ios.safe_name(self.device_name(1))+'_vs_'+ios.safe_name(self.device_name(2)))
            n=1;original=folder
            while folder.exists():folder=Path(str(original)+f'_{n:02d}');n+=1
            folder.mkdir();payload=self.all_state();path=ios.atomic_json(folder/'all_selections.json',payload)
            for name in ('PLA_PLB_device_names.json','PLA_PLB_fixed_folders.json','gray_memory_PLA.json','gray_memory_PLB.json'):
                src=APP_DIR/name
                if src.is_file():shutil.copy2(src,folder/name)
            (folder/'backup_contents.txt').write_text('PLA / PLB 二装置対照ツール 全選択バックアップ\nCSV・画像本体はコピーせずパスと選択状態を保存します。\n',encoding='utf-8')
            alert(self,'作業状態を保存',str(path))
        except Exception as e:alert(self,'作業状態を保存',e,'error')
    def restore_all(self):
        root=self.backup_folder()
        if not root:
            main_folder=QFileDialog.getExistingDirectory(self,'復元する機差評価の主フォルダーを選択')
            if not main_folder:return
            root=self.backup_folder(main_folder)
        backup_dirs=[p for p in Path(root).iterdir() if p.is_dir() and (p/'all_selections.json').is_file()] if Path(root).is_dir() else []
        legacy_root=APP_DIR/'selection_backups'
        legacy_dirs=[p for p in legacy_root.iterdir() if p.is_dir() and (p/'all_selections.json').is_file()] if legacy_root.is_dir() else []
        if not backup_dirs and legacy_dirs:
            root=str(legacy_root)
            backup_dirs=legacy_dirs
        if not backup_dirs:
            return alert(self,'作業状態を復元','この機差評価フォルダーにバックアップがありません。\n\n'+root,'warning')
        folder=QFileDialog.getExistingDirectory(self,'復元する作業状態フォルダー',root)
        if not folder:return
        path=Path(folder)/'all_selections.json'
        if not path.is_file():
            path=Path(folder)/'全選択バックアップ.json'  # read-only compatibility with old backups
        if not path.is_file():return alert(self,'作業状態を復元',f'バックアップが見つかりません：{path}','error')
        try:
            data=self._read_json(path,{})
            if data.get('backup_type')!='PLA_PLB_ALL_SELECTIONS':raise ValueError('全選択バックアップ形式ではありません')
            errors=self.apply_saved(data,load=True)
            alert(self,'作業状態を復元',str(path)+('\n\n自動読込できなかった項目：\n'+'\n'.join(errors) if errors else ''),'warning' if errors else 'info')
        except Exception as e:alert(self,'作業状態を復元',e,'error')
    def project_state(self):
        data=self.all_state();data['project_type']='VISION_STUDIO_V4';data['version']=4
        return data
    def write_project(self,path):return ios.atomic_json(path,self.project_state())
    def autosave(self):
        try:self.write_project(HOME/'autosave.vision.json');self.statusBar().showMessage('自動保存完了',3500)
        except Exception:logging.exception('Autosave failed')
    def save_project(self):
        if not self.current_project:return self.save_project_as()
        try:self.write_project(self.current_project);self.dirty=False;self.update_title();self.statusBar().showMessage('工程保存完了',3500)
        except Exception as e:alert(self,'工程保存',e,'error')
    def save_project_as(self):
        path=QFileDialog.getSaveFileName(self,'工程保存',self.current_project or str(APP_DIR/'project.vision.json'),'VISION (*.vision.json);;JSON (*.json)')[0]
        if path:self.current_project=path;self.save_project()
    def open_project(self):
        if not self.confirm_discard():return
        path=QFileDialog.getOpenFileName(self,'工程を開く',str(APP_DIR),'VISION (*.vision.json);;JSON (*.json)')[0]
        if path:self.load_project(path)
    def load_project(self,path):
        try:
            data=self._read_json(path,{})
            if data.get('project_type')!='VISION_STUDIO_V4':raise ValueError('VISION Studio V4工程ファイルではありません')
            errors=self.apply_saved(data,load=True);self.current_project=path;self.dirty=False;self.update_title()
            if errors:alert(self,'工程読込','一部自動読込不可：\n'+'\n'.join(errors),'warning')
            else:self.statusBar().showMessage('工程読込・データ復元完了',6000)
        except Exception as e:alert(self,'工程読込エラー',e,'error')
    def restore_autosave(self):
        path=HOME/'autosave.vision.json'
        if not path.exists():return alert(self,'自動復元','自動保存ファイルがありません')
        if self.confirm_discard():self.load_project(path)
    def apply_saved(self,data,load=False):
        self.restoring=True;errors=[]
        try:
            self.dev1.setText(str(data.get('device1_name','装置1')));self.dev2.setText(str(data.get('device2_name','装置2')))
            self.target.setText(f'{float(data.get("target_rate",.99))*100:.2f}%')
            self.gray_image_limit=int(data.get('gray_image_limit',5));self.dirt_image_limit=int(data.get('dirt_image_limit',5))
            self.ng_tool_image_limit=int(data.get('ng_tool_image_limit',2))
            incoming=data.get('fixed_folders',{})
            if isinstance(incoming,dict):self.fixed.update({k:str(incoming.get(k,'') or '') for k in ('base_folder','position_folder')})
            ios.atomic_json(self.fixed_pref_path,self.fixed);self.show_fixed_labels()
            for key,panel in self.panels.items():
                state=data.get('lanes',{}).get(key,{})
                try:panel.set_state(state,load=load)
                except Exception as e:errors.append(f'{key}: {e}')
                self.tabs.setTabText(KEYS.index(key),panel.lane.name)
            for group,review in self.reviews.items():
                review.engine.l1=review.panels[0].lane;review.engine.l2=review.panels[1].lane
                review.set_state(data.get('reviews',{}).get(group,{}))
            ios.atomic_json(self.pref_path,{'device1':self.device_name(1),'device2':self.device_name(2),
                  'target_rate':self.target_rate(),'gray_image_limit':self.gray_image_limit,
                  'dirt_image_limit':self.dirt_image_limit,'ng_tool_image_limit':self.ng_tool_image_limit})
            self.update_summary()
        finally:self.restoring=False
        self.mark_dirty();return errors
    def confirm_discard(self):
        if not self.dirty:return True
        return QMessageBox.question(self,'未保存の変更','変更内容を破棄しますか？',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes
    def new_project(self):
        if not self.confirm_discard():return
        self.restoring=True
        try:
            for key,panel in self.panels.items():panel.lane=core.Lane(panel.lane.name);panel.set_state({},load=False)
            for review in self.reviews.values():
                review.engine.l1=review.panels[0].lane;review.engine.l2=review.panels[1].lane
                review.engine.manual_overrides.clear();review.engine.reset();review.model.set_order();review.photos.clear();review.calc()
            self.current_project=None;self.dirty=False;self.update_title()
        finally:self.restoring=False
    def closeEvent(self,event):
        if self.confirm_discard():
            self.autosave_timer.stop()
            event.accept()
        else:event.ignore()

def main():
    def exception_hook(exc_type,exc,tb):
        trace=''.join(traceback.format_exception(exc_type,exc,tb));logging.error(trace)
        try:QMessageBox.critical(None,'VISION Studio エラー',trace[-4000:])
        except Exception:print(trace,file=sys.stderr)
    sys.excepthook=exception_hook
    app=QApplication(sys.argv);app.setStyle('Fusion')
    app.setStyleSheet('''QMainWindow,QWidget{font-family:"Yu Gothic UI","Meiryo",sans-serif;font-size:10pt}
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
       QPushButton{padding:4px 8px;min-height:22px;border:1px solid #B9C6D3;border-radius:4px;background:#F8FAFC}\n       QPushButton:hover{background:#EEF5FB;border-color:#8EB6D8}\n       QPushButton:pressed{background:#DCEAF6;border-color:#6F9FC8;padding-top:5px;padding-bottom:3px}\n       QPushButton:disabled{background:#EEF1F4;color:#9AA4AE;border-color:#D8DEE4}
       QGroupBox{margin-top:11px;border:1px solid #CAD4DE;border-radius:5px;padding-top:7px}
       QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 4px}
       QTableView,QTableWidget{gridline-color:#DCE3EB} QSplitter::handle{background:#D2DCE6;width:5px}''')
    win=Main();win.show();return app.exec()

if __name__=='__main__':sys.exit(main())
